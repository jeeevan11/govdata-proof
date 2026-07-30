"""Block diagnostics: characterise the publisher's edge response, then stop.

This module exists to produce evidence for FAILURES.md, not to get around
anything. It makes ONE request per invocation with the project's normal honest
User-Agent, records the status, the response headers that identify the edge, and
the body, and prints them. It does not retry, does not vary the User-Agent, and
does not try alternate headers to obtain a different verdict.
"""
from __future__ import annotations

import json
import sys

import httpx

from . import config, db
from .fetcher import PoliteFetcher, utcnow

INTERESTING_HEADERS = (
    "server",
    "cf-ray",
    "cf-mitigated",
    "cf-cache-status",
    "retry-after",
    "content-type",
    "x-frame-options",
    "set-cookie",
)


def probe(url: str) -> dict:
    cfg = config.load()
    conn = db.init(cfg.db_path)
    f = PoliteFetcher(cfg, conn)
    if not f.allowed(url):
        raise SystemExit(f"robots.txt disallows {url}; not probing.")
    with httpx.Client(headers={"User-Agent": cfg.user_agent}, timeout=45.0, follow_redirects=True) as c:
        resp = c.get(url)
    body = resp.content
    cache_path = f._cache_write("_blocked" if resp.status_code != 200 else "_recon", url, body)
    f._record(url, resp.status_code, body, cache_path)
    out = {
        "url": url,
        "status": resp.status_code,
        "user_agent": cfg.user_agent,
        "headers": {k: resp.headers.get(k, "") for k in INTERESTING_HEADERS if resp.headers.get(k)},
        "body_bytes": len(body),
        "body_head": resp.text[:1200],
        "cache_path": cache_path,
        "at": utcnow(),
    }
    f.close()
    return out


if __name__ == "__main__":
    print(json.dumps(probe(sys.argv[1]), indent=2))
