"""Extract the server-rendered redux state embedded in every codelibrary page.

Recon finding (Phase 0): codelibrary.amlegal.com is a server-side-rendered React
app. Every HTML response carries the full page model as

    window._redux_state = JSON.parse("<a JS double-quoted, backslash-escaped JSON string>")

This is the site's own data, delivered in its own response -- not an invented or
undocumented API endpoint. Parsing it is strictly more faithful than scraping the
rendered DOM: the values are the publisher's own field values, untouched by
presentation markup.

The string cannot be pulled out with a regex: it contains escaped quotes, so we
scan it as a JavaScript string literal, honouring backslash escapes.
"""
from __future__ import annotations

import json

MARKER = "window._redux_state"


class StateNotFound(ValueError):
    pass


def _scan_js_string(text: str, start: int) -> tuple[str, int]:
    """Read a JS double-quoted string starting at `start` (the opening quote).

    Returns (raw_literal_including_quotes, index_after_closing_quote).
    """
    if text[start] != '"':
        raise StateNotFound(f"expected a string literal at offset {start}")
    i = start + 1
    n = len(text)
    while i < n:
        c = text[i]
        if c == "\\":
            i += 2
            continue
        if c == '"':
            return text[start : i + 1], i + 1
        i += 1
    raise StateNotFound("unterminated JS string literal")


def extract(html: str) -> dict:
    """Return the parsed redux state dict for a codelibrary HTML page."""
    idx = html.find(MARKER)
    if idx == -1:
        raise StateNotFound(MARKER)
    head = html.find("JSON.parse(", idx)
    if head == -1:
        raise StateNotFound("JSON.parse( after " + MARKER)
    quote = html.find('"', head)
    literal, _ = _scan_js_string(html, quote)
    # The literal is a JS string whose *content* is JSON. json.loads on the
    # literal itself decodes the JS escaping; a second loads decodes the JSON.
    inner = json.loads(literal)
    return json.loads(inner)
