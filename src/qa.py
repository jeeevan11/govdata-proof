"""Validation and QA protocol (brief section 9).

Everything here reads the database and reports. Nothing here fixes anything --
a check that silently repairs its own subject is not a check.
"""
from __future__ import annotations

import hashlib
import json
import random
import re
import sqlite3

from . import config, db

DERIVED_TABLES = ("jurisdictions", "codes", "nodes", "sections", "history_events")
SPOT_CHECK_SEED = 20260730  # fixed so the sample is reproducible and auditable


def structural_sanity(conn: sqlite3.Connection) -> list[dict]:
    """Per-code structural checks. Duplicates and orphans must both be zero."""
    out = []
    codes = conn.execute(
        "SELECT c.id, c.title, c.doc_type, j.name, j.state, j.slug "
        "FROM codes c JOIN jurisdictions j ON j.id = c.jurisdiction_id ORDER BY c.id"
    ).fetchall()
    for c in codes:
        one = lambda sql, *a: conn.execute(sql, a).fetchone()[0]  # noqa: E731
        nodes = one("SELECT COUNT(*) FROM nodes WHERE code_id = ?", c["id"])
        sections = one(
            "SELECT COUNT(*) FROM sections s JOIN nodes n ON n.id = s.node_id "
            "WHERE n.code_id = ?",
            c["id"],
        )
        max_depth = one("SELECT COALESCE(MAX(depth), -1) FROM nodes WHERE code_id = ?", c["id"])
        empty = one(
            "SELECT COUNT(*) FROM sections s JOIN nodes n ON n.id = s.node_id "
            "WHERE n.code_id = ? AND (s.body_text IS NULL OR TRIM(s.body_text) = '')",
            c["id"],
        )
        dup = one(
            "SELECT COUNT(*) FROM (SELECT node_uid FROM nodes WHERE code_id = ? "
            "GROUP BY node_uid HAVING COUNT(*) > 1)",
            c["id"],
        )
        orphan = one(
            "SELECT COUNT(*) FROM nodes n WHERE n.code_id = ? AND n.parent_id IS NOT NULL "
            "AND NOT EXISTS (SELECT 1 FROM nodes p WHERE p.id = n.parent_id)",
            c["id"],
        )
        cross = one(
            "SELECT COUNT(*) FROM nodes n JOIN nodes p ON p.id = n.parent_id "
            "WHERE n.code_id = ? AND p.code_id <> n.code_id",
            c["id"],
        )
        depth_bad = one(
            "SELECT COUNT(*) FROM nodes n JOIN nodes p ON p.id = n.parent_id "
            "WHERE n.code_id = ? AND n.depth <> p.depth + 1",
            c["id"],
        )
        out.append(
            {
                "code_id": c["id"],
                "town": f"{c['name']}, {c['state']}",
                "slug": c["slug"],
                "doc_type": c["doc_type"],
                "nodes": nodes,
                "sections": sections,
                "max_depth": max_depth,
                "empty_bodies": empty,
                "pct_empty_bodies": round(100 * empty / sections, 1) if sections else 0.0,
                "duplicate_node_uid": dup,
                "orphan_nodes": orphan,
                "cross_code_parents": cross,
                "depth_inconsistent": depth_bad,
                "anomaly_under_50_sections": sections < 50,
            }
        )
    return out


def history_coverage(conn: sqlite3.Connection) -> list[dict]:
    """Per-town parse coverage.

    Reported two ways on purpose. `state_statute` rows are cross-references to
    state law, not local legislative events -- the brief puts them out of scope --
    so counting them alongside ordinance citations would flatter or distort the
    number depending on the town. Both totals are shown.
    """
    rows = conn.execute(
        """
        SELECT j.name || ', ' || j.state AS town,
               -- LEFT JOIN means every node appears; only count the ones that
               -- actually have a sections row.
               COUNT(DISTINCT CASE WHEN s.node_id IS NOT NULL THEN n.id END) AS sections,
               COUNT(DISTINCT n.id)                                          AS nodes,
               COUNT(DISTINCT CASE WHEN s.history_raw IS NOT NULL THEN n.id END) AS with_notes,
               COUNT(h.id)                                                 AS fragments,
               SUM(h.parse_status = 'full')                                AS full,
               SUM(h.parse_status = 'partial')                             AS partial,
               SUM(h.parse_status = 'raw_only')                            AS raw_only,
               SUM(h.instrument_type = 'state_statute')                    AS state_statute,
               SUM(h.instrument_type NOT IN ('state_statute'))             AS legislative
        FROM nodes n
        JOIN codes c ON c.id = n.code_id
        JOIN jurisdictions j ON j.id = c.jurisdiction_id
        LEFT JOIN sections s ON s.node_id = n.id
        LEFT JOIN history_events h ON h.section_node_id = n.id
        GROUP BY town ORDER BY town
        """
    ).fetchall()
    out = []
    for r in rows:
        frags = r["fragments"] or 0
        leg = r["legislative"] or 0
        leg_full = conn.execute(
            """
            SELECT COUNT(*) FROM history_events h
            JOIN nodes n ON n.id = h.section_node_id
            JOIN codes c ON c.id = n.code_id
            JOIN jurisdictions j ON j.id = c.jurisdiction_id
            WHERE j.name || ', ' || j.state = ?
              AND h.instrument_type <> 'state_statute' AND h.parse_status = 'full'
            """,
            (r["town"],),
        ).fetchone()[0]
        out.append(
            {
                "town": r["town"],
                "nodes": r["nodes"],
                "sections": r["sections"],
                "sections_with_notes": r["with_notes"] or 0,
                "fragments": frags,
                "full": r["full"] or 0,
                "partial": r["partial"] or 0,
                "raw_only": r["raw_only"] or 0,
                "pct_full_all": round(100 * (r["full"] or 0) / frags, 1) if frags else 0.0,
                "state_statute_refs": r["state_statute"] or 0,
                "legislative_fragments": leg,
                "pct_full_legislative": round(100 * leg_full / leg, 1) if leg else 0.0,
            }
        )
    return out


