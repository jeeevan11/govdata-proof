"""Deterministic HTML -> text for American Legal section payloads.

The publisher's `html` field is React-flavoured pseudo-markup: `className`
instead of `class`, UI components (`<AnnotationDrawer>`, `<CodeOptions>`) mixed
into the content tree, and `<Link to="{{ pathname: '...' }}">` for internal
cross-references.

Rules, from brief section 2.2 and section 6:
  * Preserve the original text exactly. Normalize whitespace only.
  * Do not clean up statutory language, section numbers, or citations.
  * Leave state-statute cross-references in the text; do not model them.
  * Flatten tables to text and admit the loss in FAILURES.md.

No LLM is involved at any point.
"""
from __future__ import annotations

import html as htmllib
import re
import unicodedata

from bs4 import BeautifulSoup

# UI chrome carrying no legal content.
DROP_TAGS = ("annotationdrawer", "codeoptions")
# Elements that start a new line in the flattened text. Document structure
# (paragraph breaks, subsection breaks) is legally meaningful, so it survives.
BLOCK_TAGS = ("div", "p", "h1", "h2", "h3", "h4", "h5", "h6", "li", "tr", "br")

# Horizontal whitespace, EXCLUDING tab: tabs are load-bearing as the cell
# separator produced by flatten_tables(), so they must survive normalization.
_WS = re.compile("[\u0020\u00a0\u1680\u2000-\u200a\u202f\u205f\u3000]+")
_TABS = re.compile(r"\t+")
_BLANKS = re.compile(r"\n{2,}")


