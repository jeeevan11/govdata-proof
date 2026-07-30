"""Rebuild every derived table from the on-disk cache. No network access.

`fetch_log` and the cached responses under `data/raw/` are the ground truth and
are never rewritten here. Everything else -- jurisdictions, codes, nodes,
sections, history_events -- is dropped and rebuilt, which is what makes the
determinism check in section 9 meaningful: same cache in, byte-identical
relational output every time.

No row written by this module carries a wall-clock timestamp. Every `fetched_at`
and `discovered_at` comes from the cached response that produced the row, so
re-running tomorrow produces the same database as today.
"""
from __future__ import annotations

import json
import re
import sqlite3

from . import config, db, loader
from .fetcher import NotCached, PoliteFetcher
from .redux_state import StateNotFound, extract

DERIVED_TABLES = ("history_events", "sections", "nodes", "codes", "jurisdictions")
SECTION_TOC_ID = re.compile(r"/api/section-toc/(\d+)/")
CONTENT_PAGE = re.compile(r"^https://codelibrary\.amlegal\.com/codes/[^/]+/[^/]+/[^/]+/[^/]+$")


def reset_derived(conn: sqlite3.Connection) -> None:
    for table in DERIVED_TABLES:
        conn.execute(f"DELETE FROM {table}")
    conn.commit()
    # The primary keys are rowid aliases without AUTOINCREMENT, so after a full
    # DELETE the next insert starts again at 1. That is what lets a rebuild
    # reproduce identical ids, and therefore an identical database hash.


def item_payloads(f: PoliteFetcher, conn: sqlite3.Connection) -> list[dict]:
    """Every rendered item we hold, from either the JSON API or an SSR page.

    A section's HTML reaches the cache two ways: `/api/render-section/` and
    `/api/render-doc/` return it as JSON, and an SSR content page embeds the
    current item inside `window._redux_state`. Both are the publisher's own
    payload for that doc_id; both are used.
    """
    out: list[dict] = []
    rows = conn.execute(
        "SELECT url, content_hash, fetched_at FROM fetch_log WHERE http_status = 200 ORDER BY id"
    ).fetchall()
    seen: set[str] = set()
    for row in rows:
        url = row["url"]
        if url in seen:
            continue
        seen.add(url)
        try:
            if "/api/render-section/" in url or "/api/render-doc/" in url:
                payload = json.loads(f.get(url).text)
                items = [payload]
            elif CONTENT_PAGE.match(url):
                state = extract(f.get(url).text)
                items = list((state.get("sections") or {}).get("items", {}).values())
            else:
                continue
        except (NotCached, StateNotFound, json.JSONDecodeError):
            continue
        for item in items:
            if not isinstance(item, dict) or not item.get("doc_id"):
                continue
            out.append(
                {
                    "doc_id": item["doc_id"],
                    "title": item.get("title"),
                    "html": item.get("html") or "",
                    "source_url": url,
                    "content_hash": row["content_hash"],
                    "fetched_at": row["fetched_at"],
                }
            )
    return out


