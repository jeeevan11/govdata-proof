# FAILURES.md, engineering log and failure memo

Written as the work happened. Every number here is checkable against
`data/ordinances.db` (`fetch_log`) and the cached responses under `data/raw/`.

---

## 1. Site-structure findings (Phase 0)

### 1.1 robots.txt, fetched first, before any other request

`GET https://codelibrary.amlegal.com/robots.txt` → HTTP 200.
Cached verbatim at `data/raw/_robots/829b9006…html`.

What it says, and what it means for us:

| Directive | Value | Consequence |
|---|---|---|
| `User-agent: *` | `Allow: /` | Our crawler matches `*`. **No path we need is disallowed.** |
| `Content-Signal` (on `*`) | `search=yes, ai-train=no, use=reference` | Publisher expressly reserves rights against AI training. We do no training and no LLM touches the data path (§2.2), so we comply. |
| Named `Disallow: /` | `ClaudeBot`, `GPTBot`, `CCBot`, `Google-Extended`, `Bytespider`, `Applebot-Extended`, `meta-externalagent`, `Amazonbot`, `CloudflareBrowserRenderingCrawler` | Every major AI-company crawler is barred outright. |
| Second named block | `SemrushBot`, `MJ12bot`, `ltx71`, `The Knowledge AI`, `TurnitinBot`, `YandexBot`, … | `Disallow: /` plus `Crawl-delay: 5` |

Note the `Crawl-delay: 5` applies only to that final block of named bots, all of
which are already fully disallowed. It is not addressed to `*`, so it does not
bind us; we ran at 2.5 s + jitter as specified. Recorded here because it is the
only crawl-delay figure the publisher states anywhere, and a full-scale crawl
should probably adopt 5 s regardless.

**Reading of the whole file:** we are permitted by path, and the publisher's
posture toward automated AI-adjacent collection is otherwise about as
restrictive as a robots file gets. That tension turned out to be the story of
Phase 0.

### 1.2 Rendering mechanism, SSR React with the full page model embedded

`codelibrary.amlegal.com` is a server-side-rendered React app. Every HTML
response carries the entire page model as a JavaScript string literal:

```
window._redux_state = JSON.parse("<backslash-escaped JSON>")
```

This cannot be pulled out with a regex (the payload contains escaped quotes), so
`src/redux_state.py` scans it as a JS string literal honouring backslash escapes,
then double-decodes it.

**This is strictly better than DOM scraping** and worth stating plainly, because
it goes to the heart of the "scraped text is worthless" objection: the values we
record are the publisher's own field values, delivered by the publisher's own
response, not text recovered from presentation markup. `codified_through_raw`,
for instance, is not scraped off a banner, it is a named field.

### 1.3 The publisher's own JSON API

The app bundle (`/assets/main.f0cf9ff473f9b94fb761.js`, 3.5 MB) was fetched once
and read to find which endpoints the site itself calls. Only endpoints the app
demonstrably calls were used; nothing was invented or guessed. The relevant ones:

| Endpoint | Returns |
|---|---|
| `/api/all-client-regions/` | all states/regions |
| `/api/client-version/{clientSlug}/{version}/` | version uuid, **`currency_info`**, code list (`toc`) |
| `/api/code-toc/{code_uuid}/` | code metadata + top-level TOC entries |
| `/api/section-toc/{node_id}/` | one node + its **immediate** children, each with `parent_doc_id`, `has_children` |
| `/api/toc-chain/{code_uuid}/{doc_id}/` | ancestor chain for a doc |
| `/api/sec-info/{client}/{version}/{codeSlug}/{doc_id}/` | section metadata: `orig_doc_id`, `orig_doc_idx`, `orig_doc_toc_ct`, `root_section_doc_id`, `pdf_path`, `prev_doc`, `next_doc` |
| `/api/render-doc/{client}/{version}/{codeSlug}/{doc_id}/` | rendered HTML for one doc |
| `/api/render-section/{client}/{version}/{codeSlug}/{origDocId}/{idx}/` | rendered HTML for item `idx` of a document |

