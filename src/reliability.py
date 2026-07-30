"""Measure the publisher edge's block rate against an honest crawler.

Why this exists: the project's whole schedule depends on how many requests
actually succeed. Before committing to a multi-hour crawl we measure, at the
project's normal polite pace, what fraction of requests the edge rejects.

This is strictly gentler than the production fetcher: ONE attempt per URL, no
retries, no backoff loops, and it stops early once it has seen enough blocks to
answer the question. It never varies the User-Agent and never tries to look like
a browser -- the point is to characterise the block, not to defeat it.
"""
from __future__ import annotations

import json
import random
import time

import httpx

from . import config, db
from .fetcher import PoliteFetcher, utcnow


def measure(urls: list[str], *, slug: str = "_reliability", stop_after_blocks: int = 6) -> dict:
    cfg = config.load()
    conn = db.init(cfg.db_path)
    f = PoliteFetcher(cfg, conn)
    results: list[dict] = []
    blocks = 0
    with httpx.Client(headers={"User-Agent": cfg.user_agent}, timeout=45.0, follow_redirects=True) as c:
        for i, url in enumerate(urls):
            if not f.allowed(url):
                results.append({"url": url, "status": "robots_disallowed"})
                continue
            if i:
                time.sleep(cfg["rate_limit_seconds"] + random.uniform(0, cfg["jitter_seconds_max"]))
            try:
                resp = c.get(url)
            except httpx.HTTPError as exc:
                results.append({"url": url, "status": f"network_error:{exc}"})
                continue
            body = resp.content
            folder = "_blocked" if resp.status_code != 200 else slug
            cache_path = f._cache_write(folder, url, body)
            f._record(url, resp.status_code, body, cache_path)
            row = {
                "url": url,
                "status": resp.status_code,
                "bytes": len(body),
                "server": resp.headers.get("server", ""),
                "cf_ray": resp.headers.get("cf-ray", ""),
                "cf_mitigated": resp.headers.get("cf-mitigated", ""),
                "cache_path": cache_path,
            }
            results.append(row)
            print(f"  {resp.status_code}  {len(body):7d}B  {url[-70:]}", flush=True)
            if resp.status_code != 200:
                blocks += 1
                if blocks >= stop_after_blocks:
                    print(f"  -- stopping: {blocks} blocks observed, question answered", flush=True)
                    break
    f.close()
    ok = sum(1 for r in results if r.get("status") == 200)
    bad = sum(1 for r in results if isinstance(r.get("status"), int) and r["status"] != 200)
    return {
        "measured_at": utcnow(),
        "user_agent": cfg.user_agent,
        "attempted": len([r for r in results if isinstance(r.get("status"), int)]),
        "ok": ok,
        "blocked": bad,
        "block_rate": round(bad / max(1, ok + bad), 3),
        "results": results,
    }


if __name__ == "__main__":
    R = "https://codelibrary.amlegal.com"
    C = "mingojunction/latest/mingojunction_oh"
    urls = [f"{R}/api/render-section/{C}/0-0-0-549/{i}/" for i in range(5, 11)]
    urls += [f"{R}/api/sec-info/{C}/0-0-0-549/", f"{R}/api/section-toc/67975347/"]
    urls += [f"{R}/regions/il", f"{R}/regions/tx", f"{R}/codes/chicago", f"{R}/regions/ny"]
    out = measure(urls)
    print(json.dumps({k: v for k, v in out.items() if k != "results"}, indent=2))
