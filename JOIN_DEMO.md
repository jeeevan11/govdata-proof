# JOIN_DEMO.md, from a codified section to the council record that changed it

**Status: half-join, honestly labelled.** The Legistar side is complete and every
link below is live and clickable. The American Legal side was not obtained,
because the publisher crawl was stopped at the legality gate before any town with
a working Legistar API could be extracted (see FAILURES.md §2). Brief §8.5 asks
for a documented honest miss with a diagnosis rather than silence; that is what
this is. Nothing here is approximated or reconstructed.

Regenerate every fact in this file from cache, with no network access:

```bash
python -m src.join_demo
```

---

## 1. Choosing the towns, verified before selecting, not assumed

Brief §3 says to verify which candidate towns respond on the Legistar public API
rather than guessing from city names. Nine American Legal towns from the indexed
states were probed at `GET https://webapi.legistar.com/v1/{client}/bodies`:

| Client slug | HTTP | Public Legistar API |
|---|---|---|
| `toledo` | 200 | **yes**, 51 bodies |
| `canton` | 200 | **yes**, 50 bodies |
| `chicago` | 500 | no (portal exists at chicago.legistar.com; this API slug does not resolve) |
| `cleveland` | 500 | no |
| `dallas` | 500 | no |
| `fortworth` | 500 | no |
| `oakpark` | 500 | no |
| `youngstown` | 500 | no |
| `berwyn` | 500 | no |

Legistar answers HTTP 500, not 404, for an unknown client slug. Two of nine
guessed slugs resolved. **Finding: the client slug is not derivable from the town
name**, exactly as the American Legal `slug` is not (`Bowling Green` →
`bowlinggreen_oh`). At scale both sides need a resolved crosswalk table, not a
naming convention, a small, unglamorous, absolutely load-bearing piece of
reference data.

Toledo was selected: it is an American Legal town (indexed in `jurisdictions`,
slug `toledo`, state OH) **and** has a working public Legistar API.

---

## 2. The left side, what we would have joined from

The section-level anchor. This is the half that does not exist in the database,
and this section says exactly what would fill it.

Target: **Toledo Municipal Code § 521.05, "Playing ball in streets"**, chosen
because the ordinance in §3 repeals precisely that one section by name, so the
join is unambiguous rather than a plausible-looking near-match.

The SQL that selects join candidates once `history_events` is populated, this is
the actual query, not an illustration:

```sql
-- Candidate amending/repealing instruments for a town, recent enough to exist
-- in a Legistar portal, ordered so the most joinable come first.
SELECT j.name        AS town,
       n.number      AS section_number,
       n.heading     AS section_heading,
       n.source_url  AS section_source_url,
       h.seq,
       h.action,                -- 'amended' | 'repealed' | 'enacted' | ...
       h.instrument_type,       -- 'ordinance' | 'resolution' | ...
       h.instrument_ref,        -- verbatim, e.g. '233-23'
       h.date_iso,
       h.parse_status,
       h.raw_fragment            -- the exact source text this row came from
FROM history_events h
JOIN nodes         n ON n.id = h.section_node_id
JOIN codes         c ON c.id = n.code_id
JOIN jurisdictions j ON j.id = c.jurisdiction_id
WHERE j.slug = 'toledo'
  AND h.action IN ('amended', 'repealed')
  AND h.instrument_type = 'ordinance'
  AND h.date_iso >= '2015-01-01'
  AND h.parse_status = 'full'
ORDER BY h.date_iso DESC;
```

Running it today returns zero rows for Toledo, because Toledo has no `sections`.
The query is correct and runs; the data behind it is absent. Against the one town
we did extract it returns zero for a different and more interesting reason, see
§6.

## 3. The right side, complete, live, verifiable

Every value below comes from a cached response from the official API. The API
URLs and portal links are live.

### The ordinance

| Field | Value |
|---|---|
| Legistar `MatterId` | `39758` |
| **`MatterFile`** | **`O-233-23`** |
| Type / status | Ordinance / Approved |
| Sponsoring body | City Council |
| Introduced | 2023-04-20 |
| Agenda date | 2023-05-02 |
| Passed | **2023-05-02** |
| `MatterEnactmentNumber` | `null`, so `MatterFile` is the only join key available |
| Title | *"Repealing Toledo Municipal Code, Section 521.05, Playing ball in streets; and declaring an emergency."* |

- Portal: <https://toledo.legistar.com/LegislationDetail.aspx?ID=39758>
- API: <https://webapi.legistar.com/v1/toledo/matters/39758>

Note the ordinance title **names the code section it changes**, `521.05`. That
is the join, asserted by the legislature's own record.

### Council actions, `GET /v1/toledo/matters/39758/histories`

| Date | Body | Action | Result | Event |
|---|---|---|---|---|
| 2023-05-02 | City Council | Suspension | Pass | 3439 |
| 2023-05-02 | City Council | Emergency | Pass | 3439 |
| 2023-05-02 | City Council | Passage | **Pass** | 3439 |

