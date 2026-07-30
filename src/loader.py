"""Build the relational data from the on-disk cache. Makes no network requests.

Every function here reads cached responses via `PoliteFetcher(offline=True)`, so
running the loader after the crawl was stopped cannot possibly touch the
publisher -- an uncached URL raises `NotCached` instead of being fetched.

Provenance is attached at every level: each row carries the `source_url` it came
from, the `fetched_at` of that response, and (for sections) the `content_hash`
recorded in `fetch_log`, which names the exact file under `data/raw/`.
"""
from __future__ import annotations

import json
import re
import sqlite3

from . import history as H
from .fetcher import NotCached, PoliteFetcher, utcnow
from .htmltext import to_text, trailing_parentheticals
from .redux_state import StateNotFound, extract

# --- level labels ------------------------------------------------------------
# The brief says to use what the code itself uses. Ohio American Legal codes are
# organised PART > TITLE > CHAPTER > section, so PART is added to the section-5
# enum rather than flattening it to OTHER. Documented in README.
LEVEL_PATTERNS = [
    (re.compile(r"^\s*PART\b", re.I), "PART"),
    (re.compile(r"^\s*TITLE\b", re.I), "TITLE"),
    (re.compile(r"^\s*(?:CHAPTER|CHAP\.|CH\.)\b", re.I), "CHAPTER"),
    (re.compile(r"^\s*ARTICLE\b", re.I), "ARTICLE"),
    (re.compile(r"^\s*DIVISION\b", re.I), "DIVISION"),
    (re.compile(r"^\s*SUBCHAPTER\b", re.I), "DIVISION"),
    (re.compile(r"^\s*APPENDIX\b", re.I), "APPENDIX"),
    (re.compile(r"EDITOR[''’]?S?\s+NOTE", re.I), "EDITORS_NOTE"),
    (re.compile(r"^\s*CHARTER\b", re.I), "CHARTER"),
]
# A leading statutory number such as "101.01" or "92.15" or "4-4-010".
SECTION_NUMBER = re.compile(r"^\s*(?P<num>\d+[A-Za-z]?(?:[.\-]\d+[A-Za-z]?)+)\s+(?P<rest>.*)$", re.S)
# "CHAPTER 101 Codified Ordinances" / "PART ONE - ADMINISTRATIVE CODE"
LABELLED = re.compile(
    r"^\s*(?:PART|TITLE|CHAPTER|CHAP\.|CH\.|ARTICLE|DIVISION|SUBCHAPTER|APPENDIX)\s+"
    r"(?P<num>[A-Za-z0-9][\w.\-]*)\s*[-–—:]?\s*(?P<rest>.*)$",
    re.I | re.S,
)


def classify_level(title: str, *, is_leaf_with_text: bool = False) -> str:
    for pattern, label in LEVEL_PATTERNS:
        if pattern.search(title or ""):
            return label
    if SECTION_NUMBER.match(title or ""):
        return "SECTION"
    if is_leaf_with_text:
        return "SECTION"
    return "OTHER"


def split_number_heading(title: str) -> tuple[str | None, str | None]:
    """Split a TOC title into its verbatim number token and its heading.

    Nothing is normalised: "101.01" stays "101.01", "ONE" stays "ONE".
    """
    title = (title or "").strip()
    if not title:
        return None, None
    m = LABELLED.match(title)
    if m:
        return m.group("num").strip() or None, (m.group("rest") or "").strip() or None
    m = SECTION_NUMBER.match(title)
    if m:
        return m.group("num").strip() or None, (m.group("rest") or "").strip() or None
    return None, title


# --- cache readers -----------------------------------------------------------


def _json(f: PoliteFetcher, url: str) -> tuple[dict, str, str]:
    r = f.get(url)
    return json.loads(r.text), r.fetched_at, r.content_hash


def _state(f: PoliteFetcher, url: str) -> tuple[dict, str, str]:
    r = f.get(url)
    return extract(r.text), r.fetched_at, r.content_hash


# --- D1: jurisdictions -------------------------------------------------------


