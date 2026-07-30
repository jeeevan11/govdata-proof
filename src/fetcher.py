"""Polite, cached, single-threaded HTTP fetcher.

Rules encoded here are the non-negotiable ones from the brief, section 2.1:

  * >= rate_limit_seconds between requests, plus 0..jitter_seconds_max random jitter.
  * One honest User-Agent, always, with a real contact address.
  * robots.txt is fetched first and consulted for every URL. Disallowed means
    not fetched -- there is no override flag in this codebase on purpose.
  * HTTP 429/403 -> exponential backoff from 60s, at most two retries, then the
    whole crawl halts by raising CrawlHalted. A block is a finding, not an obstacle.
  * Every response body is written to the on-disk cache and recorded in fetch_log.
    A URL already in fetch_log with a cached body is never re-requested.
"""
from __future__ import annotations

import hashlib
import pathlib
import random
import sqlite3
import time
import urllib.parse
import urllib.robotparser
from dataclasses import dataclass
from datetime import datetime, timezone

import httpx

RETRY_STATUSES = {429, 403}
BACKOFF_START_SECONDS = 60
MAX_RETRIES = 2


class CrawlHalted(RuntimeError):
    """Raised when the publisher signals we should stop. Never caught to retry."""


class RobotsDisallowed(RuntimeError):
    """Raised when robots.txt forbids a URL. Never worked around."""


class NotCached(RuntimeError):
    """Raised in offline mode when a URL is not already in the cache.

    Offline mode is how the project guarantees, mechanically rather than by
    promise, that re-running the pipeline issues no new requests to the
    publisher after the crawl was stopped.
    """


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@dataclass
class FetchResult:
    url: str
    status: int
    text: str
    content_hash: str
    cache_path: str
    fetched_at: str
    from_cache: bool


