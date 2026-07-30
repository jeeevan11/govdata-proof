"""Tests for HTML -> text extraction and history-note capture.

The two regression tests at the top are real bugs this parser had against real
publisher pages, caught during Mingo Junction extraction.
"""
from __future__ import annotations

import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from src.htmltext import to_text, trailing_parentheticals  # noqa: E402


# --- regressions against real pages -----------------------------------------


def test_numbered_list_item_is_not_a_history_note():
    """REGRESSION: Mingo Junction 101.07.

    The body's last paragraph is "(6) The administrative construction of the
    ordinance. (ORC 1.49)". An earlier rule that accepted any paragraph matching
    ^\\(.+\\)$ swallowed the whole line, list marker and all.
    """
    body = (
        "101.07 DETERMINATION OF LEGISLATIVE INTENT.\n"
        "(6) The administrative construction of the ordinance. (ORC 1.49)"
    )
    note, rejected = trailing_parentheticals(body)
    assert note == "(ORC 1.49)"
    assert rejected == []


def test_citation_at_end_of_text_paragraph_is_found():
    """REGRESSION: the note is not always on its own line."""
    body = "Some operative text ending in a sentence. (Ord. 2437, passed 6-15-1998)"
    note, _ = trailing_parentheticals(body)
    assert note == "(Ord. 2437, passed 6-15-1998)"


def test_body_with_no_trailing_parenthetical():
    body = 'Sections may be cited by the designation "Section 101.01".'
    assert trailing_parentheticals(body) == (None, [])


# --- capture rules -----------------------------------------------------------


def test_multiple_trailing_blocks_are_kept_in_source_order():
    body = "Text.\n('74 Code, § 92.15)  (Ord. 84-12, passed 3-6-84)"
    note, _ = trailing_parentheticals(body)
    assert note == "('74 Code, § 92.15)  (Ord. 84-12, passed 3-6-84)"


def test_nested_parens_inside_a_note_survive():
    note, _ = trailing_parentheticals("Text. (ORC 1.02(F))")
    assert note == "(ORC 1.02(F))"


def test_non_citation_trailing_group_is_rejected_and_reported():
    """A cross-reference like "(a)" must not become history, but must be visible."""
    note, rejected = trailing_parentheticals("...as defined in subsection (a)")
    assert note is None
    assert rejected == ["(a)"]


def test_rejection_stops_peeling_rather_than_skipping():
    note, rejected = trailing_parentheticals("Text. (Ord. 5, passed 1-2-03) (a)")
    assert note is None
    assert rejected == ["(a)"]


def test_unbalanced_trailing_paren_does_not_crash():
    assert trailing_parentheticals("Text ending oddly )") == (None, [])


def test_empty_input():
    assert trailing_parentheticals(None) == (None, [])
    assert trailing_parentheticals("") == (None, [])


# --- HTML flattening ---------------------------------------------------------

REAL_SECTION_HTML = (
    '<div><span depth="4"></span><CodeOptions destID="rid-0-0-0-728" className="Section">'
    "</CodeOptions>"
    '<div id="rid-0-0-0-728" className="Section toc-destination rbox">'
    '<AnnotationDrawer recordId="0-0-0-728"></AnnotationDrawer>'
    '<h4 className="invalid-characters-in-style-name">'
    '<a name="JD_101.08" id="JD_101.08" title="101.08"></a>'
    '<span className="Section-Numbers">101.08</span>  SEVERABILITY.</h4></div>'
    '<div className="clearfix"></div>'
    '<div id="rid-0-0-0-729" className="rbox Normal-Level">'
    '<AnnotationDrawer recordId="0-0-0-729"></AnnotationDrawer><div>'
    '<div style="text-align:justify;"><span style="font-size:12pt;">'
    "&#160;&#160;&#160;If any provision is held invalid, the invalidity does not affect "
    "the other provisions.  (ORC 1.50)</span></div></div></div>"
)


def test_real_section_html_extracts_number_heading_and_depth():
    out = to_text(REAL_SECTION_HTML)
    assert out["number"] == "101.08"
    assert out["heading"] == "101.08 SEVERABILITY."
    assert out["depth"] == 4
    assert "invalidity does not affect" in out["body_text"]


def test_ui_components_are_stripped_from_text():
    out = to_text(REAL_SECTION_HTML)
    assert "AnnotationDrawer" not in out["body_text"]
    assert "CodeOptions" not in out["body_text"]
    assert "recordId" not in out["body_text"]


def test_nbsp_indentation_collapses_but_words_are_untouched():
    out = to_text(REAL_SECTION_HTML)
    assert "   If any" not in out["body_text"]
    assert "If any provision is held invalid" in out["body_text"]


def test_history_note_found_in_real_section_html():
    out = to_text(REAL_SECTION_HTML)
    note, _ = trailing_parentheticals(out["body_text"])
    assert note == "(ORC 1.50)"


def test_table_is_flattened_and_counted():
    html = (
        "<div><p>Fee schedule:</p>"
        "<table><tr><th>Class</th><th>Fee</th></tr>"
        "<tr><td>A</td><td>$25.00</td></tr>"
        "<tr><td>B</td><td>$50.00</td></tr></table></div>"
    )
    out = to_text(html)
    assert out["tables_flattened"] == 1
    assert "Class\tFee" in out["body_text"]
    assert "A\t$25.00" in out["body_text"]


def test_empty_html_yields_null_body():
    out = to_text("")
    assert out["body_text"] is None


@pytest.mark.parametrize("marker", ["Reserved", "Repealed"])
def test_placeholder_sections_are_kept(marker):
    out = to_text(f'<div id="rid-1" className="Section"><h4>92.15 {marker.upper()}.</h4></div>')
    assert marker.upper() in out["body_text"]