def load_jurisdictions(f: PoliteFetcher, conn: sqlite3.Connection, root: str) -> dict:
    """Load every region page that is present in the cache.

    Returns which regions were loaded and which are missing, so the partial
    coverage is a reported fact rather than an unstated gap.
    """
    landing, _, _ = _state(f, root.rstrip("/") + "/")
    regions = landing["clients"]["clientRegions"]
    loaded, missing, blocked = [], [], []
    total = 0
    for region in regions:
        url = f"{root.rstrip('/')}/regions/{region['slug']}"
        try:
            state, fetched_at, _ = _state(f, url)
        except NotCached:
            missing.append(region["slug"])
            continue
        except StateNotFound:
            # Cached response exists but carries no page model: it is a Cloudflare
            # challenge page, not content. Recorded separately from "never tried"
            # so the two causes of missing coverage stay distinguishable.
            blocked.append(region["slug"])
            continue
        detail = state["clients"].get("regionDetails") or {}
        clients = detail.get("clients") or []
        for c in clients:
            conn.execute(
                "INSERT OR IGNORE INTO jurisdictions "
                "(publisher, name, state, slug, library_url, in_scope, discovered_at) "
                "VALUES ('american_legal', ?, ?, ?, ?, 0, ?)",
                (
                    c["name"],
                    region["slug"].upper(),
                    c["slug"],
                    f"{root.rstrip('/')}/codes/{c['slug']}",
                    fetched_at,
                ),
            )
        conn.commit()
        loaded.append(region["slug"].upper())
        total += len(clients)
    return {
        "regions_available": len(regions),
        "regions_loaded": loaded,
        "regions_missing": missing,
        "regions_blocked": blocked,
        "jurisdictions": total,
    }


# --- D2/D3: codes ------------------------------------------------------------


def load_code(f: PoliteFetcher, conn: sqlite3.Connection, root: str, slug: str) -> list[int]:
    """Load a town's code rows (one per document in its version TOC)."""
    url = f"{root.rstrip('/')}/codes/{slug}"
    state, fetched_at, _ = _state(f, url)
    version = state["codes"].get("selectedVersion") or {}
    jur = conn.execute("SELECT id FROM jurisdictions WHERE slug = ?", (slug,)).fetchone()
    if jur is None:
        raise RuntimeError(f"jurisdiction {slug!r} not indexed; load_jurisdictions first")

    currency_raw = version.get("currency_info") or None
    ref, iso = parse_currency(currency_raw)

    code_ids = []
    for doc in version.get("toc") or []:
        title = doc.get("title") or ""
        doc_type = "charter" if re.search(r"\bcharter\b", title, re.I) else "code_of_ordinances"
        # Idempotent by (jurisdiction, title, doc_type). A plain INSERT here meant
        # that running the crawler after the pipeline created a SECOND code row for
        # the same town, silently duplicating its whole top-level tree. Both entry
        # points legitimately load a town's code, so this must be an upsert.
        existing = conn.execute(
            "SELECT id FROM codes WHERE jurisdiction_id = ? AND IFNULL(title, '') = ? "
            "AND doc_type = ?",
            (jur["id"], title, doc_type),
        ).fetchone()
        if existing is None:
            cur = conn.execute(
                "INSERT INTO codes (jurisdiction_id, title, doc_type, codified_through_raw, "
                "codified_through_ref, codified_through_date, source_url, fetched_at) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (jur["id"], title, doc_type, currency_raw, ref, iso, url, fetched_at),
            )
            code_id = cur.lastrowid
        else:
            code_id = existing["id"]
            conn.execute(
                "UPDATE codes SET codified_through_raw = ?, codified_through_ref = ?, "
                "codified_through_date = ?, source_url = ?, fetched_at = ? WHERE id = ?",
                (currency_raw, ref, iso, url, fetched_at, code_id),
            )
        code_ids.append(code_id)
        conn.execute("UPDATE jurisdictions SET in_scope = 1 WHERE id = ?", (jur["id"],))
        _load_top_level(conn, code_id, doc, url)
    conn.commit()
    return code_ids


