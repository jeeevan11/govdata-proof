"""Tests for the crawler: frontier persistence, resumability, halt policy.

The crawler is exercised in offline mode against the response cache, so the whole
control path is verified without a single request to the publisher.
"""
from __future__ import annotations

import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from src import config, crawl, db, pipeline  # noqa: E402
from src.fetcher import CrawlHalted  # noqa: E402

SLUG = "mingojunction"


@pytest.fixture
def fresh():
    """A rebuilt database with an empty frontier."""
    cfg = config.load()
    pipeline.rebuild(verbose=False)
    conn = db.connect(cfg.db_path)
    conn.execute("DELETE FROM crawl_frontier")
    conn.execute("DELETE FROM sections")
    conn.execute("DELETE FROM history_events")
    conn.commit()
    yield cfg, conn
    conn.close()
    pipeline.rebuild(verbose=False)  # leave the deliverable database intact


# --- end to end from cache ---------------------------------------------------


def test_crawler_reproduces_every_cached_section(fresh):
    cfg, conn = fresh
    c = crawl.Crawler(cfg, conn, offline=True)
    result = c.crawl_town(SLUG)
    c.close()
    assert result["status"] == "ok"
    assert result["requests"] == 0, "offline mode must issue no requests"
    assert result["sections"] == 9
    assert result["halted_urls"] == []
    rows = conn.execute("SELECT COUNT(*) FROM sections").fetchone()[0]
    assert rows == 9


def test_crawler_builds_the_full_depth_of_the_tree(fresh):
    cfg, conn = fresh
    c = crawl.Crawler(cfg, conn, offline=True)
    c.crawl_town(SLUG)
    c.close()
    depth = conn.execute(
        "SELECT MAX(n.depth) FROM nodes n JOIN codes co ON co.id = n.code_id "
        "JOIN jurisdictions j ON j.id = co.jurisdiction_id WHERE j.slug = ?", (SLUG,)
    ).fetchone()[0]
    assert depth == 3, "PART > TITLE > CHAPTER > SECTION"
    # And the leaves really are the sections of chapter 101.
    numbers = [
        r[0]
        for r in conn.execute(
            "SELECT n.number FROM nodes n WHERE n.depth = 3 AND n.level_label = 'SECTION' "
            "ORDER BY n.ordinal"
        )
    ]
    assert numbers[:3] == ["101.01", "101.02", "101.03"]
    assert "101.99" in numbers


# --- the frontier ------------------------------------------------------------


def test_frontier_is_persisted_and_records_what_remains(fresh):
    cfg, conn = fresh
    c = crawl.Crawler(cfg, conn, offline=True)
    c.crawl_town(SLUG)
    c.close()
    stats = crawl.frontier_stats(conn, SLUG)
    assert stats["front"]["done"] == 1
    assert stats["content"]["done"] == 9
    # Whatever the cache could not satisfy stays pending -- that is the work a
    # licensed crawl would pick up, and it must be enumerable.
    assert stats["content"].get("pending", 0) > 0
    assert stats["toc"].get("pending", 0) > 0


def test_frontier_urls_are_unique(fresh):
    cfg, conn = fresh
    c = crawl.Crawler(cfg, conn, offline=True)
    c.crawl_town(SLUG)
    c.close()
    dupes = conn.execute(
        "SELECT url, COUNT(*) k FROM crawl_frontier GROUP BY url HAVING k > 1"
    ).fetchall()
    assert dupes == []


def test_crawl_is_resumable_and_restart_loses_nothing(fresh):
    """Kill the crawler and start again: same result, no duplicated work."""
    cfg, conn = fresh
    first = crawl.Crawler(cfg, conn, offline=True)
    first.crawl_town(SLUG)
    first.close()
    done_after_first = conn.execute(
        "SELECT COUNT(*) FROM crawl_frontier WHERE state = 'done'"
    ).fetchone()[0]
    sections_first = conn.execute("SELECT COUNT(*) FROM sections").fetchone()[0]

    # Simulate a restart: brand new Crawler over the same persisted frontier.
    second = crawl.Crawler(cfg, conn, offline=True)
    second.crawl_town(SLUG)
    second.close()

    assert conn.execute("SELECT COUNT(*) FROM sections").fetchone()[0] == sections_first
    assert (
        conn.execute("SELECT COUNT(*) FROM crawl_frontier WHERE state = 'done'").fetchone()[0]
        >= done_after_first
    )
    assert conn.execute(
        "SELECT COUNT(*) FROM (SELECT node_uid FROM nodes GROUP BY code_id, node_uid "
        "HAVING COUNT(*) > 1)"
    ).fetchone()[0] == 0


def test_second_run_issues_no_requests(fresh):
    cfg, conn = fresh
    c1 = crawl.Crawler(cfg, conn, offline=True)
    c1.crawl_town(SLUG)
    c1.close()
    c2 = crawl.Crawler(cfg, conn, offline=True)
    result = c2.crawl_town(SLUG)
    c2.close()
    assert result["requests"] == 0


# --- the halt policy ---------------------------------------------------------


