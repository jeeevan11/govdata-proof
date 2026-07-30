"""Integrity tests over the built database (brief section 9).

These run against the real `data/ordinances.db`, because that file is the
deliverable and these are the properties it must have. `rebuild()` is
deterministic and reads only the cache, so running the suite cannot corrupt it
and cannot issue a network request.
"""
from __future__ import annotations

import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from src import config, db, pipeline, qa  # noqa: E402
from src.fetcher import NotCached, PoliteFetcher  # noqa: E402


@pytest.fixture(scope="module")
def conn():
    cfg = config.load()
    c = db.connect(cfg.db_path)
    yield c
    c.close()


# --- the crawl really is stopped ---------------------------------------------


def test_offline_fetcher_refuses_uncached_urls():
    """The guarantee that the pipeline cannot reach the publisher, enforced in code."""
    cfg = config.load()
    c = db.connect(cfg.db_path)
    f = PoliteFetcher(cfg, c, offline=True)
    # A URL never requested in this project. (Not a region page: several of those
    # now have cached 403 challenge bodies, which offline mode legitimately
    # returns as evidence.)
    never_fetched = "https://codelibrary.amlegal.com/codes/nosuchtown-xyz"
    assert c.execute(
        "SELECT COUNT(*) FROM fetch_log WHERE url = ?", (never_fetched,)
    ).fetchone()[0] == 0
    with pytest.raises(NotCached):
        f.get(never_fetched)
    f.close()
    c.close()


def test_rebuild_makes_no_requests():
    cfg = config.load()
    c = db.connect(cfg.db_path)
    before = c.execute("SELECT COUNT(*) FROM fetch_log").fetchone()[0]
    c.close()
    pipeline.rebuild(verbose=False)
    c = db.connect(cfg.db_path)
    after = c.execute("SELECT COUNT(*) FROM fetch_log").fetchone()[0]
    c.close()
    assert after == before, "rebuild must not add fetch_log rows"


# --- determinism (section 9) -------------------------------------------------


def test_rebuild_is_deterministic():
    """Re-parsing from cache must reproduce an identical database."""
    cfg = config.load()
    pipeline.rebuild(verbose=False)
    c = db.connect(cfg.db_path)
    first = qa.derived_fingerprint(c)
    c.close()

    pipeline.rebuild(verbose=False)
    c = db.connect(cfg.db_path)
    second = qa.derived_fingerprint(c)
    c.close()

    assert first["combined_sha256"] == second["combined_sha256"]
    assert first["tables"] == second["tables"]


# --- structural invariants ---------------------------------------------------


def test_no_duplicate_node_uid(conn):
    dupes = conn.execute(
        "SELECT code_id, node_uid, COUNT(*) k FROM nodes "
        "GROUP BY code_id, node_uid HAVING k > 1"
    ).fetchall()
    assert dupes == []


def test_no_orphan_nodes(conn):
    orphans = conn.execute(
        "SELECT n.id FROM nodes n WHERE n.parent_id IS NOT NULL "
        "AND NOT EXISTS (SELECT 1 FROM nodes p WHERE p.id = n.parent_id)"
    ).fetchall()
    assert orphans == []


def test_parent_and_child_share_a_code(conn):
    bad = conn.execute(
        "SELECT n.id FROM nodes n JOIN nodes p ON p.id = n.parent_id "
        "WHERE p.code_id <> n.code_id"
    ).fetchall()
    assert bad == []


def test_depth_is_consistent_with_parentage(conn):
    bad = conn.execute(
        "SELECT n.id FROM nodes n JOIN nodes p ON p.id = n.parent_id WHERE n.depth <> p.depth + 1"
    ).fetchall()
    assert bad == []


def test_root_nodes_have_depth_zero(conn):
    bad = conn.execute("SELECT id FROM nodes WHERE parent_id IS NULL AND depth <> 0").fetchall()
    assert bad == []


def test_sibling_ordinals_are_unique_within_a_parent(conn):
    bad = conn.execute(
        "SELECT code_id, IFNULL(parent_id, -1) p, ordinal, COUNT(*) k FROM nodes "
        "GROUP BY code_id, p, ordinal HAVING k > 1"
    ).fetchall()
    assert bad == []


def test_every_section_points_at_a_node(conn):
    bad = conn.execute(
        "SELECT s.node_id FROM sections s WHERE NOT EXISTS "
        "(SELECT 1 FROM nodes n WHERE n.id = s.node_id)"
    ).fetchall()
    assert bad == []