**Vote tally limitation, stated plainly:** this API returns the *result* of each
action (`Pass`) but not a numeric tally, `MatterHistoryYesVotes` and
`MatterHistoryNoVotes` are both `null`, and `MatterHistoryEventItemId` is `null`
too, so `/eventitems/{id}/votes` cannot be reached for this client. The
per-member roll call for this vote exists in the meeting minutes PDF linked
below. It is not exposed as structured data by Toledo's Legistar deployment. The
brief asked for a vote tally; this is what is actually available, and inventing
numbers to fill the column was not an option.

### The meeting, `GET /v1/toledo/events/3439`

| Field | Value |
|---|---|
| Body | City Council |
| Date / time | 2023-05-02, 4:00 PM |
| Location | Council Chambers |

- Meeting detail: <https://toledo.legistar.com/MeetingDetail.aspx?LEGID=3439&GID=416&G=E5BDDE21-C978-430C-804D-EE97005A5E73>
- Agenda PDF: <https://legistar2.granicus.com/toledo/meetings/2023/5/3439_A_City_Council_23-05-02_Formal_Agenda.pdf>
- Minutes PDF (contains the roll call): <https://legistar2.granicus.com/toledo/meetings/2023/5/3439_M_City_Council_23-05-02_Meeting_Minutes.pdf>

### Attachments, `GET /v1/toledo/matters/39758/attachments`

Zero for this matter. Attachments are populated for other Toledo ordinances, for
example `O-174-14` (matter `1214`, which amends TMC § 933.02) carries
*"Amended Language 174-14"* at
<https://legistar2.granicus.com/toledo/attachments/3f1660c5-955d-4ea2-8004-2908b044a722.docx>,
and `O-015-24` (matter `40844`) carries two Granicus video links. Reported so the
empty result is read as "this ordinance has none", not "the endpoint failed".

---

## 4. The normalization rule, the actual deliverable of this exercise

Both sides express the same ordinance differently. From real data on both sides:

| Side | Form | Example |
|---|---|---|
| Legistar `MatterFile` | `{letter}-{number}-{yy}` | `O-233-23` |
| American Legal history note (Ohio) | `Ord. {number}-{yy}` | `Ord. 233-23` |
| Our `history_events.instrument_ref` | verbatim token, unnormalised | `233-23` |

So the rule is:

```
instrument_ref "233-23"  →  candidate MatterFile "O-233-23"
```

implemented in `src.join_demo.alp_ref_to_matter_file()`, which returns several
candidate formattings (`O-233-23`, `233-23`, `O233-23`, and a zero-padded
`O-233-23` variant) rather than one guess, because the padding convention varies
across Legistar deployments. The query side is a documented OData filter:

```
GET /v1/toledo/matters?$filter=MatterFile eq 'O-233-23'
```

Three properties of this rule matter more than the rule itself:

1. **It is per-publisher-per-town, not global.** The `O-` prefix is Toledo's
   convention. Another town uses another. This is a crosswalk, not an algorithm.
2. **`instrument_ref` must stay verbatim for it to work.** Had the parser
   normalised `233-23` to `23323`, or stripped a leading zero from `O-015-24`, the
   join key would be destroyed. This is the concrete reason §7.5 forbids
   normalising the token, and why `raw_fragment` sits beside every parsed row.
3. **Matching is fuzzy and must report its attempts.** `search_matters()` returns
   what it found for a given file number; the caller records which formatting hit.
   A join that cannot say *why* it matched is not evidence.

---

## 5. What would complete this join

One request, against a host that is currently challenging us:

```
GET https://codelibrary.amlegal.com/api/render-section/toledo/latest/{toledo_code_slug}/{chapter_doc_id}/{idx}/
```

for the chapter containing TMC § 521.05, then `history.parse_note()` over the
captured trailing parenthetical. If § 521.05 was repealed by `O-233-23`, the
publisher's note should read approximately
`(Repealed by Ord. 233-23, passed 5-2-23)`, which the parser already handles,
`tests/test_history.py::test_appendix_a` covers exactly that shape and asserts
`action='repealed'`, `instrument_ref='2021-07'`-style verbatim capture, and the
two-digit-year pivot. The left side is one polite request away and blocked by
policy, not by engineering.

---

## 6. The one honest join we can run today, and what it shows

Mingo Junction is the only town with extracted sections. Running the §2 query
against it returns **zero rows**, and the reason is informative rather than a
failure:

```
sqlite> SELECT n.number, h.action, h.instrument_type, h.instrument_ref, h.raw_fragment
        FROM history_events h JOIN nodes n ON n.id = h.section_node_id;

101.02 | unknown | state_statute | 1.59(J) | ORC 1.59(J)
101.04 | unknown | state_statute | 1.58    | ORC 1.58
101.07 | unknown | state_statute | 1.49    | ORC 1.49
101.08 | unknown | state_statute | 1.50    | ORC 1.50
```

All four captured citations are **Ohio Revised Code cross-references, not local
ordinances**. Chapter 101 is the administrative boilerplate chapter, whose text
derives from state law. There is nothing to join to a council portal here, and
the parser says so, `instrument_type='state_statute'`, `action='unknown'`, rather
than mislabelling them as ordinances to make the table look populated.

That is the join demo's real result: **the schema and the parser correctly report
the absence of a legislative event.** A pipeline that had fabricated four
ordinance numbers here would have looked far more impressive and been worthless.