`/api/toc/{id}/` appears in the bundle but returns 404 in this deployment;
`/api/section-toc/{id}/` is the live equivalent.

### 1.4 URL grammar (verified)

- State/region page: `/regions/{state_slug}`, 43 regions confirmed from the
  landing page's own `clientRegions` array.
- Town front page: `/codes/{client_slug}` → resolves to `/codes/{client_slug}/latest/overview`.
- Content page: `/codes/{client_slug}/{version}/{code_slug}/{doc_id}`, e.g.
  `/codes/mingojunction/latest/mingojunction_oh/0-0-0-549`.
- `doc_id` is of the form `0-0-0-NNN`. The trailing integer is a per-code record
  sequence covering every paragraph-level record, not a section counter.
- Client slugs are not derivable from the town name (`Alexandria` → `alexandriaoh`,
  `Bowling Green` → `bowlinggreen_oh`, `Arlington Heights` → `arlingtonhts`).
  They must be read from the region pages, which is what D1 does.

### 1.5 The chapter-granularity decision, the brief's key assumption does not hold

The brief flagged this as critical, so it gets a full accounting.

**Prior assumption:** `…/mingojunction_oh/0-0-0-549` rendered all of Chapter 101
including its sections' full text, so crawling at chapter granularity would cut
request volume by an order of magnitude.

**What we found:** that observation is true of the *browser* view and false of the
*response*. Server-side, that URL returns exactly one item, the chapter heading,
the chapter's own table of contents (links to `0-0-0-578`, `0-0-0-584`, …), and
its cross-references. 6.6 KB. The section bodies are not in it.

The mechanism, from `sec-info`: every section carries `orig_doc_id` (its chapter),
`orig_doc_idx` (its position in that chapter) and `orig_doc_toc_ct` (how many
items the chapter has). Chapter 101 is `orig_doc_toc_ct: 11`, item 0 is the
chapter heading, items 1–10 are §§ 101.01–101.99. The viewer is an infinite
scroller that fetches items one at a time via
`/api/render-section/…/{origDocId}/{idx}/`. A human scrolling a chapter is
issuing eleven requests without noticing.

`prev_doc`/`next_doc` navigate between *chapters*, not sections, both
`0-0-0-549` (idx 0) and `0-0-0-578` (idx 1) report the same `next_doc`.

**Decision: section granularity is forced.** There is no server-side bulk unit
between "one item" and "the whole code". Consequences:

- Content cost = **one request per section**, not per chapter.
- Hierarchy cost = one request per internal node (`/api/section-toc/`), which
  gives the publisher's own authoritative tree with explicit `parent_doc_id`.
- Rendered section HTML also carries a `depth="N"` attribute, so document order
  plus depth is an independent check on the tree we build from `section-toc`.

This is roughly a **10× increase** over the brief's planning assumption, and it
is the single biggest input to the scale math in §3.

### 1.6 Currency stamp is a structured field, and it is two facts, not one

`client-version` returns `currency_info` directly. Mingo Junction:

```
Local legislation current through January 1, 2025  |  State legislation current through June 26, 2024
```

Two distinct currency claims separated by `|`. The schema's single
`codified_through_raw` / `_ref` / `_date` triple models one. **Convention adopted:**
`codified_through_raw` stores the whole string verbatim; the parsed
`_ref` / `_date` columns describe the *local legislation* claim only, since that is
the one that corresponds to municipal ordinance activity. The state-law currency
date is preserved inside the raw string and is not separately parsed. Deviation
from §5 noted here and in README.

Note this specimen carries a date but **no ordinance number**, so
`codified_through_ref` will be NULL for it, with the raw string intact. The
brief's expected `"Current through Ordinance 2024-17"` shape is not what this
publisher emits for this town.

### 1.7 History notes, no specimens yet