def test_every_history_event_points_at_a_node(conn):
    bad = conn.execute(
        "SELECT h.id FROM history_events h WHERE NOT EXISTS "
        "(SELECT 1 FROM nodes n WHERE n.id = h.section_node_id)"
    ).fetchall()
    assert bad == []


# --- provenance is complete --------------------------------------------------


def test_every_node_has_a_source_url(conn):
    assert conn.execute("SELECT COUNT(*) FROM nodes WHERE source_url IS NULL").fetchone()[0] == 0


def test_every_section_has_hash_and_timestamp(conn):
    bad = conn.execute(
        "SELECT COUNT(*) FROM sections WHERE content_hash IS NULL OR fetched_at IS NULL"
    ).fetchone()[0]
    assert bad == 0


def test_section_content_hashes_resolve_to_cached_files(conn):
    """Every section must be traceable to a file that is actually on disk."""
    cfg = config.load()
    rows = conn.execute("SELECT DISTINCT content_hash FROM sections").fetchall()
    assert rows, "no sections to check"
    for (digest,) in rows:
        hit = conn.execute(
            "SELECT cache_path FROM fetch_log WHERE content_hash = ? LIMIT 1", (digest,)
        ).fetchone()
        assert hit is not None, digest
        assert (config.REPO_ROOT / hit[0]).exists(), hit[0]


def test_every_code_has_a_source_url(conn):
    assert conn.execute("SELECT COUNT(*) FROM codes WHERE source_url IS NULL").fetchone()[0] == 0


# --- never fabricate, at the database level ---------------------------------


def test_no_history_event_has_an_empty_raw_fragment(conn):
    bad = conn.execute(
        "SELECT COUNT(*) FROM history_events WHERE raw_fragment IS NULL OR TRIM(raw_fragment) = ''"
    ).fetchone()[0]
    assert bad == 0


def test_parsed_dates_are_iso_and_never_invented(conn):
    """A date_iso may exist only where a date_raw exists, and must re-derive from it."""
    from src import history as H

    rows = conn.execute(
        "SELECT date_raw, date_iso FROM history_events WHERE date_iso IS NOT NULL"
    ).fetchall()
    for raw, iso in rows:
        assert raw is not None
        assert H.parse_date(raw)[1] == iso


def test_parse_status_values_are_in_the_enum(conn):
    bad = conn.execute(
        "SELECT DISTINCT parse_status FROM history_events "
        "WHERE parse_status NOT IN ('full','partial','raw_only')"
    ).fetchall()
    assert bad == []


def test_level_labels_are_in_the_documented_enum(conn):
    allowed = {
        "PART", "TITLE", "CHAPTER", "ARTICLE", "DIVISION", "SECTION",
        "APPENDIX", "EDITORS_NOTE", "CHARTER", "OTHER",
    }
    found = {r[0] for r in conn.execute("SELECT DISTINCT level_label FROM nodes")}
    assert found <= allowed, found - allowed


def test_currency_date_is_iso_where_present(conn):
    import datetime as dt

    for (iso,) in conn.execute(
        "SELECT codified_through_date FROM codes WHERE codified_through_date IS NOT NULL"
    ):
        dt.date.fromisoformat(iso)


def test_jurisdiction_slugs_are_unique_per_publisher(conn):
    bad = conn.execute(
        "SELECT publisher, slug, COUNT(*) k FROM jurisdictions "
        "GROUP BY publisher, slug HAVING k > 1"
    ).fetchall()
    assert bad == []


def test_in_scope_towns_all_have_a_code(conn):
    bad = conn.execute(
        "SELECT j.slug FROM jurisdictions j WHERE j.in_scope = 1 "
        "AND NOT EXISTS (SELECT 1 FROM codes c WHERE c.jurisdiction_id = j.id)"
    ).fetchall()
    assert bad == []


# --- links must resolve, never be synthesised --------------------------------


def test_live_url_derived_from_content_page():
    from src.qa import _live_url

    src = "https://codelibrary.amlegal.com/codes/mingojunction/latest/mingojunction_oh/0-0-0-549"
    assert _live_url(src, "0-0-0-578") == (
        "https://codelibrary.amlegal.com/codes/mingojunction/latest/mingojunction_oh/0-0-0-578"
    )


def test_live_url_derived_from_render_api():
    from src.qa import _live_url

    src = (
        "https://codelibrary.amlegal.com/api/render-section/"
        "mingojunction/latest/mingojunction_oh/0-0-0-549/2/"
    )
    assert _live_url(src, "0-0-0-584") == (
        "https://codelibrary.amlegal.com/codes/mingojunction/latest/mingojunction_oh/0-0-0-584"
    )


