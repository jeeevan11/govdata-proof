"""Phase 1 (D1): the complete jurisdiction index for American Legal Publishing.

Two request tiers, nothing more:
    GET /                -> clients.clientRegions  (the state list)
    GET /regions/{slug}  -> clients.regionDetails.clients  (that state's municipalities)

Both lists come from the page's own embedded redux state, so the names and slugs
are the publisher's own values rather than text scraped out of rendered markup.
"""
from __future__ import annotations

import sqlite3

from .fetcher import PoliteFetcher
from .redux_state import extract

INDEX_SLUG = "_index"


def fetch_regions(f: PoliteFetcher, root: str) -> list[dict]:
    r = f.get(root.rstrip("/") + "/", INDEX_SLUG)
    state = extract(r.text)
    regions = state["clients"]["clientRegions"]
    if not regions:
        raise RuntimeError("landing page returned no regions -- site structure changed")
    return regions


def fetch_region_clients(
    f: PoliteFetcher, root: str, region_slug: str
) -> tuple[list[dict], str, str]:
    url = f"{root.rstrip('/')}/regions/{region_slug}"
    r = f.get(url, INDEX_SLUG)
    detail = extract(r.text)["clients"].get("regionDetails") or {}
    return (detail.get("clients") or []), url, r.fetched_at


def build_index(f: PoliteFetcher, conn: sqlite3.Connection, root: str) -> dict:
    """Crawl the whole publisher index into `jurisdictions`. Idempotent."""
    regions = fetch_regions(f, root)
    stats = {"regions": len(regions), "jurisdictions": 0, "by_state": {}}
    for region in regions:
        rslug = region["slug"]
        clients, url, fetched_at = fetch_region_clients(f, root, rslug)
        state_code = rslug.upper()
        for c in clients:
            slug = c["slug"]
            conn.execute(
                "INSERT OR IGNORE INTO jurisdictions "
                "(publisher, name, state, slug, library_url, in_scope, discovered_at) "
                "VALUES ('american_legal', ?, ?, ?, ?, 0, ?)",
                (
                    c["name"],
                    state_code,
                    slug,
                    f"{root.rstrip('/')}/codes/{slug}",
                    # The response's own timestamp, not wall clock: re-running the
                    # index from cache must reproduce identical rows.
                    fetched_at,
                ),
            )
        conn.commit()
        stats["by_state"][state_code] = len(clients)
        stats["jurisdictions"] += len(clients)
        print(f"  {state_code}: {len(clients):5d} jurisdictions", flush=True)
    return stats
