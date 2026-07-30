"""Deterministic parser for the citation trail beneath a codified section.

Why this module is the point of the project
-------------------------------------------
The currency stamp joins a code snapshot to the legislative record once per town.
These parentheticals do it once per *section* -- thousands of times per town.
Parsed, they are the map between the law as it stands and the ordinances that
produced it. Most scrapers discard them as noise.

Absolute rules (brief section 2.2):
  * Regex and string work only. No LLM, ever, on this path.
  * Never fabricate. Anything not confidently parsed is NULL, and the exact
    source fragment is retained in `raw_fragment` regardless.
  * A fragment the patterns do not recognise is stored `raw_only`. It is never
    force-fitted into a shape that looks parsed.

Two-digit year pivot (stated verbatim in README, auditable):
    yy <= 26  ->  20yy        else  ->  19yy
The project date is 2026, and municipal codes reach back over a century.
"""
from __future__ import annotations

import datetime as _dt
import re
from dataclasses import dataclass, field

# --- vocabulary -------------------------------------------------------------

ACTION_ENACTED = "enacted"
ACTION_AMENDED = "amended"
ACTION_REPEALED = "repealed"
ACTION_RENUMBERED = "renumbered"
ACTION_PRIOR_CODE = "prior_code"
ACTION_UNKNOWN = "unknown"

T_ORDINANCE = "ordinance"
T_RESOLUTION = "resolution"
T_PRIOR_CODE = "prior_code"
T_CHARTER = "charter"
T_COUNCIL_JOURNAL = "council_journal"   # addition, documented in README
T_STATE_STATUTE = "state_statute"       # addition, documented in README
T_UNKNOWN = "unknown"

STATUS_FULL = "full"
STATUS_PARTIAL = "partial"
STATUS_RAW_ONLY = "raw_only"

YEAR_PIVOT = 26
# Dates after this are treated as impossible for an already-codified enactment.
# A fixed constant, not `today`, so re-parsing from cache is deterministic
# (brief section 9).
PLAUSIBILITY_CUTOFF = _dt.date(2026, 12, 31)
EARLIEST_PLAUSIBLE = _dt.date(1800, 1, 1)

MONTHS = {
    m.lower(): i
    for i, m in enumerate(
        [
            "January", "February", "March", "April", "May", "June",
            "July", "August", "September", "October", "November", "December",
        ],
        start=1,
    )
}
MONTHS.update({m[:3]: i for m, i in list(MONTHS.items())})


@dataclass
class HistoryEvent:
    seq: int
    action: str
    instrument_type: str
    instrument_ref: str | None
    date_raw: str | None
    date_iso: str | None
    parse_status: str
    raw_fragment: str
    notes: list[str] = field(default_factory=list)


# --- block and fragment splitting -------------------------------------------


def split_blocks(raw: str) -> list[str]:
    """Split a captured history string into its top-level parenthetical blocks.

    Paren-depth aware, so `(ORC 1.02(F))` stays one block.
    """
    blocks: list[str] = []
    depth = 0
    start = None
    for i, ch in enumerate(raw):
        if ch == "(":
            if depth == 0:
                start = i
            depth += 1
        elif ch == ")":
            if depth > 0:
                depth -= 1
                if depth == 0 and start is not None:
                    blocks.append(raw[start + 1 : i].strip())
                    start = None
    if depth > 0 and start is not None:  # unterminated -- keep what is there
        blocks.append(raw[start + 1 :].strip())
    if not blocks:
        stripped = raw.strip()
        if stripped:
            blocks.append(stripped)
    return [b for b in blocks if b]


def split_fragments(block: str) -> list[str]:
    """Split one block into fragments on top-level semicolons (brief section 7.2)."""
    frags: list[str] = []
    depth = 0
    buf: list[str] = []
    for ch in block:
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth = max(0, depth - 1)
        if ch == ";" and depth == 0:
            frags.append("".join(buf).strip())
            buf = []
            continue
        buf.append(ch)
    tail = "".join(buf).strip()
    if tail:
        frags.append(tail)
    return [f for f in frags if f]


# --- dates ------------------------------------------------------------------

_DATE_NUMERIC = re.compile(
    r"(?<![\d.\-/])(\d{1,2})\s*[-/]\s*(\d{1,2})\s*[-/]\s*(\d{2}|\d{4})(?![\d\-/])"
)
_DATE_TEXTUAL = re.compile(
    r"\b([A-Z][a-z]{2,8})\.?\s+(\d{1,2})(?:st|nd|rd|th)?\s*,?\s+(\d{4})\b"
)