def test_live_url_returns_none_rather_than_guessing():
    """REGRESSION: an earlier version synthesised '{slug}_x' and produced dead links."""
    from src.qa import _live_url

    assert _live_url("https://codelibrary.amlegal.com/api/section-toc/67975347/", "0-0-0-549") is None
    assert _live_url("https://codelibrary.amlegal.com/codes/mingojunction", "0-0-0-549") is None
    assert _live_url(None, "0-0-0-1") is None


def test_spot_check_live_urls_are_never_fabricated(conn):
    from src import qa

    for row in qa.spot_check(conn, 20):
        url = row["live_url"]
        if url is not None:
            assert "_x/" not in url
            assert url.startswith("https://codelibrary.amlegal.com/codes/")


def test_cross_check_titles_all_agree(conn):
    from src import qa

    result = qa.cross_check_titles(conn)
    assert result["checked"] > 0
    assert result["mismatches"] == []
    assert result["agree"] == result["checked"]


# --- the cache must never serve a challenge page as content ------------------


def test_cache_prefers_successful_response_over_newer_block():
    """REGRESSION: a later 403 must not shadow content already retrieved.

    Block bodies are cached as evidence. When a URL was fetched successfully in
    one session and challenged in a later one, `cached()` used to return the
    newer row -- handing a Cloudflare challenge page to the parser as if it were
    content. It silently emptied the jurisdiction index.
    """
    cfg = config.load()
    c = db.connect(cfg.db_path)
    f = PoliteFetcher(cfg, c, offline=True)
    url = "https://codelibrary.amlegal.com/regions/oh"
    hit = f.cached(url)
    assert hit is not None and hit.status == 200
    # Simulate a later challenge on the same URL.
    c.execute(
        "INSERT INTO fetch_log (url, http_status, content_hash, cache_path, fetched_at) "
        "VALUES (?, 403, 'deadbeef', 'data/raw/_blocked/nope.html', '2026-07-30T00:00:00+00:00')",
        (url,),
    )
    c.commit()
    try:
        again = f.cached(url)
        assert again is not None, "a 200 body exists and must still be served"
        assert again.status == 200, "must not serve the newer 403"
        assert again.content_hash == hit.content_hash
    finally:
        c.execute("DELETE FROM fetch_log WHERE url = ? AND http_status = 403", (url,))
        c.commit()
        f.close()
        c.close()


def test_blocked_regions_are_reported_separately_from_untried(conn):
    """Coverage gaps must distinguish 'challenged' from 'never attempted'."""
    from src import loader

    cfg = config.load()
    f = PoliteFetcher(cfg, conn, offline=True)
    stats = loader.load_jurisdictions(f, conn, cfg["publisher_root"])
    f.close()
    assert stats["jurisdictions"] > 0, "the index must not silently come back empty"
    assert stats["regions_loaded"], "at least one region must load"
    # Every region is accounted for in exactly one bucket.
    total = (
        len(stats["regions_loaded"]) + len(stats["regions_missing"]) + len(stats["regions_blocked"])
    )
    assert total == stats["regions_available"]


# --- request accounting must not dilute the publisher's block rate -----------


def test_block_rate_is_reported_per_host(conn):
    """REGRESSION: a pooled block rate hid the publisher's real refusal rate.

    Only codelibrary.amlegal.com ever challenged us. Averaging it with Legistar's
    zero reported 29.7% where the publisher's own figure is 45.8%.
    """
    from src import qa

    posture = qa.request_posture(conn)
    hosts = posture["by_host"]
    assert "codelibrary.amlegal.com" in hosts
    alp = hosts["codelibrary.amlegal.com"]
    # Recompute independently from fetch_log.
    blocked = conn.execute(
        "SELECT COUNT(*) FROM fetch_log WHERE url LIKE '%codelibrary%' "
        "AND http_status IN (403, 429)"
    ).fetchone()[0]
    non_robots = conn.execute(
        "SELECT COUNT(*) FROM fetch_log WHERE url LIKE '%codelibrary%' "
        "AND url NOT LIKE '%robots.txt'"
    ).fetchone()[0]
    assert alp["blocked"] == blocked
    assert alp["non_robots"] == non_robots
    assert alp["block_rate_non_robots"] == round(blocked / non_robots, 3)
    # Legistar must be reported separately and must show no blocks.
    if "webapi.legistar.com" in hosts:
        assert hosts["webapi.legistar.com"]["blocked"] == 0


def test_total_requests_equals_sum_of_hosts(conn):
    from src import qa

    posture = qa.request_posture(conn)
    assert sum(h["total"] for h in posture["by_host"].values()) == posture["total_requests"]
