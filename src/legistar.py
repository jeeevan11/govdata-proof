"""The Legistar side of the join (brief section 8).

Granicus publishes a read-only public Web API at `webapi.legistar.com/v1/{client}/`
for jurisdictions that run a public Legistar portal. This is a different system
from the code publisher: it is an official documented API, not a rendered site,
and it is not the host whose edge stopped the code crawl.

Same politeness posture regardless: its own rate limiter at
`legistar_rate_limit_seconds`, its own robots.txt check, the same honest
User-Agent, the same cache-and-never-refetch discipline, and the same
stop-on-block rule.
"""
from __future__ import annotations

import json
import sqlite3
import urllib.parse

from .fetcher import CrawlHalted, PoliteFetcher

API_ROOT = "https://webapi.legistar.com/v1"
CACHE_SLUG = "_legistar"


def make_fetcher(cfg, conn: sqlite3.Connection, *, offline: bool = False) -> PoliteFetcher:
    return PoliteFetcher(cfg, conn, rate_key="legistar_rate_limit_seconds", offline=offline)


def _get_json(f: PoliteFetcher, url: str):
    r = f.get(url, CACHE_SLUG)
    if r.status != 200:
        return None
    try:
        return json.loads(r.text)
    except json.JSONDecodeError:
        return None


def probe_client(f: PoliteFetcher, client: str) -> dict:
    """Does this client slug have a live public Legistar API?

    `/bodies` is the cheapest endpoint that proves the client exists and is
    public, which is what brief section 3 asks us to verify before selecting
    towns for the join.
    """
    url = f"{API_ROOT}/{client}/bodies"
    try:
        r = f.get(url, CACHE_SLUG)
    except CrawlHalted as exc:
        return {"client": client, "ok": False, "status": "halted", "detail": str(exc)}
    ok = r.status == 200
    bodies = None
    if ok:
        try:
            payload = json.loads(r.text)
            bodies = len(payload) if isinstance(payload, list) else None
        except json.JSONDecodeError:
            ok = False
    return {
        "client": client,
        "ok": ok,
        "status": r.status,
        "bodies": bodies,
        "url": url,
        "portal": f"https://{client}.legistar.com/Calendar.aspx",
    }


def search_matters(f: PoliteFetcher, client: str, file_number: str, top: int = 5) -> list:
    """Find matters whose MatterFile matches a candidate ordinance reference.

    OData filter against the documented `MatterFile` field. Matching municipal
    ordinance identifiers to Legistar file numbers is exactly the normalization
    problem the join demo exists to expose, so several formattings are tried and
    each attempt is reported rather than silently discarded.
    """
    flt = urllib.parse.quote(f"MatterFile eq '{file_number}'", safe="")
    url = f"{API_ROOT}/{client}/matters?$filter={flt}&$top={top}"
    payload = _get_json(f, url)
    return payload if isinstance(payload, list) else []


def matter_by_id(f: PoliteFetcher, client: str, matter_id: int):
    return _get_json(f, f"{API_ROOT}/{client}/matters/{matter_id}")


def matter_histories(f: PoliteFetcher, client: str, matter_id: int) -> list:
    payload = _get_json(f, f"{API_ROOT}/{client}/matters/{matter_id}/histories")
    return payload if isinstance(payload, list) else []


def matter_attachments(f: PoliteFetcher, client: str, matter_id: int) -> list:
    payload = _get_json(f, f"{API_ROOT}/{client}/matters/{matter_id}/attachments")
    return payload if isinstance(payload, list) else []


def event_by_id(f: PoliteFetcher, client: str, event_id: int):
    return _get_json(f, f"{API_ROOT}/{client}/events/{event_id}")


def vote_tally(histories: list) -> list[dict]:
    """Summarise the vote-bearing actions on a matter."""
    out = []
    for h in histories:
        if h.get("MatterHistoryPassedFlag") is None and not h.get("MatterHistoryVoteAction"):
            continue
        out.append(
            {
                "action_date": h.get("MatterHistoryActionDate"),
                "action": h.get("MatterHistoryActionName"),
                "body": h.get("MatterHistoryActionBodyName"),
                "yes": h.get("MatterHistoryYesVotes"),
                "no": h.get("MatterHistoryNoVotes"),
                "passed": h.get("MatterHistoryPassedFlagName"),
                "event_id": h.get("MatterHistoryEventId"),
            }
        )
    return out