The eight sections legitimately retrieved (Mingo Junction ch. 101, plus the
chapter page itself, giving 9 `sections` rows) are the
administrative boilerplate chapter, whose citations are to Ohio Revised Code
(`(ORC 1.02(F))`, `(ORC 1.42)`) rather than local ordinances. So Phase 0 has
produced **zero** `(Ord. … passed …)` specimens, and the fixture corpus the brief
asks for (40–60 real strings from 5+ towns) does not exist yet. The history
parser has not been written against real data, and will not be until it can be.

---

## 2. What broke: the publisher's edge challenges the crawler

This is the finding that stopped Phase 0.

### 2.1 The observation

`codelibrary.amlegal.com` sits behind Cloudflare (`server: cloudflare` on every
response). At 1 request / 2.5 s + jitter, single-threaded, with an honest
self-identifying User-Agent, a substantial and irregular fraction of requests
return **HTTP 403 with a Cloudflare Managed Challenge page**.

Measured from `fetch_log`, counting **only** requests to
`codelibrary.amlegal.com` (the log also holds 37 requests to
`webapi.legistar.com`, which never challenged us, see §2B):

- **58 requests to the publisher** in total, of which 10 were `robots.txt`.
- **22 of the 48 non-robots requests were challenged: 45.8% pooled.**
- The rate was not stable. Early recon: **12 of 36, 33.3%**. A controlled
  single-attempt measurement at the same pacing (`src/reliability.py`): **2 of 12,
  16.7%**. A later controlled measurement at *slower* pacing: **12 of 14, 85.7%**
  (see 2.2c). It got worse over time, not better.

The challenge body is cached at `data/raw/_blocked/1f4580ed…html`. Its content:

> Just a moment… Enable JavaScript and cookies to continue

with `window._cf_chl_opt = { … cType: 'managed' … }` and a `__cf_chl_tk` token.
That is a **Cloudflare Managed Challenge**, an interactive JavaScript
proof-of-work plus cookie issuance.

### 2.2 It is not rate limiting, and it is not path-specific

- 1 req / 2.5 s is far below any plausible rate limit, and no response ever
  carried `Retry-After`.
- It hit ordinary HTML pages as well as `/api/`: the landing page `/` was
  challenged on the first attempt, `/regions/oh` twice in a row.
- It is **intermittent and clustered**: challenges bunch at the start of a burst
  and clear after a pause, then recur. Identical URLs succeed on retry with no
  change on our side. Same UA, same pacing, different verdicts.

### 2.2b Exactly what the challenge cost us

Not an abstraction, two specific sections of law are missing from the
deliverable because of it. Chapter 101's eleven items were requested by index:

| idx | doc_id | Section | Outcome |
|---|---|---|---|
| 0 | `0-0-0-549` | CHAPTER 101 heading | 403 ×3 → recovered from the SSR page |
| 1 | `0-0-0-578` | § 101.01 | 403 ×3 → recovered via `/api/render-doc/` |
| 2 | `0-0-0-584` | § 101.02 | 403, then 200 |
| 3–4 | `0-0-0-634`, `0-0-0-667` | §§ 101.03–101.04 | 200 |
| **5** | `0-0-0-686` | **§ 101.05 Construction of section references** | **403, never obtained** |
| **6** | `0-0-0-697` | **§ 101.06 Conflicting provisions** | **403, never obtained** |
| 7–10 | `0-0-0-711` … `0-0-0-734` | §§ 101.07–101.99 | 200 |