def rebuild(verbose: bool = True) -> dict:
    cfg = config.load()
    conn = db.init(cfg.db_path)
    f = PoliteFetcher(cfg, conn, offline=True)
    root = cfg["publisher_root"]
    report: dict = {}

    def say(msg: str) -> None:
        if verbose:
            print(msg, flush=True)

    reset_derived(conn)

    say("D1  jurisdiction index (cached regions only)")
    report["jurisdictions"] = loader.load_jurisdictions(f, conn, root)
    j = report["jurisdictions"]
    say(
        f"    {j['jurisdictions']} jurisdictions from {len(j['regions_loaded'])}"
        f"/{j['regions_available']} regions: {', '.join(j['regions_loaded'])}"
    )

    say("D2  codes and top-level hierarchy")
    town_slugs = []
    for slug in sorted({m.group(1) for m in
                        (re.match(r"^https://codelibrary\.amlegal\.com/codes/([^/]+)$", r["url"])
                         for r in conn.execute(
                             "SELECT url FROM fetch_log WHERE http_status=200 ORDER BY id"))
                        if m}):
        try:
            ids = loader.load_code(f, conn, root, slug)
        except (NotCached, RuntimeError) as exc:
            say(f"    skip {slug}: {exc}")
            continue
        town_slugs.append(slug)
        say(f"    {slug}: {len(ids)} code document(s)")
    report["towns"] = town_slugs

    say("D2  interior hierarchy from cached /api/section-toc/")
    pending = [
        int(m.group(1))
        for m in (
            SECTION_TOC_ID.search(r["url"])
            for r in conn.execute(
                "SELECT url FROM fetch_log WHERE http_status=200 AND url LIKE '%/api/section-toc/%' "
                "ORDER BY id"
            )
        )
        if m
    ]
    code_ids = [r["id"] for r in conn.execute("SELECT id FROM codes ORDER BY id")]
    added = 0
    # Parents must exist before children, so iterate until no further progress.
    while pending:
        progress = False
        still: list[int] = []
        for api_id in pending:
            placed = False
            for code_id in code_ids:
                try:
                    added += loader.load_children_from_section_toc(f, conn, code_id, api_id)
                    placed = progress = True
                    break
                except RuntimeError:
                    continue
                except NotCached:
                    placed = True
                    break
            if not placed:
                still.append(api_id)
        if not progress:
            break
        pending = still
    say(f"    {added} child nodes attached; {len(pending)} section-toc payload(s) unplaceable")
    report["section_toc_unplaced"] = pending

    say("D2  chapter contents from each chapter's own rendered TOC")
    payloads = item_payloads(f, conn)
    chap_added = 0
    for item in payloads:
        node = conn.execute(
            "SELECT id, code_id, level_label FROM nodes WHERE node_uid = ?", (item["doc_id"],)
        ).fetchone()
        if node is None or node["level_label"] != "CHAPTER":
            continue
        chap_added += loader.load_children_from_chaptoc(
            conn, node["code_id"], item["doc_id"], item["html"], item["source_url"]
        )
    say(f"    {chap_added} section nodes attached from chapter tables of contents")

    say("D2  section bodies")
    body_stats = {
        "payloads": 0,
        "sections_written": 0,
        "tables_flattened": 0,
        "unmatched": [],
        "rejected_trailing": [],
    }
    for item in payloads:
        node = conn.execute(
            "SELECT id FROM nodes WHERE node_uid = ?", (item["doc_id"],)
        ).fetchone()
        body_stats["payloads"] += 1
        if node is None:
            body_stats["unmatched"].append(item["doc_id"])
            continue
        parsed = loader.to_text(item["html"])
        body_stats["tables_flattened"] += parsed["tables_flattened"]
        hist, rejected = loader.trailing_parentheticals(parsed["body_text"])
        body_stats["rejected_trailing"].extend(
            {"doc_id": item["doc_id"], "group": g} for g in rejected
        )
        conn.execute(
            "INSERT OR REPLACE INTO sections (node_id, body_text, history_raw, content_hash, "
            "fetched_at) VALUES (?,?,?,?,?)",
            (node["id"], parsed["body_text"], hist, item["content_hash"], item["fetched_at"]),
        )
        body_stats["sections_written"] += 1
    conn.commit()
    say(
        f"    {body_stats['sections_written']} section bodies from "
        f"{body_stats['payloads']} payloads; {len(body_stats['unmatched'])} unmatched"
    )
    report["bodies"] = body_stats

    say("D4  history events")
    report["history"] = loader.load_history_events(conn)
    h = report["history"]
    say(
        f"    {h['fragments']} fragments from {h['notes']} notes -- "
        f"full {h['full']}, partial {h['partial']}, raw_only {h['raw_only']}"
    )

    f.close()
    conn.close()
    return report


if __name__ == "__main__":
    import json as _json

    print(_json.dumps(rebuild(), indent=2, default=str))