CONTENT_PAGE_RE = re.compile(
    r"^(https://codelibrary\.amlegal\.com/codes/[^/]+/[^/]+/[^/]+)/[^/]+$"
)
RENDER_API_RE = re.compile(
    r"^https://codelibrary\.amlegal\.com/api/render-(?:section|doc)/"
    r"([^/]+)/([^/]+)/([^/]+)/"
)


def _live_url(source_url: str | None, node_uid: str | None) -> str | None:
    """Resolvable viewer URL for a node, derived from its own source URL."""
    if not source_url or not node_uid:
        return None
    m = CONTENT_PAGE_RE.match(source_url)
    if m:
        return f"{m.group(1)}/{node_uid}"
    m = RENDER_API_RE.match(source_url)
    if m:
        client, version, code_slug = m.groups()
        return (
            f"https://codelibrary.amlegal.com/codes/{client}/{version}/{code_slug}/{node_uid}"
        )
    return None


def spot_check(conn: sqlite3.Connection, sample: int = 20) -> list[dict]:
    """Sample sections for manual eyeballing against the live pages (section 9)."""
    rows = conn.execute(
        "SELECT n.id, n.number, n.heading, n.level_label, n.node_uid, n.source_url, "
        "       s.body_text, s.history_raw, s.content_hash, j.name, j.state, j.slug "
        "FROM sections s JOIN nodes n ON n.id = s.node_id "
        "JOIN codes c ON c.id = n.code_id JOIN jurisdictions j ON j.id = c.jurisdiction_id "
        "ORDER BY n.id"
    ).fetchall()
    rng = random.Random(SPOT_CHECK_SEED)
    picked = rows if len(rows) <= sample else rng.sample(rows, sample)
    out = []
    for r in sorted(picked, key=lambda x: x["id"]):
        body = r["body_text"] or ""
        out.append(
            {
                "town": f"{r['name']}, {r['state']}",
                "number": r["number"],
                "heading": r["heading"],
                "level": r["level_label"],
                "node_uid": r["node_uid"],
                "body_head": body[:200],
                "body_chars": len(body),
                "history_raw": r["history_raw"],
                "content_hash": r["content_hash"][:12] if r["content_hash"] else None,
                # Derived from the row's own source_url by swapping the trailing
                # doc_id, so it is a real resolvable page. Never synthesised from
                # the slug -- the code slug is not `{slug}_x` and guessing it would
                # produce a link that 404s, which is worse than no link.
                "live_url": _live_url(r["source_url"], r["node_uid"]),
                "source_url": r["source_url"],
            }
        )
    return out