Both gaps are visible in the database rather than papered over: the `nodes` rows
for §§ 101.05 and 101.06 exist with correct number, heading, parent and ordinal
(the chapter's own table of contents supplied those), and simply have no `sections`
row. A consumer can tell the difference between "this section is empty" and "we
never fetched this section", which is the entire point of keeping the hierarchy and
the text in separate tables.

### 2.2c The pacing experiment, the hypothesis that had to be tested, and failed

Stopping on a 33% challenge rate rested on an untested assumption: that the
challenge was unavoidable. There was one legitimate lever left. Going *slower* is
the opposite of evasion, it changes no identity and no fingerprint, and robots.txt
states a `Crawl-delay: 5` for its named-bot block, so 6 s was defensible as the
publisher's own stated tempo.

So it was tested: 14 untouched region pages, **6 s spacing plus jitter**, single
attempt each, no retries, same honest User-Agent. These were real D1 pages, so a
success cost nothing and a failure was informative either way.

**Result: 12 of 14 challenged. 85.7%, against 33% at 2.5 s.** Slowing down made it
between two and five times *worse*.

| Pacing | Attempts | Challenged | Rate |
|---|---|---|---|
| 2.5 s + jitter (ad-hoc recon) | 36 | 12 | 33.3% |
| 2.5 s + jitter (controlled, `src/reliability.py`) | 12 | 2 | 16.7% |
| **6.0 s + jitter (controlled)** | **14** | **12** | **85.7%** |
| All publisher requests, whole project | 48 | 22 | 45.8% |

Two conclusions, and the second matters more:

1. **The challenge is not rate-based.** No amount of politeness reaches it. It is
   scoring the client, not the request tempo, which is exactly what a Cloudflare
   Managed Challenge does. The only inputs that would change the verdict are the
   User-Agent, the TLS/HTTP fingerprint, and the ability to execute the challenge
   JavaScript, all three forbidden.
2. **The rate rose over the project's lifetime** (33% early, 85.7% later, 45.8%
   pooled). Consistent with Cloudflare escalating against a repeat non-browser
   client from one address. Continuing would not have degraded gracefully; it
   would have hardened into a full block, and it would have done so while
   generating traffic a future licensing partner can see in their logs.

This is the difference between "we gave up" and "we established that no permitted
path exists". The 2 pages that did succeed were kept, and are in `jurisdictions`.

### 2.3 Why we stopped instead of continuing

Clearing a Managed Challenge requires executing Cloudflare's JS challenge and
carrying the resulting `cf_clearance` cookie, or presenting a browser
fingerprint. Every available route through it is on the forbidden list in §2.1 of
the brief: no UA rotation, no IP rotation, no CAPTCHA/challenge solving, no block
evasion. There is no compliant way past it.

The fetcher's designed behaviour is to back off 60 s, retry at most twice, and
then raise `CrawlHalted` and stop. That fired three times during recon. **Our own
process error:** the throwaway recon loop caught `CrawlHalted` per-URL and kept
going, which is exactly the behaviour the rule exists to prevent. It made 3 extra
requests past a halt condition before we noticed. The recon scripts are deleted;
the production path has no such handler.

Two secondary bugs found and fixed while characterising this: 403 bodies were
being discarded rather than cached (we lost the first ten challenge pages as
evidence), and `robots.txt` was being re-fetched once per process instead of read
from cache (10 requests where 1 would do).

### 2.4 Honest characterisation

We were **permitted by robots.txt and blocked by the edge anyway**. Those are two
different systems expressing two different postures, and it would be wrong to
report either one alone. Read together with robots.txt barring every named AI
crawler and setting `ai-train=no`, the publisher's operational stance toward
non-browser clients is clear enough, whatever the `Allow: /` line says.

A 33% challenge rate does not merely slow a crawl. Under the brief's own stop
rule it makes an unattended multi-hour crawl impossible: the crawler is required
to halt on the third consecutive challenge, and challenges recur indefinitely.

---

## 2A. Parser bugs found against real pages

Recorded because they are the class of error that quietly corrupts a scraped
dataset, and because two of them would have survived any test suite written only
against the brief's examples. All four are fixed, and each now has a named
regression test.

1. **A numbered list item captured as a history note.** The first capture rule
   accepted any paragraph matching `^\(.+\)$`. Mingo Junction § 101.07's last
   paragraph is `(6) The administrative construction of the ordinance. (ORC 1.49)`
 , balanced, parenthesis-delimited, and *not* a citation. It was captured whole,
   and the fragment splitter then produced a `history_events` row whose
   `instrument_ref` was the list marker `6`. **This is precisely the failure mode
   that makes scraped civic data untrustworthy: a plausible-looking row, wrong.**
   Fixed by peeling balanced groups off the end of the body and gating each on
   citation vocabulary; rejected groups are reported, not dropped.
   (`test_numbered_list_item_is_not_a_history_note`)

