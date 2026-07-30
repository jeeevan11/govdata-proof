"""Assemble the join demonstration (D5) from cache. Makes no network requests.

Regenerates the facts quoted in JOIN_DEMO.md, so every claim in that document is
reproducible from the cached responses rather than transcribed by hand:

    python -m src.join_demo
"""
from __future__ import annotations

import json
import urllib.parse

from . import config, db, legistar
from .legistar import API_ROOT

CLIENT = "toledo"
MATTER_ID = 39758          # O-233-23, repeals Toledo Municipal Code 521.05
TARGET_SECTION = "521.05"


def _cached_json(f, url):
    return json.loads(f.get(url, legistar.CACHE_SLUG).text)


def build() -> dict:
    cfg = config.load()
    conn = db.connect(cfg.db_path)
    f = legistar.make_fetcher(cfg, conn, offline=True)  # cache only

    flt = urllib.parse.quote(
        "MatterTypeName eq 'Ordinance' and substringof('Toledo Municipal Code',MatterTitle) "
        "and MatterIntroDate ge datetime'2023-01-01'",
        safe="",
    )
    matters = _cached_json(f, f"{API_ROOT}/{CLIENT}/matters?$top=20&$filter={flt}")
    matter = next(m for m in matters if m["MatterId"] == MATTER_ID)

    histories = _cached_json(f, f"{API_ROOT}/{CLIENT}/matters/{MATTER_ID}/histories")
    attachments = _cached_json(f, f"{API_ROOT}/{CLIENT}/matters/{MATTER_ID}/attachments")
    event_id = next((h["MatterHistoryEventId"] for h in histories if h.get("MatterHistoryEventId")), None)
    event = _cached_json(f, f"{API_ROOT}/{CLIENT}/events/{event_id}") if event_id else None

    # Which of our indexed ALP towns have a confirmed public Legistar API.
    confirmed = []
    for row in conn.execute(
        "SELECT url, http_status FROM fetch_log WHERE url LIKE ? ORDER BY id",
        (f"{API_ROOT}/%/bodies",),
    ):
        client = row["url"].rsplit("/", 2)[-2]
        confirmed.append({"client": client, "status": row["http_status"], "ok": row["http_status"] == 200})

    alp = conn.execute(
        "SELECT j.name, j.state, j.slug, j.library_url FROM jurisdictions j WHERE j.slug = ?",
        (CLIENT,),
    ).fetchone()

    f.close()
    conn.close()
    return {
        "left_side_status": "not obtained -- publisher crawl stopped (FAILURES.md section 2)",
        "alp_town": dict(alp) if alp else None,
        "target_section": TARGET_SECTION,
        "matter": {
            "id": matter["MatterId"],
            "file": matter["MatterFile"],
            "type": matter["MatterTypeName"],
            "status": matter["MatterStatusName"],
            "title": matter["MatterTitle"],
            "intro_date": matter["MatterIntroDate"],
            "passed_date": matter["MatterPassedDate"],
            "body": matter["MatterBodyName"],
            "portal_url": f"https://{CLIENT}.legistar.com/LegislationDetail.aspx?ID={matter['MatterId']}",
            "api_url": f"{API_ROOT}/{CLIENT}/matters/{MATTER_ID}",
        },
        "actions": [
            {
                "date": h.get("MatterHistoryActionDate"),
                "body": h.get("MatterHistoryActionBodyName"),
                "action": h.get("MatterHistoryActionName"),
                "result": h.get("MatterHistoryPassedFlagName"),
                "event_id": h.get("MatterHistoryEventId"),
                "yes_votes": h.get("MatterHistoryYesVotes"),
                "no_votes": h.get("MatterHistoryNoVotes"),
            }
            for h in histories
        ],
        "attachments": [
            {"name": a.get("MatterAttachmentName"), "url": a.get("MatterAttachmentHyperlink")}
            for a in attachments
        ],
        "event": (
            {
                "id": event.get("EventId"),
                "body": event.get("EventBodyName"),
                "date": event.get("EventDate"),
                "time": event.get("EventTime"),
                "location": event.get("EventLocation"),
                "agenda_pdf": event.get("EventAgendaFile"),
                "minutes_pdf": event.get("EventMinutesFile"),
                "portal_url": event.get("EventInSiteURL"),
            }
            if event
            else None
        ),
        "legistar_clients_probed": confirmed,
    }


# The normalization rule, derived from real data on both sides:
#   Legistar MatterFile  : "O-233-23"     (letter prefix, number, two-digit year)
#   ALP history note     : "Ord. 233-23"  (expected shape for Ohio ALP codes)
# so ord_ref "233-23" maps to MatterFile "O-233-23".
def alp_ref_to_matter_file(instrument_ref: str, prefix: str = "O") -> list[str]:
    """Candidate Legistar file numbers for an ALP instrument reference.

    Returns several formattings because this is exactly the fuzzy step the join
    demo exists to expose. Nothing is asserted to be correct; the caller tries
    each and reports which hit.
    """
    ref = instrument_ref.strip()
    candidates = [f"{prefix}-{ref}", ref, f"{prefix}{ref}"]
    if "-" in ref:
        num, _, year = ref.rpartition("-")
        candidates.append(f"{prefix}-{num.zfill(3)}-{year}")
    return list(dict.fromkeys(candidates))


if __name__ == "__main__":
    print(json.dumps(build(), indent=2, default=str))