def expand_two_digit_year(yy: int) -> int:
    """yy <= 26 -> 20yy, else 19yy. The one date assumption in the project."""
    return 2000 + yy if yy <= YEAR_PIVOT else 1900 + yy


def parse_date(text: str) -> tuple[str | None, str | None, list[str]]:
    """Find the first date in `text`.

    Returns (date_raw, date_iso, notes). `date_iso` is None whenever the value
    cannot be trusted; `date_raw` is always whatever the source said.
    """
    notes: list[str] = []

    m = _DATE_NUMERIC.search(text)
    if m:
        raw = m.group(0)
        month, day, year_s = int(m.group(1)), int(m.group(2)), m.group(3)
        year = expand_two_digit_year(int(year_s)) if len(year_s) == 2 else int(year_s)
        iso = _validate(year, month, day, notes)
        return raw, iso, notes

    m = _DATE_TEXTUAL.search(text)
    if m:
        raw = m.group(0)
        month = MONTHS.get(m.group(1).lower()) or MONTHS.get(m.group(1)[:3].lower())
        if month is None:
            notes.append(f"unrecognised month name: {m.group(1)!r}")
            return raw, None, notes
        iso = _validate(int(m.group(3)), month, int(m.group(2)), notes)
        return raw, iso, notes

    return None, None, notes


def _validate(year: int, month: int, day: int, notes: list[str]) -> str | None:
    try:
        d = _dt.date(year, month, day)
    except ValueError as exc:
        notes.append(f"impossible date {year}-{month}-{day}: {exc}")
        return None
    if d > PLAUSIBILITY_CUTOFF:
        notes.append(f"date {d.isoformat()} is after the plausibility cutoff")
        return None
    if d < EARLIEST_PLAUSIBLE:
        notes.append(f"date {d.isoformat()} is implausibly early")
        return None
    return d.isoformat()


# --- fragment classification -------------------------------------------------

# Prior-code references: "'74 Code, § 92.15", "1965 Code § 4-1", "Prior code § 4-4-010".
_PRIOR_CODE = re.compile(
    # The apostrophe in "'74 Code" may be ASCII or a typographic right single
    # quote; the publisher emits both. The token is stored verbatim either way,
    # so leading zeros, hyphens and apostrophes survive (brief section 7.5).
    r"^(?P<ref>(?:['‘’ʼ]\s?\d{2}|\d{4})\s+Code|Prior\s+Code)\b",
    re.I,
)
# Chicago: "Coun. J. 5-18-16, p. 24131", optionally "§ 2".
_COUNCIL_JOURNAL = re.compile(
    r"\bCoun\.?\s*J\.?\s*(?P<date>\d{1,2}[-/]\d{1,2}[-/]\d{2,4})?"
    r"(?:[^,]*,\s*)?(?:p{1,2}\.?\s*(?P<page>[\d\-,\s]+))?",
    re.I,
)
# State statutes left unmodelled by design (brief section 6) but recognised so
# they are not miscounted as unparsed local citations.
_STATE_STATUTE = re.compile(
    r"\b(?:ORC|O\.R\.C\.|R\.C\.|Ohio\s+R\.C\.|[A-Z]{2}\s+Rev\.?\s*Stat\.?|"
    r"Rev\.?\s*Stat\.?|Gen\.?\s*Stat\.?|Comp\.?\s*Laws)\s*"
    r"(?P<ref>§?\s*[\d][\d.\-()A-Za-z]*)",
    re.I,
)
_CHARTER = re.compile(r"\bCharter\b(?:[,\s]*(?:§|Sec(?:tion)?\.?)\s*(?P<ref>[\w.\-]+))?", re.I)

# Instrument number: "2437", "84-12", "2019-42", "No. 2024-17", "2024-17A".
_INSTRUMENT_NUM = re.compile(
    r"\b(?:No\.?|Number|#)?\s*(?P<ref>\d+[A-Za-z]?(?:[-–/]\d+[A-Za-z]?)*)\b"
)

_ORD_TOKEN = re.compile(r"\bOrd(?:inance)?s?\.?\b", re.I)
_RES_TOKEN = re.compile(r"\bRes(?:olution)?s?\.?\b", re.I)

_AMEND_LEAD = re.compile(r"^\s*(?:Am(?:end(?:ed|ment)?)?\.?|As\s+amended\s+by)\b", re.I)
_REPEAL_LEAD = re.compile(r"^\s*(?:Repealed|Rep\.?)\b", re.I)
_RENUM_LEAD = re.compile(r"^\s*(?:Renumbered|Renum\.?)\b", re.I)
_ADDED_LEAD = re.compile(r"^\s*(?:Added|Enacted|Adopted)\b", re.I)