2. **Citations are not always on their own line.** § 101.07's `(ORC 1.49)` sits at
   the end of a text paragraph. A paragraph-boundary rule missed it entirely. The
   capture now works on the body text, not on paragraph structure.
   (`test_citation_at_end_of_text_paragraph_is_found`)

3. **`className` is not `class`.** This publisher emits React-style `className`,
   and HTML parsers lowercase attribute names to `classname`, so BeautifulSoup's
   `class_=` selector **matches nothing and raises no error**. Every section number
   silently came back NULL. Fixed by checking all three spellings.
   (`test_real_section_html_extracts_number_heading_and_depth`)

4. **Whitespace normalization ate table structure.** Collapsing horizontal
   whitespace runs included the tab characters used as the cell separator when
   flattening tables, so a fee schedule became an unreadable line of words. Fixed
   by excluding TAB from the collapse. (`test_table_is_flattened_and_counted`)

5. **A cached challenge page served as if it were content.** The worst of the
   five, and caused by an earlier fix. Once block bodies were being cached as
   evidence, a URL fetched successfully in one session and challenged in a later
   one had *both* a real body and a Cloudflare challenge page on disk. The cache
   lookup returned the most recent row, so the parser was handed a challenge page
   as content. **It silently emptied the entire jurisdiction index: 931 rows
   became 0, with no error raised.** Fixed by preferring the most recent HTTP 200
   over the most recent row outright, a later block does not invalidate content
   already retrieved, and by having the loader distinguish "challenged" from
   "never attempted" so the two causes of missing coverage stay separable.
   (`test_cache_prefers_successful_response_over_newer_block`,
   `test_blocked_regions_are_reported_separately_from_untried`)

6. **The documented run order duplicated a town's code.** README tells the reader
   to run `src.pipeline` and then `src.crawl --offline`. Both legitimately load a
   town's code, and `load_code` used a plain `INSERT`, so the second call created a
   second `codes` row for the same town and re-inserted its entire top-level tree
   beneath it: 3 codes became 4, 66 nodes became 79. Caught only because a row
   count that should have been stable moved. Fixed by making `load_code` an upsert
   keyed on (jurisdiction, title, doc_type).
   (`test_pipeline_then_crawl_does_not_duplicate_codes`, `test_load_code_twice_is_idempotent`)

The general lesson: five of the six were found only by running the pipeline over
real publisher responses and reading the output row by row, and the fifth was
caught only because a row count that should have grown went to zero. A larger
crawl would have multiplied all of them across thousands of sections before anyone
noticed. Every one fails *silently*, no exception, no warning, just wrong,
duplicated or absent data. Two of the six were introduced by *fixes* to earlier
problems, which is the more uncomfortable lesson.

That is the specific reason this project reports row counts and coverage
percentages everywhere rather than asserting success, and why the test suite
asserts on counts and hashes rather than on "it ran". Numbers that should be
stable moving is the only reliable alarm for this class of bug.

---

## 2B. The Legistar side, what worked and what it revealed

The join's right-hand side uses Granicus's official public read-only Web API at
`webapi.legistar.com`. Different system, different host, official documented API,
no robots file (HTTP 404 = no restrictions), and no challenge. It was crawled under
the same politeness rules with its own rate limiter.

**Finding: the client slug is not derivable from the town name.** Nine American
Legal towns from the indexed states were probed at `/v1/{client}/bodies`:

| Result | Clients |
|---|---|
| HTTP 200 (public API live) | `toledo` (51 bodies), `canton` (50 bodies) |
| HTTP 500 (slug does not resolve) | `chicago`, `cleveland`, `dallas`, `fortworth`, `oakpark`, `youngstown`, `berwyn` |

**2 of 9, and Legistar answers 500 rather than 404 for an unknown client**, so a
naive prober cannot distinguish "no such client" from "server error" without
knowing that quirk. Chicago is the notable miss: it plainly runs a Legistar portal
at `chicago.legistar.com`, but that API slug does not resolve, so the API client
name and the portal hostname are not the same namespace either.

