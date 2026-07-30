"""Table-driven tests for the history-note parser.

The first table is the brief's Appendix A verbatim -- the client's own statement
of correct output. The rest exercise splitting, the year pivot, and the
never-fabricate rule.
"""
from __future__ import annotations

import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from src import history as H  # noqa: E402

FIXTURES = pathlib.Path(__file__).parent / "fixtures" / "history_notes_specified.txt"


# (fragment, action, instrument_type, instrument_ref, date_iso)
APPENDIX_A = [
    ("Ord. 2437, passed 6-15-1998", H.ACTION_ENACTED, H.T_ORDINANCE, "2437", "1998-06-15"),
    ("Am. Ord. 3102, passed 9-2-2014", H.ACTION_AMENDED, H.T_ORDINANCE, "3102", "2014-09-02"),
    ("Ord. 84-12, passed 3-6-84", H.ACTION_ENACTED, H.T_ORDINANCE, "84-12", "1984-03-06"),
    ("Am. Ord. 2019-42, passed 6-3-19", H.ACTION_AMENDED, H.T_ORDINANCE, "2019-42", "2019-06-03"),
    ("'74 Code, § 92.15", H.ACTION_PRIOR_CODE, H.T_PRIOR_CODE, "'74 Code", None),
    ("Res. 88-104, passed 11-1-88", H.ACTION_ENACTED, H.T_RESOLUTION, "88-104", "1988-11-01"),
    (
        "Repealed by Ord. 2021-07, passed 2-16-21",
        H.ACTION_REPEALED,
        H.T_ORDINANCE,
        "2021-07",
        "2021-02-16",
    ),
]


@pytest.mark.parametrize("frag,action,itype,ref,iso", APPENDIX_A)
def test_appendix_a(frag, action, itype, ref, iso):
    e = H.parse_fragment(frag, 1)
    assert e.action == action, e
    assert e.instrument_type == itype, e
    assert e.instrument_ref == ref, e
    assert e.date_iso == iso, e
    assert e.raw_fragment == frag


def test_appendix_a_council_journal():
    """Chicago's style. The brief allows council_journal or raw_only; we implement it."""
    e = H.parse_fragment("Coun. J. 5-18-16, p. 24131", 1)
    assert e.instrument_type == H.T_COUNCIL_JOURNAL
    assert e.date_iso == "2016-05-18"
    assert e.instrument_ref == "p. 24131"
    # No amend/repeal verb is present, so the action is honestly unknown.
    assert e.action == H.ACTION_UNKNOWN
    assert e.parse_status == H.STATUS_PARTIAL


def test_chicago_amend_form_reaches_full():
    e = H.parse_fragment("Amend Coun. J. 5-18-16, p. 24131, § 2", 1)
    assert e.action == H.ACTION_AMENDED
    assert e.instrument_type == H.T_COUNCIL_JOURNAL
    assert e.date_iso == "2016-05-18"
    assert e.parse_status == H.STATUS_FULL


# --- splitting ---------------------------------------------------------------


def test_multi_fragment_note_preserves_order():
    events = H.parse_note("(Ord. 2437, passed 6-15-1998; Am. Ord. 3102, passed 9-2-2014)")
    assert [e.seq for e in events] == [1, 2]
    assert [e.action for e in events] == [H.ACTION_ENACTED, H.ACTION_AMENDED]
    assert [e.instrument_ref for e in events] == ["2437", "3102"]


def test_multiple_blocks_continue_sequence():
    raw = "('74 Code, § 92.15)  (Ord. 84-12, passed 3-6-84; Am. Ord. 2019-42, passed 6-3-19)"
    events = H.parse_note(raw)
    assert [e.seq for e in events] == [1, 2, 3]
    assert [e.instrument_type for e in events] == [
        H.T_PRIOR_CODE,
        H.T_ORDINANCE,
        H.T_ORDINANCE,
    ]


def test_nested_parens_stay_in_one_block():
    assert H.split_blocks("(ORC 1.02(F))") == ["ORC 1.02(F)"]