def test_crawl_aborts_after_consecutive_halts(fresh, monkeypatch):
    """A publisher that keeps refusing must stop the crawl, not be hammered.

    A town whose front page is challenged is abandoned immediately and the run
    moves on, so the counter accumulates across towns. Three towns refused in a
    row means we are being refused, not unlucky, and the whole run stops.
    """
    cfg, conn = fresh

    def always_halt(self, url, slug="_misc", *, force=False):
        raise CrawlHalted(f"HTTP 403 on {url}")

    monkeypatch.setattr("src.fetcher.PoliteFetcher.get", always_halt)
    c = crawl.Crawler(cfg, conn, offline=True)

    # First two towns are abandoned without aborting the run.
    assert c.crawl_town(SLUG)["status"] == "front page unavailable"
    assert c.consecutive_halts == 1
    assert c.crawl_town("toledo")["status"] == "front page unavailable"
    assert c.consecutive_halts == 2

    with pytest.raises(crawl.CrawlAborted) as exc:
        c.crawl_town("canton")
    c.close()
    assert "refusing" in str(exc.value)
    assert len(c.stats["halted_urls"]) == crawl.MAX_CONSECUTIVE_HALTS


def test_crawl_runner_records_the_abort_rather_than_crashing(monkeypatch):
    """`crawl()` over many towns must surface the abort as a result, not a traceback."""

    def always_halt(self, url, slug="_misc", *, force=False):
        raise CrawlHalted(f"HTTP 403 on {url}")

    monkeypatch.setattr("src.fetcher.PoliteFetcher.get", always_halt)
    out = crawl.crawl(["a-town", "b-town", "c-town", "d-town"], offline=True)
    assert any("aborted" in r for r in out["results"])
    # Two towns abandoned, the third raises, and the fourth is never attempted:
    # 2 town results + 1 abort record. The point is that `d-town` is not touched.
    assert len(out["results"]) == 3
    assert [r.get("slug") for r in out["results"][:2]] == ["a-town", "b-town"]
    assert "d-town" not in str(out["results"])


def test_a_success_resets_the_halt_counter(fresh):
    cfg, conn = fresh
    c = crawl.Crawler(cfg, conn, offline=True)
    c.consecutive_halts = 2
    c.crawl_town(SLUG)  # the front page is cached, so this succeeds
    c.close()
    assert c.consecutive_halts == 0


def test_halted_urls_are_marked_error_not_done(fresh, monkeypatch):
    cfg, conn = fresh
    calls = {"n": 0}
    real = crawl.PoliteFetcher.get

    def halt_on_toc(self, url, slug="_misc", *, force=False):
        if "/section-toc/" in url:
            calls["n"] += 1
            raise CrawlHalted(f"HTTP 403 on {url}")
        return real(self, url, slug, force=force)

    monkeypatch.setattr("src.fetcher.PoliteFetcher.get", halt_on_toc)
    c = crawl.Crawler(cfg, conn, offline=True)
    try:
        c.crawl_town(SLUG)
    except crawl.CrawlAborted:
        pass
    c.close()
    assert calls["n"] > 0
    bad = conn.execute(
        "SELECT COUNT(*) FROM crawl_frontier WHERE kind = 'toc' AND state = 'error'"
    ).fetchone()[0]
    assert bad > 0
    assert conn.execute(
        "SELECT COUNT(*) FROM crawl_frontier WHERE kind = 'toc' AND state = 'done'"
    ).fetchone()[0] == 0


# --- URL construction --------------------------------------------------------


def test_render_doc_url_shape():
    assert crawl.render_doc_url("mingojunction", "latest", "mingojunction_oh", "0-0-0-578") == (
        "https://codelibrary.amlegal.com/api/render-doc/"
        "mingojunction/latest/mingojunction_oh/0-0-0-578/"
    )


# --- loading a code twice must not duplicate it ------------------------------


def test_pipeline_then_crawl_does_not_duplicate_codes():
    """REGRESSION: the documented run order created a second code per town.

    README tells the reader to run `src.pipeline` and then `src.crawl --offline`.
    Both legitimately load a town's code, and `load_code` used a plain INSERT, so
    the second call created a duplicate `codes` row and silently re-inserted the
    whole top-level tree under it (3 codes -> 4, 66 nodes -> 79).
    """
    cfg = config.load()
    pipeline.rebuild(verbose=False)
    conn = db.connect(cfg.db_path)
    codes_before = conn.execute("SELECT COUNT(*) FROM codes").fetchone()[0]
    nodes_before = conn.execute("SELECT COUNT(*) FROM nodes").fetchone()[0]

    c = crawl.Crawler(cfg, conn, offline=True)
    c.crawl_town(SLUG)
    c.close()

    assert conn.execute("SELECT COUNT(*) FROM codes").fetchone()[0] == codes_before
    assert conn.execute("SELECT COUNT(*) FROM nodes").fetchone()[0] == nodes_before
    dupes = conn.execute(
        "SELECT jurisdiction_id, IFNULL(title,''), doc_type, COUNT(*) k FROM codes "
        "GROUP BY jurisdiction_id, IFNULL(title,''), doc_type HAVING k > 1"
    ).fetchall()
    assert dupes == []
    conn.close()
    pipeline.rebuild(verbose=False)


def test_load_code_twice_is_idempotent():
    from src import loader
    from src.fetcher import PoliteFetcher

    cfg = config.load()
    pipeline.rebuild(verbose=False)
    conn = db.connect(cfg.db_path)
    f = PoliteFetcher(cfg, conn, offline=True)
    first = loader.load_code(f, conn, cfg["publisher_root"], SLUG)
    second = loader.load_code(f, conn, cfg["publisher_root"], SLUG)
    f.close()
    assert first == second, "the same code rows must be reused, not recreated"
    conn.close()
    pipeline.rebuild(verbose=False)
