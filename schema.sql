-- GovData proof-of-work: American Legal Publishing extraction.
-- Read this file first; it is the deliverable the rest of the repo exists to fill.
--
-- Design notes for the reader:
--   * `nodes` is a self-referencing adjacency list. Document order within a parent
--     is carried by `ordinal` (order is legally meaningful), depth is denormalized
--     for cheap subtree queries. `level_label` records what the code itself calls
--     the level rather than forcing every publisher into TITLE/CHAPTER/SECTION.
--   * `sections` is a 1:1 extension of `nodes` for leaves that carry body text,
--     keyed by node_id. Not every node is a section; not every section is a leaf.
--   * `history_events` is the crown jewel: one row per citation fragment beneath a
--     section, preserving order (`seq`) and always preserving the exact source text
--     (`raw_fragment`) next to the parsed interpretation. Nothing is ever guessed:
--     unparsed fields are NULL and `parse_status` says so.
--   * Every extracted row is traceable to a fetched page: source_url + fetched_at
--     on the row, content_hash into the on-disk cache, and `fetch_log` as the
--     append-only record of every HTTP request this project ever made.

PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS jurisdictions (
  id            INTEGER PRIMARY KEY,
  publisher     TEXT NOT NULL DEFAULT 'american_legal',
  name          TEXT NOT NULL,                    -- "Mingo Junction"
  state         TEXT NOT NULL,                    -- "OH"
  slug          TEXT NOT NULL,                    -- "mingojunction"
  library_url   TEXT NOT NULL,
  in_scope      INTEGER NOT NULL DEFAULT 0,       -- 1 = among the 25
  discovered_at TEXT NOT NULL,
  UNIQUE (publisher, slug)
);

CREATE TABLE IF NOT EXISTS codes (
  id                     INTEGER PRIMARY KEY,
  jurisdiction_id        INTEGER NOT NULL REFERENCES jurisdictions(id),
  title                  TEXT,                    -- "Codified Ordinances of ..."
  doc_type               TEXT NOT NULL DEFAULT 'code_of_ordinances',
                                                  -- code_of_ordinances | charter | other
  codified_through_raw   TEXT,                    -- verbatim currency line
  codified_through_ref   TEXT,                    -- parsed instrument, e.g. "2024-17"
  codified_through_date  TEXT,                    -- ISO 8601, nullable
  source_url             TEXT NOT NULL,
  fetched_at             TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS nodes (
  id          INTEGER PRIMARY KEY,
  code_id     INTEGER NOT NULL REFERENCES codes(id),
  parent_id   INTEGER REFERENCES nodes(id),       -- NULL = root
  depth       INTEGER NOT NULL,
  ordinal     INTEGER NOT NULL,                   -- position among siblings, from TOC order
  level_label TEXT NOT NULL,                      -- TITLE|CHAPTER|ARTICLE|DIVISION|SECTION|
                                                  -- APPENDIX|EDITORS_NOTE|OTHER
  number      TEXT,                               -- "5", "92", "92.15" -- verbatim
  heading     TEXT,
  node_uid    TEXT,                               -- publisher's node id, e.g. "0-0-0-549"
  source_url  TEXT NOT NULL,
  UNIQUE (code_id, node_uid)
);

CREATE TABLE IF NOT EXISTS sections (
  node_id      INTEGER PRIMARY KEY REFERENCES nodes(id),
  body_text    TEXT,        -- exact text, whitespace-normalized only
  history_raw  TEXT,        -- verbatim history parenthetical(s); NULL if none
  content_hash TEXT NOT NULL,
  fetched_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS history_events (
  id               INTEGER PRIMARY KEY,
  section_node_id  INTEGER NOT NULL REFERENCES nodes(id),
  seq              INTEGER NOT NULL,     -- order within the note, 1-based
  action           TEXT NOT NULL,        -- enacted|amended|repealed|renumbered|prior_code|unknown
  instrument_type  TEXT NOT NULL,        -- ordinance|resolution|prior_code|charter|
                                         -- council_journal|unknown
  instrument_ref   TEXT,                 -- "3102", "84-12", "'74 Code" -- verbatim token
  date_raw         TEXT,
  date_iso         TEXT,                 -- nullable; two-digit-year pivot documented in README
  parse_status     TEXT NOT NULL,        -- full|partial|raw_only
  raw_fragment     TEXT NOT NULL         -- the exact fragment this row came from
);

CREATE TABLE IF NOT EXISTS fetch_log (
  id           INTEGER PRIMARY KEY,
  url          TEXT NOT NULL,
  http_status  INTEGER,
  content_hash TEXT,
  cache_path   TEXT,
  fetched_at   TEXT NOT NULL
);

-- Resumability: the crawl frontier lives in the database, not in process memory,
-- so killing the crawler mid-run loses nothing. Not part of the delivered data
-- model; it is crawl bookkeeping. Documented as an addition in README.
CREATE TABLE IF NOT EXISTS crawl_frontier (
  url          TEXT PRIMARY KEY,
  slug         TEXT NOT NULL,           -- jurisdiction slug, for cache foldering
  kind         TEXT NOT NULL,           -- toc | content | front | index
  state        TEXT NOT NULL,           -- pending | done | error
  note         TEXT,
  enqueued_at  TEXT NOT NULL,
  updated_at   TEXT
);

CREATE INDEX IF NOT EXISTS idx_codes_jurisdiction   ON codes(jurisdiction_id);
CREATE INDEX IF NOT EXISTS idx_nodes_code           ON nodes(code_id);
CREATE INDEX IF NOT EXISTS idx_nodes_parent         ON nodes(parent_id);
CREATE INDEX IF NOT EXISTS idx_nodes_code_parent    ON nodes(code_id, parent_id, ordinal);
CREATE INDEX IF NOT EXISTS idx_hist_section         ON history_events(section_node_id);
CREATE INDEX IF NOT EXISTS idx_hist_instrument_ref  ON history_events(instrument_ref);
CREATE INDEX IF NOT EXISTS idx_hist_date            ON history_events(date_iso);
CREATE INDEX IF NOT EXISTS idx_fetchlog_url         ON fetch_log(url);
CREATE INDEX IF NOT EXISTS idx_jur_state            ON jurisdictions(state);
CREATE INDEX IF NOT EXISTS idx_jur_inscope          ON jurisdictions(in_scope);
CREATE INDEX IF NOT EXISTS idx_frontier_state       ON crawl_frontier(state, slug);