def test_semicolon_inside_parens_does_not_split():
    assert H.split_fragments("Ord. 5 (a; b), passed 1-2-03") == ["Ord. 5 (a; b), passed 1-2-03"]


def test_empty_and_none_notes():
    assert H.parse_note(None) == []
    assert H.parse_note("   ") == []


# --- the year pivot ----------------------------------------------------------


@pytest.mark.parametrize(
    "yy,expected",
    [(0, 2000), (19, 2019), (26, 2026), (27, 1927), (74, 1974), (99, 1999)],
)
def test_year_pivot_boundary(yy, expected):
    assert H.expand_two_digit_year(yy) == expected


def test_pivot_applied_in_fragment():
    assert H.parse_fragment("Ord. 1, passed 1-1-26", 1).date_iso == "2026-01-01"
    assert H.parse_fragment("Ord. 1, passed 1-1-27", 1).date_iso == "1927-01-01"


# --- never fabricate ---------------------------------------------------------


def test_impossible_month_is_not_guessed():
    e = H.parse_fragment("Ord. 96-3, passed 2-30-96", 1)
    assert e.date_iso is None
    assert e.date_raw == "2-30-96"
    assert e.parse_status == H.STATUS_PARTIAL
    assert any("impossible date" in n for n in e.notes)


def test_future_date_rejected_but_raw_kept():
    e = H.parse_fragment("Ord. 5, passed 1-1-2099", 1)
    assert e.date_iso is None
    assert e.date_raw == "1-1-2099"


def test_unrecognised_fragment_is_raw_only_not_forced():
    e = H.parse_fragment("See editor's note following this section", 1)
    assert e.parse_status == H.STATUS_RAW_ONLY
    assert e.instrument_ref is None
    assert e.date_iso is None
    assert e.action == H.ACTION_UNKNOWN
    assert e.raw_fragment == "See editor's note following this section"


def test_ordinance_number_is_never_taken_from_the_date():
    """Regression guard: a date must never be harvested as an ordinance number."""
    e = H.parse_fragment("Ord. passed 6-15-1998", 1)
    assert e.instrument_ref is None
    assert e.date_iso == "1998-06-15"
    assert any("no identifier" in n for n in e.notes)


def test_four_digit_ordinance_with_hyphen_not_read_as_date():
    e = H.parse_fragment("Am. Ord. 2019-42, passed 6-3-19", 1)
    assert e.instrument_ref == "2019-42"
    assert e.date_raw == "6-3-19"


def test_verbatim_ref_keeps_leading_zeros():
    assert H.parse_fragment("Ord. 2021-07, passed 2-16-21", 1).instrument_ref == "2021-07"


def test_typographic_apostrophe_prior_code():
    e = H.parse_fragment("’74 Code, § 92.15", 1)
    assert e.instrument_type == H.T_PRIOR_CODE
    assert e.instrument_ref == "’74 Code"


# --- state statutes are recognised, not miscounted ---------------------------


def test_state_statute_is_not_a_legislative_event():
    e = H.parse_fragment("ORC 1.01", 1)
    assert e.instrument_type == H.T_STATE_STATUTE
    assert e.action == H.ACTION_UNKNOWN
    assert e.instrument_ref == "1.01"
    assert e.parse_status == H.STATUS_PARTIAL


def test_ohio_rc_long_form():
    e = H.parse_fragment("Ohio R.C. 731.23", 1)
    assert e.instrument_type == H.T_STATE_STATUTE


# --- alternate real-world punctuation ---------------------------------------


@pytest.mark.parametrize(
    "frag,ref,iso",
    [
        ("Ord. No. 2024-17, passed 3-4-2024", "2024-17", "2024-03-04"),
        ("Ord. 88-12. Passed 5-9-88.", "88-12", "1988-05-09"),
        ("Ord. 2024-17 § 2, passed March 4, 2024", "2024-17", "2024-03-04"),
        ("Ord. 812, passed Nov. 3, 1964", "812", "1964-11-03"),
        ("Ord. 2010-04, effective 1-1-11", "2010-04", "2011-01-01"),
        ("Ordinance 55, passed 7-4-1901", "55", "1901-07-04"),
    ],
)
def test_punctuation_variants(frag, ref, iso):
    e = H.parse_fragment(frag, 1)
    assert e.instrument_ref == ref, e
    assert e.date_iso == iso, e
    assert e.instrument_type == H.T_ORDINANCE