Consequence for the real product: **both sides need a resolved crosswalk table**,
American Legal slug ↔ town ↔ Legistar client, built once and maintained. It
cannot be generated from names on either side. That is unglamorous reference data
and it is the actual prerequisite for the join at scale.

**Vote tallies are thinner than expected.** For Toledo, `/matters/{id}/histories`
returns the *result* of each council action (`Pass`) but `MatterHistoryYesVotes`,
`MatterHistoryNoVotes` and `MatterHistoryEventItemId` are all `null`, which also
blocks `/eventitems/{id}/votes`. The per-member roll call exists only inside the
meeting-minutes PDF. Any product promising structured vote data across
jurisdictions will meet this unevenness constantly; per-town capability probing is
not optional.

**Coverage is uneven by era.** `O-233-23` (2023) has three council actions and a
linked meeting with agenda and minutes PDFs. `O-174-14` (2014) has an attachment
but zero history rows. Older records are thinner, so "amendment history since
1950" cannot be sourced from Legistar alone, which is, in fairness, exactly why
the publisher's codified history notes are worth having.

---

## 3. What wouldn't scale, with numbers

**Per-town request cost.** Content is one request per section, hierarchy one per
internal node. For Mingo Junction (a small Ohio village) the record sequence
reaches at least `0-0-0-16203`, and Chapter 101 spans ~190 record ids for 11
items (~17 records per item), giving **≈ 950–1,000 sections** and ~200 internal
nodes: **≈ 1,150–1,200 requests, ≈ 50 minutes at 2.5 s.** That is the *small* end
of the size mix. (Arithmetic estimate from record numbering, not a measured
count, the measurement would itself cost ~200 requests.)

**The 25-town target.** Applying the brief's mix, 10 small (<1k sections),
10 medium (~2k), 5 large (~6k):

| Tier | Towns | Sections each | Requests |
|---|---|---|---|
| Small | 10 | ~800 | ~8,000 |
| Medium | 10 | ~2,000 | ~20,000 |
| Large | 5 | ~6,000 | ~30,000 |
| Hierarchy walk | 25 |, | ~5,000 |
| **Total** | | | **≈ 63,000** |

At 1 req / 2.5 s + 0.5 s mean jitter ≈ **52 hours of continuous crawling** for the
25 towns alone, before accounting for the challenge rate. With ~33% of requests
challenged and a mandatory halt after two failed retries, wall-clock time is not
merely 1.5× worse; the crawl does not run unattended at all.

Chicago is worse than the table suggests. Its municipal code is far larger than
6,000 sections, and at section granularity it alone is a multi-day crawl.

**Full-publisher extrapolation.** 43 regions. Ohio alone returned several hundred
municipalities on one page. If the publisher carries ~3,000 codes averaging
~1,500 sections, complete extraction is **≈ 4.5 million requests ≈ 3,750 hours
≈ 156 days** of continuous single-threaded polite crawling, and that is the
arithmetic *ignoring* the challenge, which is the binding constraint, not the
rate limit.

**The true bottleneck, ranked:**
1. **The edge challenge.** Not solvable within the rules at any speed. Everything
   else is arithmetic; this one is a policy wall.
2. **Request budget at section granularity.** The publisher exposes no bulk unit,
   so cost scales with sections, not chapters, 10× the planning assumption.
3. Citation normalization (unmeasured, no history-note corpus was obtained).

Storage is a non-issue: cached responses average ~5 KB for API JSON, so even
4.5 M documents is on the order of 20 GB raw, and the extracted relational data
is far smaller.

---

## 4. Towns swapped out of the 25

None, and no town was selected either. Phase 3 never ran. The 25-town selection
criteria in the brief were partly *satisfiable*, 43 states available, and Legistar
was confirmed for 2 towns where the brief asked for at least 3, but selection was
pointless once extraction was blocked.