class PoliteFetcher:
    def __init__(
        self,
        cfg,
        conn: sqlite3.Connection,
        *,
        rate_key: str = "rate_limit_seconds",
        offline: bool = False,
    ):
        self.cfg = cfg
        self.conn = conn
        self.offline = offline
        self.rate = float(cfg[rate_key])
        self.jitter = float(cfg.get("jitter_seconds_max", 1.0))
        self.cache_dir = cfg.cache_dir
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self._last_request_at = 0.0
        self._robots: dict[str, urllib.robotparser.RobotFileParser] = {}
        self.requests_made = 0
        self.blocks: list[dict] = []
        self.client = httpx.Client(
            headers={"User-Agent": cfg.user_agent},
            follow_redirects=True,
            timeout=45.0,
        )

    # -- politeness ------------------------------------------------------

    def _sleep_for_rate_limit(self) -> None:
        elapsed = time.monotonic() - self._last_request_at
        wait = self.rate - elapsed
        if wait > 0:
            time.sleep(wait)
        time.sleep(random.uniform(0, self.jitter))

    def robots(self, url: str) -> urllib.robotparser.RobotFileParser:
        """Fetch and cache robots.txt for the URL's origin.

        The robots fetch itself is exempt from the robots check (it must be),
        but not from the rate limiter or the User-Agent.
        """
        origin = urllib.parse.urlsplit(url)
        base = f"{origin.scheme}://{origin.netloc}"
        if base in self._robots:
            return self._robots[base]
        rp = urllib.robotparser.RobotFileParser()
        robots_url = f"{base}/robots.txt"
        # robots.txt is cached on disk like everything else: re-reading it from cache
        # across process restarts costs the publisher nothing.
        hit = self.cached(robots_url)
        if hit is not None and hit.status in (200, 404):
            # A 404 is a definitive answer -- no robots file, so no restrictions --
            # and is worth caching so we do not re-ask on every process start.
            body = hit.text if hit.status == 200 else ""
        else:
            self._sleep_for_rate_limit()
            try:
                resp = self.client.get(robots_url)
                self._last_request_at = time.monotonic()
                self.requests_made += 1
                body = resp.text if resp.status_code == 200 else ""
                self._record(
                    robots_url,
                    resp.status_code,
                    resp.content,
                    self._cache_write("_robots", robots_url, resp.content),
                )
            except httpx.HTTPError as exc:  # network-level failure
                raise CrawlHalted(f"could not fetch {robots_url}: {exc}") from exc
        rp.parse(body.splitlines())
        self._robots[base] = rp
        return rp

    def allowed(self, url: str) -> bool:
        return self.robots(url).can_fetch(self.cfg.user_agent, url)

    # -- cache -----------------------------------------------------------

    def _cache_write(self, slug: str, url: str, content: bytes) -> str:
        digest = sha256(content)
        folder = self.cache_dir / slug
        folder.mkdir(parents=True, exist_ok=True)
        suffix = ".json" if url.rstrip("/").endswith(".json") else ".html"
        path = folder / f"{digest}{suffix}"
        if not path.exists():
            path.write_bytes(content)
        return str(path.relative_to(self.cfg.cache_dir.parent.parent))

    def cached(self, url: str) -> FetchResult | None:
        """Most recent *successful* cached response for a URL.

        Preferring HTTP 200 over recency is load-bearing. Block responses are
        also cached (as evidence), so a URL fetched successfully in one session
        and challenged in a later one has both a real body and a Cloudflare
        challenge page on disk. Serving the newer row would hand a challenge page
        to the parser as if it were content. That happened, and it silently
        emptied the jurisdiction index. A later block does not invalidate content
        already retrieved.
        """
        row = self.conn.execute(
            "SELECT url, http_status, content_hash, cache_path, fetched_at "
            "FROM fetch_log WHERE url = ? "
            "ORDER BY (http_status = 200) DESC, id DESC LIMIT 1",
            (url,),
        ).fetchone()
        if row is None or not row["cache_path"]:
            return None
        path = self.cfg.cache_dir.parent.parent / row["cache_path"]
        if not path.exists():
            return None
        return FetchResult(
            url=row["url"],
            status=row["http_status"],
            text=path.read_text(errors="replace"),
            content_hash=row["content_hash"],
            cache_path=row["cache_path"],
            fetched_at=row["fetched_at"],
            from_cache=True,
        )

    def _record(self, url: str, status: int, content: bytes, cache_path: str) -> str:
        digest = sha256(content) if content else None
        self.conn.execute(
            "INSERT INTO fetch_log (url, http_status, content_hash, cache_path, fetched_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (url, status, digest, cache_path, utcnow()),
        )
        self.conn.commit()
        return digest or ""

    # -- fetch -----------------------------------------------------------

    def get(self, url: str, slug: str = "_misc", *, force: bool = False) -> FetchResult:
        if not force:
            hit = self.cached(url)
            if hit is not None:
                return hit

        if self.offline:
            raise NotCached(url)

        if not self.allowed(url):
            raise RobotsDisallowed(url)

        backoff = BACKOFF_START_SECONDS
        for attempt in range(MAX_RETRIES + 1):
            self._sleep_for_rate_limit()
            try:
                resp = self.client.get(url)
            except httpx.HTTPError as exc:
                self._last_request_at = time.monotonic()
                if attempt == MAX_RETRIES:
                    raise CrawlHalted(f"network failure on {url}: {exc}") from exc
                time.sleep(backoff)
                backoff *= 2
                continue
            self._last_request_at = time.monotonic()
            self.requests_made += 1

            if resp.status_code in RETRY_STATUSES:
                # Cache the block response body and headers as evidence. A block is a
                # finding we have to be able to quote, so we keep it, not discard it.
                evidence = self._cache_write("_blocked", url, resp.content)
                self._record(url, resp.status_code, resp.content, evidence)
                self.blocks.append(
                    {
                        "url": url,
                        "status": resp.status_code,
                        "server": resp.headers.get("server", ""),
                        "cf_ray": resp.headers.get("cf-ray", ""),
                        "cf_mitigated": resp.headers.get("cf-mitigated", ""),
                        "retry_after": resp.headers.get("retry-after", ""),
                        "cache_path": evidence,
                        "at": utcnow(),
                    }
                )
                if attempt == MAX_RETRIES:
                    raise CrawlHalted(
                        f"HTTP {resp.status_code} on {url} after {MAX_RETRIES} retries. "
                        "Crawl stopped. This is a finding, not an obstacle -- write it up."
                    )
                time.sleep(backoff)
                backoff *= 2
                continue

            content = resp.content
            cache_path = self._cache_write(slug, url, content)
            digest = self._record(url, resp.status_code, content, cache_path)
            return FetchResult(
                url=url,
                status=resp.status_code,
                text=resp.text,
                content_hash=digest,
                cache_path=cache_path,
                fetched_at=utcnow(),
                from_cache=False,
            )
        raise CrawlHalted(f"unreachable: {url}")

    def close(self) -> None:
        self.client.close()