# "Local legislation current through January 1, 2025  |  State legislation ..."
_CURRENCY_LOCAL = re.compile(r"local\s+legislation[^|]*", re.I)
_CURRENCY_INSTRUMENT = re.compile(
    r"\b(?:Ord(?:inance)?\.?|Res(?:olution)?\.?)\s*(?:No\.?\s*)?(?P<ref>[\w\-]+)", re.I
)


def parse_currency(raw: str | None) -> tuple[str | None, str | None]:
    """Parse the currency stamp.

    Convention (deviation from section 5, documented in README): this publisher
    states two currency claims separated by "|" -- local and state legislation.
    The parsed columns describe the LOCAL claim, since that is the one tied to
    municipal ordinance activity. The full string is kept in
    `codified_through_raw` either way.
    """
    if not raw:
        return None, None
    m = _CURRENCY_LOCAL.search(raw)
    segment = m.group(0) if m else raw.split("|")[0]
    ref = None
    mi = _CURRENCY_INSTRUMENT.search(segment)
    if mi:
        ref = mi.group("ref").strip()
    _, iso, _ = H.parse_date(segment)
    return ref, iso


def _load_top_level(conn: sqlite3.Connection, code_id: int, doc: dict, source_url: str) -> None:
    for ordinal, entry in enumerate(doc.get("sections") or []):
        title = entry.get("title") or ""
        number, heading = split_number_heading(title)
        conn.execute(
            "INSERT OR IGNORE INTO nodes (code_id, parent_id, depth, ordinal, level_label, "
            "number, heading, node_uid, source_url) VALUES (?,?,?,?,?,?,?,?,?)",
            (
                code_id,
                None,
                0,
                ordinal,
                classify_level(title),
                number,
                heading,
                entry.get("doc_id"),
                source_url,
            ),
        )


# --- D2: hierarchy -----------------------------------------------------------


def load_children_from_section_toc(
    f: PoliteFetcher, conn: sqlite3.Connection, code_id: int, node_id_api: int
) -> int:
    """Attach one node's children from a cached /api/section-toc/ response."""
    url = f"https://codelibrary.amlegal.com/api/section-toc/{node_id_api}/"
    payload, _, _ = _json(f, url)
    parent_uid = payload["doc_id"]
    parent = conn.execute(
        "SELECT id, depth FROM nodes WHERE code_id = ? AND node_uid = ?", (code_id, parent_uid)
    ).fetchone()
    if parent is None:
        raise RuntimeError(f"parent node {parent_uid} not present for code {code_id}")
    added = 0
    for ordinal, child in enumerate(payload.get("children") or []):
        title = child.get("title") or ""
        number, heading = split_number_heading(title)
        conn.execute(
            "INSERT OR IGNORE INTO nodes (code_id, parent_id, depth, ordinal, level_label, "
            "number, heading, node_uid, source_url) VALUES (?,?,?,?,?,?,?,?,?)",
            (
                code_id,
                parent["id"],
                parent["depth"] + 1,
                ordinal,
                classify_level(title),
                number,
                heading,
                child.get("doc_id"),
                url,
            ),
        )
        added += 1
    conn.commit()
    return added


CHAPTOC_LINK = re.compile(
    r'<div\s+className="ChapToc">(?P<inner>.*?)</div>', re.S | re.I
)
CHAPTOC_DOCID = re.compile(r"pathname:\s*'[^']*?/([^/']+)'\s*,")
TAGS = re.compile(r"<[^>]+>")