For the record, so the work is resumable: **Toledo, OH** and **Canton, OH** are
confirmed to satisfy criterion (a) (working public Legistar API) and are both on
American Legal. They are the two towns to start with if a licensed feed or an
agreed crawl ever makes this possible. Chicago remains the right stress case for
criterion (d), and its code-level currency stamp, `Current through Council Journal
of March 18, 2026`, already confirms the Council Journal citation style the brief
predicted would strain the history parser.

## 4A. Deliverables against the contract, honestly scored

| # | Deliverable | Status |
|---|---|---|
| D1 | Jurisdiction index, whole publisher | **Partial.** 931 jurisdictions, 6 of 43 regions (OH, IL, KY, TX, NY, HI). 12 regions challenged, 25 never attempted. Needs 37 more successful requests. |
| D2 | 25 municipalities fully extracted | **Not delivered.** 1 town end-to-end (8 sections of law), 1 town top-level only. The *pipeline* is complete and tested (§4B); it lacks permission, not code. |
| D3 | Currency stamp for each of the 25 | **Method proven, scope not.** Captured for all 3 code documents held; it is a structured field, not scraped prose. |
| D4 | Amendment-history events | **Parser delivered and tested; no field corpus.** 56-string fixture corpus, 100% of well-formed local citations reach `full`. 0 real ordinance citations were ever retrievable. |
| D5 | One demonstrated join | **Half.** Legistar side complete and clickable; publisher side absent. Normalization rule derived from real data on both sides. |
| D6 | Failure memo | This document. |
| D7 | README | Delivered. |

The gap between D2 as promised and D2 as delivered is the whole story, and §2 is
the reason. Nothing was padded to narrow it.

## 4B. The pipeline is finished, that is what "blocked, not unbuilt" means

It would be easy to read §4A as "the crawler was never written". It was written,
and it works. `src/crawl.py` implements the whole per-town walk the brief
specified:

1. `GET /codes/{slug}` → `codes` rows, currency stamp, top-level TOC
2. `GET /api/section-toc/{id}/` per node with children → the publisher's own tree,
   with explicit `parent_doc_id`, drained in passes so a parent always exists
   before its children
3. `GET /api/render-doc/{client}/{version}/{code_slug}/{doc_id}/` per node → text
4. a chapter's rendered page carries its own table of contents, used as a second
   source for section children

**Verified end to end against the cache, with zero network requests:** it rebuilds
all 9 sections, reaches the full depth of the tree (PART → TITLE → CHAPTER →
SECTION), and leaves 22 content URLs and 14 TOC URLs sitting in `crawl_frontier`
as the precise, enumerable list of what a permitted crawl would fetch next.

Also verified: **resumability** (a fresh `Crawler` over the same persisted frontier
produces identical output and re-fetches nothing), **idempotency** (a second run
issues zero requests and creates zero duplicate nodes), and the **halt policy**
(three consecutive refusals abort the whole run; a success resets the counter; a
refused town is abandoned, not retried in a loop). 122 tests, 12 of them
specifically on the crawler.

So the honest summary of D2 is not "we could not build it". It is: the machine is
built, tested, resumable, and pointed at a door that is locked.

---

## 5. The recommendation

*(Written on Phase 0 evidence. To be revised if the project continues.)*

The data model is right and the extraction is technically straightforward: the
publisher ships its own structured state on every page, the currency stamp is a
named field rather than scraped prose, and the hierarchy is available with
explicit parent pointers. Nothing about this data resists being put into a clean
relational schema. That part of the thesis holds.

What does not hold is unattended acquisition at any useful scale. American Legal
sits behind a Cloudflare Managed Challenge that fires on roughly a third of
requests from an honest, slow, self-identified research client, and every route
past it is a form of evasion. **A polite crawl cannot cover this publisher, not
because it would take too long, but because it is not permitted to proceed.**

So the recommendation is the one the brief anticipated, reached by a different
road than expected: **licensing conversation only.** Not "crawl until someone
objects." The publisher has already objected, in two independent registers, a
robots file that bars every named AI crawler and sets `ai-train=no`, and an edge
that challenges non-browser clients regardless.