def _normalize_ws(text: str) -> str:
    """Collapse horizontal whitespace runs; keep line structure. Nothing else."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    # Non-breaking spaces are used purely for indentation by this publisher.
    text = _WS.sub(" ", text)
    text = _TABS.sub("\t", text)
    lines = [ln.strip(" \n") for ln in text.split("\n")]
    lines = [ln for ln in lines if ln.strip()]
    return "\n".join(lines)


# This markup carries React's `className`, not `class`. HTML parsers lowercase
# attribute names, so it arrives as `classname` -- which means BeautifulSoup's
# `class_=` selector silently matches nothing. Check every spelling.
CLASS_ATTRS = ("classname", "className", "class")


def class_tokens(tag) -> set[str]:
    tokens: set[str] = set()
    for attr in CLASS_ATTRS:
        value = tag.attrs.get(attr)
        if isinstance(value, str):
            tokens.update(value.split())
        elif isinstance(value, list):
            tokens.update(value)
    return tokens


def find_by_class(soup: BeautifulSoup, name: str, token: str):
    for tag in soup.find_all(name):
        if token in class_tokens(tag):
            return tag
    return None


def flatten_tables(soup: BeautifulSoup) -> int:
    """Turn <table> into tab-separated lines. Returns how many tables were flattened.

    This is a lossy step: column alignment, spans and nested structure are gone.
    Callers record the count so the loss is reportable rather than silent.
    """
    count = 0
    for table in soup.find_all("table"):
        rows = []
        for tr in table.find_all("tr"):
            cells = [c.get_text(" ", strip=True) for c in tr.find_all(["td", "th"])]
            if any(cells):
                rows.append("\t".join(cells))
        table.replace_with(BeautifulSoup("<div>" + "\n".join(rows) + "</div>", "html.parser"))
        count += 1
    return count


def to_text(item_html: str) -> dict:
    """Render one publisher `html` payload to text plus structural metadata."""
    soup = BeautifulSoup(item_html, "html.parser")

    for name in DROP_TAGS:
        for tag in soup.find_all(name):
            tag.decompose()

    depths = [int(d) for d in re.findall(r'depth="(\d+)"', item_html)]
    tables_flattened = flatten_tables(soup)

    # Heading: the publisher marks section numbers with a dedicated span.
    number = None
    num_span = find_by_class(soup, "span", "Section-Numbers")
    if num_span:
        number = num_span.get_text(" ", strip=True) or None

    heading_el = soup.find(["h1", "h2", "h3", "h4", "h5", "h6"])
    heading = None
    if heading_el:
        heading = _normalize_ws(htmllib.unescape(heading_el.get_text(" "))).replace("\n", " ")
        heading = heading.strip() or None

    for tag in soup.find_all(BLOCK_TAGS):
        tag.insert_before("\n")
        tag.insert_after("\n")

    raw = htmllib.unescape(soup.get_text(""))
    # The publisher emits typographic apostrophes/quotes; NFC only, no ASCII folding,
    # because "'74 Code" tokens must stay byte-faithful to the source.
    raw = unicodedata.normalize("NFC", raw)
    body = _BLANKS.sub("\n", _normalize_ws(raw))

    return {
        "body_text": body or None,
        "heading": heading,
        "number": number,
        "depth": min(depths) if depths else None,
        "tables_flattened": tables_flattened,
        "paragraphs": body.split("\n") if body else [],
    }


# A trailing parenthetical only counts as a citation trail if it actually looks
# like a citation. Without this gate, a body ending "...as defined in subsection
# (a)" would be captured as history, and a numbered list item "(6) The
# administrative construction of the ordinance." would be misread as a note.
# Deliberately broad -- it gates on citation vocabulary, a date, or a section
# symbol -- and anything it rejects is reported rather than silently dropped.
_LOOKS_LIKE_CITATION = re.compile(
    r"""
      \b(?: Ord(?:inance)?s?\. | Res(?:olution)?s?\. | Coun\.?\s*J
          | ORC | O\.R\.C\. | R\.C\. | Rev\.?\s*Stat | Gen\.?\s*Stat
          | Comp\.?\s*Laws | Charter | Code )\b
    | \bAm\.
    | \b(?: Repealed | Renumbered | passed | adopted | enacted
          | effective | approved | amended )\b
    | \d{1,2}\s*[-/]\s*\d{1,2}\s*[-/]\s*\d{2,4}
    | §
    """,
    re.I | re.X,
)


def _match_open_paren(text: str, close_idx: int) -> int | None:
    """Index of the '(' matching the ')' at `close_idx`, or None."""
    depth = 0
    for i in range(close_idx, -1, -1):
        ch = text[i]
        if ch == ")":
            depth += 1
        elif ch == "(":
            depth -= 1
            if depth == 0:
                return i
    return None


def trailing_parentheticals(body_text: str | None) -> tuple[str | None, list[str]]:
    """Peel the trailing parenthetical citation block(s) off a section body.

    Brief section 7.1: the citation trail is the final element of the section.
    Real pages put it either on its own line or at the end of the last text
    paragraph, so this works on the body text rather than on paragraph
    boundaries: peel balanced groups off the end while they look like citations.

    Returns (history_raw, rejected) where `rejected` lists trailing groups that
    were balanced but failed the citation gate. Those stay in `body_text` and are
    surfaced by the QA report, so a citation style this gate does not recognise
    shows up as a reviewable item instead of vanishing.

    Placement caveat: none of the sections retrieved before the crawl stopped
    carries an ordinance citation, so this rule is implemented from the brief's
    specification and is NOT yet confirmed against a real `(Ord. ...)` note.
    Recorded as an open risk in FAILURES.md.
    """
    if not body_text:
        return None, []
    remaining = body_text.rstrip()
    collected: list[str] = []
    rejected: list[str] = []
    while remaining.endswith(")"):
        open_idx = _match_open_paren(remaining, len(remaining) - 1)
        if open_idx is None:
            break
        group = remaining[open_idx:]
        if not _LOOKS_LIKE_CITATION.search(group):
            rejected.append(group)
            break
        collected.append(group)
        remaining = remaining[:open_idx].rstrip()
    if not collected:
        return None, rejected
    return "  ".join(reversed(collected)), rejected