def cross_check_titles(conn: sqlite3.Connection) -> dict:
    """Independent check on `nodes.number` / `nodes.heading`.

    Those two columns are parsed from the chapter's own table-of-contents links.
    The rendered payload for the same doc_id carries a separate `title` field,
    produced by the publisher independently of the TOC. If our split of the TOC
    title is right, it must be consistent with that field.

    This is the substitute for the brief's "eyeball 20 sections against the live
    pages" step: the live pages can no longer be fetched, so the check is run
    against the cached responses those pages returned, using a field the
    extraction did not read.
    """
    import json as _json
    import unicodedata

    from .fetcher import PoliteFetcher
    from .redux_state import extract

    cfg = config.load()
    f = PoliteFetcher(cfg, conn, offline=True)
    rows = conn.execute(
        "SELECT n.number, n.heading, n.level_label, n.node_uid, s.content_hash "
        "FROM sections s JOIN nodes n ON n.id = s.node_id ORDER BY n.node_uid"
    ).fetchall()
    agree, mismatches = 0, []
    for r in rows:
        log = conn.execute(
            "SELECT url FROM fetch_log WHERE content_hash = ? LIMIT 1", (r["content_hash"],)
        ).fetchone()
        if log is None:
            mismatches.append({"number": r["number"], "why": "content_hash not in fetch_log"})
            continue
        text = f.get(log["url"]).text
        if "/api/" in log["url"]:
            title = _json.loads(text).get("title")
        else:
            items = extract(text)["sections"]["items"]
            title = next(
                (v.get("title") for v in items.values() if v.get("doc_id") == r["node_uid"]), None
            )
        norm = lambda s: unicodedata.normalize("NFC", (s or "")).lower()  # noqa: E731
        title_l = norm(title)
        # The payload title may carry the level word the TOC title also carried
        # ("CHAPTER 101 Codified Ordinances"), so require the number and heading
        # to appear in it rather than requiring a prefix match.
        num_ok = bool(r["number"]) and r["number"].lower() in title_l
        head_ok = (not r["heading"]) or norm(r["heading"]).rstrip(".") in title_l
        if num_ok and head_ok:
            agree += 1
        else:
            mismatches.append(
                {
                    "number": r["number"],
                    "heading": r["heading"],
                    "payload_title": title,
                    "number_found": num_ok,
                    "heading_found": head_ok,
                }
            )
    f.close()
    return {
        "checked": len(rows),
        "agree": agree,
        "mismatches": mismatches,
        "note": (
            "nodes.number/heading are parsed from the chapter table of contents; "
            "the payload `title` field is an independent publisher field."
        ),
    }


def derived_fingerprint(conn: sqlite3.Connection) -> dict:
    """Content hash of every derived table, for the determinism check.

    Timestamps are not excluded because none are generated at run time: every
    `fetched_at` / `discovered_at` value is copied from the cached response that
    produced the row.
    """
    per_table = {}
    hasher = hashlib.sha256()
    for table in DERIVED_TABLES:
        cols = [r[1] for r in conn.execute(f"PRAGMA table_info({table})")]
        order = ", ".join(cols)
        rows = conn.execute(f"SELECT {order} FROM {table} ORDER BY {order}").fetchall()
        th = hashlib.sha256()
        for row in rows:
            th.update(json.dumps(list(row), default=str, sort_keys=True).encode())
        digest = th.hexdigest()
        per_table[table] = {"rows": len(rows), "sha256": digest}
        hasher.update(f"{table}:{digest}".encode())
    return {"tables": per_table, "combined_sha256": hasher.hexdigest()}


HOSTS = {
    "codelibrary.amlegal.com": "%codelibrary.amlegal.com%",
    "webapi.legistar.com": "%webapi.legistar.com%",
}


def request_posture(conn: sqlite3.Connection) -> dict:
    """Request accounting, broken down per host.

    Per host, not pooled: only one of these hosts ever challenged us, and a
    combined block rate silently dilutes the publisher's 45.8% with Legistar's
    zero. That would understate the single most important number in the project.
    """
    one = lambda sql, *a: conn.execute(sql, a).fetchone()[0]  # noqa: E731
    hosts = {}
    for name, pattern in HOSTS.items():
        total = one("SELECT COUNT(*) FROM fetch_log WHERE url LIKE ?", pattern)
        if not total:
            continue
        robots = one(
            "SELECT COUNT(*) FROM fetch_log WHERE url LIKE ? AND url LIKE '%robots.txt'", pattern
        )
        blocked = one(
            "SELECT COUNT(*) FROM fetch_log WHERE url LIKE ? AND http_status IN (403, 429)",
            pattern,
        )
        non_robots = total - robots
        hosts[name] = {
            "total": total,
            "robots": robots,
            "non_robots": non_robots,
            "blocked": blocked,
            "block_rate_non_robots": round(blocked / non_robots, 3) if non_robots else 0.0,
            "by_status": {
                str(r[0]): r[1]
                for r in conn.execute(
                    "SELECT http_status, COUNT(*) FROM fetch_log WHERE url LIKE ? "
                    "GROUP BY http_status ORDER BY http_status",
                    (pattern,),
                )
            },
        }
    return {
        "total_requests": one("SELECT COUNT(*) FROM fetch_log"),
        "distinct_urls": one("SELECT COUNT(DISTINCT url) FROM fetch_log"),
        "by_host": hosts,
    }


def run_all(sample: int = 20) -> dict:
    cfg = config.load()
    conn = db.connect(cfg.db_path)
    report = {
        "request_posture": request_posture(conn),
        "structural_sanity": structural_sanity(conn),
        "history_coverage": history_coverage(conn),
        "spot_check": spot_check(conn, sample),
        "cross_check_titles": cross_check_titles(conn),
        "fingerprint": derived_fingerprint(conn),
    }
    conn.close()
    return report


if __name__ == "__main__":
    print(json.dumps(run_all(), indent=2, default=str))