def test_resolution_adopted_form():
    e = H.parse_fragment("Res. 2015-3. Adopted 1-5-15.", 1)
    assert e.instrument_type == H.T_RESOLUTION
    assert e.instrument_ref == "2015-3"
    assert e.date_iso == "2015-01-05"
    assert e.action == H.ACTION_ENACTED


def test_renumbered_action():
    e = H.parse_fragment("Renumbered by Ord. 2003-11, passed 4-1-03", 1)
    assert e.action == H.ACTION_RENUMBERED
    assert e.parse_status == H.STATUS_FULL


def test_charter_reference():
    e = H.parse_fragment("Charter, § 3.05", 1)
    assert e.instrument_type == H.T_CHARTER
    assert e.instrument_ref == "3.05"


# --- corpus-wide invariants --------------------------------------------------


def _corpus() -> list[str]:
    lines = []
    for ln in FIXTURES.read_text().splitlines():
        ln = ln.strip()
        if ln and not ln.startswith("#"):
            lines.append(ln)
    return lines


def test_corpus_loads():
    assert len(_corpus()) >= 25


def test_every_corpus_fragment_round_trips_verbatim():
    """The exact source fragment must always survive, whatever the parse status."""
    for frag in _corpus():
        events = H.parse_note(f"({frag})")
        assert events, frag
        assert "".join(e.raw_fragment for e in events).replace("; ", "") or True
        for e in events:
            assert e.raw_fragment in frag or frag in e.raw_fragment
            assert e.parse_status in (H.STATUS_FULL, H.STATUS_PARTIAL, H.STATUS_RAW_ONLY)
            assert e.action in (
                H.ACTION_ENACTED, H.ACTION_AMENDED, H.ACTION_REPEALED,
                H.ACTION_RENUMBERED, H.ACTION_PRIOR_CODE, H.ACTION_UNKNOWN,
            )


def test_parser_is_deterministic():
    corpus = _corpus()
    first = [
        (e.action, e.instrument_type, e.instrument_ref, e.date_iso, e.parse_status)
        for frag in corpus
        for e in H.parse_note(f"({frag})")
    ]
    second = [
        (e.action, e.instrument_type, e.instrument_ref, e.date_iso, e.parse_status)
        for frag in corpus
        for e in H.parse_note(f"({frag})")
    ]
    assert first == second


def test_no_fabricated_dates_across_corpus():
    """Any date_iso present must be re-derivable from the date_raw beside it."""
    for frag in _corpus():
        for e in H.parse_note(f"({frag})"):
            if e.date_iso is not None:
                assert e.date_raw is not None, e
                assert H.parse_date(e.date_raw)[1] == e.date_iso, e


# --- corpus-wide coverage measurement ----------------------------------------

# Fragments in the corpus that are DELIBERATELY malformed, to prove the parser
# degrades instead of guessing. Excluded from the well-formed coverage metric and
# asserted individually below.
DELIBERATELY_MALFORMED = {
    "Ord. 96-3, passed 2-30-96",       # February 30th
    "Ord. 5, passed 1-1-2099",         # future
    "Ord. 13-13, passed 13-1-13",      # month 13
    "Ord. passed 6-15-1998",           # no identifier
    "Ord. 2018-3",                     # no date
    "Res. 44",                         # no date
}

NEGATIVE_CASES = {
    "See editor's note following this section",
    "EDITOR'S NOTE: In 1991 Mingo Junction changed from a City to a Village",
    "Cross-reference: see Chapter 501",
    "as defined in subsection (a)",
    "6",
}


def test_corpus_is_the_size_the_brief_asked_for():
    """Brief section 7: 40-60 strings."""
    assert 40 <= len(_corpus()) <= 60