def _classify_action(frag: str, instrument_type: str) -> str:
    if _REPEAL_LEAD.match(frag):
        return ACTION_REPEALED
    if _RENUM_LEAD.match(frag):
        return ACTION_RENUMBERED
    if _AMEND_LEAD.match(frag):
        return ACTION_AMENDED
    if instrument_type == T_PRIOR_CODE:
        return ACTION_PRIOR_CODE
    if _ADDED_LEAD.match(frag):
        return ACTION_ENACTED
    if _ORD_TOKEN.search(frag) or _RES_TOKEN.search(frag):
        return ACTION_ENACTED
    return ACTION_UNKNOWN


def parse_fragment(frag: str, seq: int) -> HistoryEvent:
    """Parse one citation fragment. Never guesses; degrades to raw_only."""
    original = frag
    notes: list[str] = []
    instrument_type = T_UNKNOWN
    instrument_ref: str | None = None

    prior = _PRIOR_CODE.match(frag)
    state = _STATE_STATUTE.search(frag)
    council = "coun" in frag.lower() and re.search(r"\bCoun\.?\s*J", frag, re.I)

    if prior:
        instrument_type = T_PRIOR_CODE
        instrument_ref = prior.group("ref").strip()
    elif council:
        instrument_type = T_COUNCIL_JOURNAL
        m = _COUNCIL_JOURNAL.search(frag)
        page = (m.group("page") or "").strip().rstrip(",") if m else ""
        instrument_ref = f"p. {page}" if page else None
        if instrument_ref is None:
            notes.append("council journal citation with no page number")
    elif state:
        # Deliberately not modelled as a legislative event; recorded so the
        # coverage statistics are not polluted by cross-references.
        instrument_type = T_STATE_STATUTE
        instrument_ref = re.sub(r"\s+", " ", state.group("ref")).strip()
    elif _ORD_TOKEN.search(frag):
        instrument_type = T_ORDINANCE
    elif _RES_TOKEN.search(frag):
        instrument_type = T_RESOLUTION
    elif _CHARTER.search(frag):
        instrument_type = T_CHARTER
        m = _CHARTER.search(frag)
        instrument_ref = (m.group("ref") or "").strip() or None

    action = _classify_action(frag, instrument_type)

    date_raw, date_iso, date_notes = parse_date(frag)
    notes.extend(date_notes)

    if instrument_type in (T_ORDINANCE, T_RESOLUTION) and instrument_ref is None:
        # Look for the number only after the instrument token, so a date earlier
        # in the fragment can never be mistaken for an ordinance number.
        token = _ORD_TOKEN.search(frag) or _RES_TOKEN.search(frag)
        tail = frag[token.end() :] if token else frag
        if date_raw and date_raw in tail:
            tail = tail.split(date_raw)[0]
        m = _INSTRUMENT_NUM.search(tail)
        if m:
            instrument_ref = m.group("ref").strip()
        else:
            notes.append("instrument token present but no identifier found")

    if instrument_type == T_STATE_STATUTE:
        # A state-law cross-reference is not a local legislative event. Say so
        # rather than inventing an action for it.
        status = STATUS_PARTIAL
        action = ACTION_UNKNOWN
        notes.append("state-statute cross-reference; not a local legislative event")
    else:
        parsed_bits = [action != ACTION_UNKNOWN, instrument_ref is not None, date_iso is not None]
        if all(parsed_bits):
            status = STATUS_FULL
        elif any(parsed_bits):
            status = STATUS_PARTIAL
        else:
            status = STATUS_RAW_ONLY

    if instrument_type == T_PRIOR_CODE and date_iso is None:
        notes.append("prior-code reference carries no date by nature")

    return HistoryEvent(
        seq=seq,
        action=action,
        instrument_type=instrument_type,
        instrument_ref=instrument_ref,
        date_raw=date_raw,
        date_iso=date_iso,
        parse_status=status,
        raw_fragment=original,
        notes=notes,
    )


def parse_note(raw: str | None) -> list[HistoryEvent]:
    """Parse a full captured history string into ordered events."""
    if not raw or not raw.strip():
        return []
    events: list[HistoryEvent] = []
    seq = 1
    for block in split_blocks(raw):
        for frag in split_fragments(block):
            events.append(parse_fragment(frag, seq))
            seq += 1
    return events


def coverage(events: list[HistoryEvent]) -> dict:
    total = len(events)
    counts = {STATUS_FULL: 0, STATUS_PARTIAL: 0, STATUS_RAW_ONLY: 0}
    for e in events:
        counts[e.parse_status] += 1
    return {
        "fragments": total,
        **counts,
        "pct_full": round(100 * counts[STATUS_FULL] / total, 1) if total else 0.0,
    }