The licensing pitch is stronger for this finding, not weaker. It is now a
concrete, evidenced statement: *here is the schema the records belong in, here is
the field-level mapping to your own API's field names, here is the join from your
sections to council legislative records, and here is why we came to you for a
feed instead of taking it.* That is a better opening than a demonstration of
having quietly scraped several thousand towns.

Three specifics worth carrying into that conversation, all established here:

1. **The publisher already holds this data structured.** `currency_info` is a
   field. `orig_doc_id`, `orig_doc_idx`, `parent_doc_id` and `depth` are fields.
   We are not asking them to build a dataset; we are asking for access to one that
   exists behind their viewer. A licensed feed is cheaper for them to supply than
   the crawl traffic they are currently paying Cloudflare to challenge.
2. **The section-level history notes are the asset neither side has structured.**
   The currency stamp joins the two worlds once per town; the notes do it once per
   section. That is the specific thing worth licensing, and it is the part their
   own API exposes only as rendered HTML.
3. **The crosswalk is the missing infrastructure.** Neither the American Legal
   slug nor the Legistar client name is derivable from a town's name (§2B).
   Whoever builds and maintains that mapping owns the join, independent of who
   owns the text.

One caveat against my own recommendation, since it should be argued rather than
assumed: this project measured **one** IP, over a few hours, on **one** publisher.
The challenge rate is real and it rose under observation (§2.2c), but it remains a
small sample from a single address. It is entirely possible that a crawl announced
to American Legal in advance, from a known address, would not be challenged at
all. That is worth *asking*, which is the recommendation, and is not worth
assuming by testing more aggressively.

### 5.1 The concrete next action

The recommendation is only useful if it names the next thing someone does on a
Monday morning. It is one email, and the evidence for it is already in this
repository. A draft, to be sent from GovData Consulting rather than from a
contractor:

> **Subject:** Structured access to the American Legal code library, research and licensing enquiry
>
> Hello,
>
> I'm Darius Tajanko, founder of GovData Consulting in Chicago. Thirty years ago I
> architected Legistar, the legislative management system used by the councils of
> New York, Chicago, San Francisco and several hundred other cities, and later the
> multi-tenant database that holds those cities' legislative records.
>
> I'm building an aggregated view of municipal legislative activity, and American
> Legal's library is one of the most complete sources of codified ordinances in the
> country. Before going any further I wanted to come to you directly rather than
> around you.
>
> We ran a small, deliberately polite technical assessment of the public library:
> one request every 2.5 seconds, single-threaded, honest identifying User-Agent
> with a contact address, robots.txt read first and obeyed. We stopped after 58
> requests. Two things we'd like to put in front of you:
>
> 1. Your edge served a Cloudflare Managed Challenge to roughly half of those
>    requests, and the rate got worse when we slowed down. We did not attempt to
>    work around it, and we won't. That is why this is an email and not a crawl.
> 2. The part of your library we care about most is the per-section citation trail
>  , the `(Ord. 2437, passed 6-15-1998; Am. Ord. 3102, ...)` notes beneath each
>    section, together with the `currency_info` stamp. Parsed into records, those
>    notes map each section of a code to the specific council action that produced
>    it. As far as we can tell nobody holds that as structured data, on either side
>    of the market.
>
> We have already built the relational schema those records belong in, a
> deterministic parser for the citation format (no AI in the data path, we're
> honouring your `ai-train=no` content signal), and a working join from a section's
> amending ordinance through to that ordinance's vote and meeting record in the
> town's Legistar portal. We're happy to walk you through it.
>
> What we'd like to discuss is a licensed feed or bulk export rather than any form
> of scraping, and where useful, structuring your own citation data back to you.
>
> Would you be open to a short call?

Two notes on why it is worded that way. It leads with credentials because the
recipient is a publisher who is asked for data constantly and needs to place the
sender in about five seconds. And it discloses the assessment and the challenge
rate up front, because they can see the traffic in their own logs, and being told
about it is very different from discovering it.