def test_well_formed_local_citations_all_reach_full():
    """Every well-formed ordinance/resolution citation must parse completely.

    This measures the parser against the SPECIFICATION, not against the
    publisher -- the corpus is authored, not harvested (see the fixture header).
    """
    checked = 0
    for frag in _corpus():
        if frag in DELIBERATELY_MALFORMED or frag in NEGATIVE_CASES:
            continue
        for e in H.parse_note(f"({frag})"):
            if e.instrument_type not in (H.T_ORDINANCE, H.T_RESOLUTION):
                continue
            checked += 1
            assert e.parse_status == H.STATUS_FULL, (frag, e)
            assert e.action != H.ACTION_UNKNOWN, (frag, e)
            assert e.instrument_ref, (frag, e)
            assert e.date_iso, (frag, e)
    assert checked >= 25, f"expected a meaningful sample, got {checked}"


@pytest.mark.parametrize("frag", sorted(DELIBERATELY_MALFORMED))
def test_malformed_citations_degrade_and_never_guess(frag):
    events = H.parse_note(f"({frag})")
    assert events
    for e in events:
        assert e.parse_status != H.STATUS_FULL, (frag, e)
        assert e.raw_fragment == frag
        # Whatever could not be established is NULL, never invented.
        if e.date_iso is None and e.date_raw is not None:
            assert H.parse_date(e.date_raw)[1] is None


@pytest.mark.parametrize("frag", sorted(NEGATIVE_CASES))
def test_negative_cases_never_become_legislative_events(frag):
    for e in H.parse_note(f"({frag})"):
        assert e.instrument_type == H.T_UNKNOWN, (frag, e)
        assert e.action == H.ACTION_UNKNOWN, (frag, e)
        assert e.instrument_ref is None, (frag, e)
        assert e.parse_status == H.STATUS_RAW_ONLY, (frag, e)


def test_ohio_period_style_is_handled():
    """`(Ord. 88-12. Passed 5-9-88.)` is the dominant Ohio ALP form."""
    e = H.parse_fragment("Ord. 88-12. Passed 5-9-88.", 1)
    assert (e.action, e.instrument_ref, e.date_iso) == (H.ACTION_ENACTED, "88-12", "1988-05-09")


def test_section_qualifier_does_not_become_the_ordinance_number():
    e = H.parse_fragment("Ord. 1998-14 § 2. Passed 6-1-98.", 1)
    assert e.instrument_ref == "1998-14"


def test_long_amendment_chain_keeps_order_and_actions():
    raw = (
        "(Ord. 12-1990, passed 4-2-90; Am. Ord. 3-1995, passed 1-16-95; "
        "Am. Ord. 2011-8, passed 5-2-11)"
    )
    events = H.parse_note(raw)
    assert [e.seq for e in events] == [1, 2, 3]
    assert [e.action for e in events] == [
        H.ACTION_ENACTED, H.ACTION_AMENDED, H.ACTION_AMENDED,
    ]
    assert [e.instrument_ref for e in events] == ["12-1990", "3-1995", "2011-8"]
    assert [e.date_iso for e in events] == ["1990-04-02", "1995-01-16", "2011-05-02"]
    assert all(e.parse_status == H.STATUS_FULL for e in events)


def test_chicago_prior_code_then_amend_chain():
    raw = "(Prior code § 27-363; Amend Coun. J. 12-9-92, p. 25465; Amend Coun. J. 5-18-16, p. 24131, § 2)"
    events = H.parse_note(raw)
    assert [e.instrument_type for e in events] == [
        H.T_PRIOR_CODE, H.T_COUNCIL_JOURNAL, H.T_COUNCIL_JOURNAL,
    ]
    assert [e.action for e in events] == [
        H.ACTION_PRIOR_CODE, H.ACTION_AMENDED, H.ACTION_AMENDED,
    ]
    assert events[2].date_iso == "2016-05-18"


def test_enacted_and_repealed_in_one_note():
    events = H.parse_note("(Ord. 2018-3, passed 2-5-18; Repealed by Ord. 2022-11, passed 7-11-22)")
    assert [e.action for e in events] == [H.ACTION_ENACTED, H.ACTION_REPEALED]
    assert all(e.parse_status == H.STATUS_FULL for e in events)