def load_children_from_chaptoc(
    conn: sqlite3.Connection, code_id: int, chapter_uid: str, item_html: str, source_url: str
) -> int:
    """Attach a chapter's section children from the chapter's own rendered TOC.

    The chapter page carries the publisher's chapter table of contents: one
    entry per section, each an internal link naming the section's doc_id, its
    verbatim number, and its heading. That is the publisher's own ordering.
    """
    import html as htmllib

    parent = conn.execute(
        "SELECT id, depth FROM nodes WHERE code_id = ? AND node_uid = ?", (code_id, chapter_uid)
    ).fetchone()
    if parent is None:
        raise RuntimeError(f"chapter node {chapter_uid} not present")
    added = 0
    for ordinal, m in enumerate(CHAPTOC_LINK.finditer(item_html)):
        inner = m.group("inner")
        dm = CHAPTOC_DOCID.search(inner)
        if not dm:
            continue
        doc_id = dm.group(1)
        link_text = re.search(r">([^<]*)</Link>", inner)
        number = htmllib.unescape(link_text.group(1)).strip() if link_text else None
        after = inner.split("</Link>", 1)[1] if "</Link>" in inner else inner
        heading = re.sub(r"\s+", " ", htmllib.unescape(TAGS.sub(" ", after))).strip() or None
        conn.execute(
            "INSERT OR IGNORE INTO nodes (code_id, parent_id, depth, ordinal, level_label, "
            "number, heading, node_uid, source_url) VALUES (?,?,?,?,?,?,?,?,?)",
            (
                code_id,
                parent["id"],
                parent["depth"] + 1,
                ordinal,
                "SECTION",
                number,
                heading,
                doc_id,
                source_url,
            ),
        )
        added += 1
    conn.commit()
    return added


# --- D2: section bodies ------------------------------------------------------


def load_section_bodies(f: PoliteFetcher, conn: sqlite3.Connection, code_id: int) -> dict:
    """Load body text for every cached render payload belonging to this code.

    Driven off `fetch_log`, so it loads exactly what was legitimately retrieved
    and nothing else.
    """
    rows = conn.execute(
        "SELECT url, content_hash, cache_path, fetched_at FROM fetch_log "
        "WHERE http_status = 200 AND (url LIKE '%/api/render-section/%' "
        "OR url LIKE '%/api/render-doc/%') ORDER BY id"
    ).fetchall()
    stats = {"payloads": 0, "sections_written": 0, "tables_flattened": 0, "unmatched_nodes": []}
    for row in rows:
        payload, _, _ = _json(f, row["url"])
        doc_id = payload.get("doc_id")
        node = conn.execute(
            "SELECT id FROM nodes WHERE code_id = ? AND node_uid = ?", (code_id, doc_id)
        ).fetchone()
        stats["payloads"] += 1
        if node is None:
            stats["unmatched_nodes"].append(doc_id)
            continue
        parsed = to_text(payload.get("html") or "")
        stats["tables_flattened"] += parsed["tables_flattened"]
        hist, _rejected = trailing_parentheticals(parsed["body_text"])
        conn.execute(
            "INSERT OR REPLACE INTO sections (node_id, body_text, history_raw, content_hash, "
            "fetched_at) VALUES (?,?,?,?,?)",
            (node["id"], parsed["body_text"], hist, row["content_hash"], row["fetched_at"]),
        )
        stats["sections_written"] += 1
    conn.commit()
    return stats


# --- D4: history events ------------------------------------------------------


def load_history_events(conn: sqlite3.Connection) -> dict:
    """Parse every captured history_raw into ordered history_events rows."""
    conn.execute("DELETE FROM history_events")
    rows = conn.execute(
        "SELECT node_id, history_raw FROM sections WHERE history_raw IS NOT NULL"
    ).fetchall()
    counts = {"notes": 0, "fragments": 0, "full": 0, "partial": 0, "raw_only": 0}
    for row in rows:
        events = H.parse_note(row["history_raw"])
        if not events:
            continue
        counts["notes"] += 1
        for e in events:
            conn.execute(
                "INSERT INTO history_events (section_node_id, seq, action, instrument_type, "
                "instrument_ref, date_raw, date_iso, parse_status, raw_fragment) "
                "VALUES (?,?,?,?,?,?,?,?,?)",
                (
                    row["node_id"],
                    e.seq,
                    e.action,
                    e.instrument_type,
                    e.instrument_ref,
                    e.date_raw,
                    e.date_iso,
                    e.parse_status,
                    e.raw_fragment,
                ),
            )
            counts["fragments"] += 1
            counts[e.parse_status] += 1
    conn.commit()
    return counts
