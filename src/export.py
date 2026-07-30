"""Export every table to exports/{table}.csv.

Includes `fetch_log`, because the request record is part of the deliverable: any
claim in the README about how many requests were made is checkable against it.
"""
from __future__ import annotations

import csv
import pathlib

from . import config, db

TABLES = (
    "jurisdictions",
    "codes",
    "nodes",
    "sections",
    "history_events",
    "fetch_log",
)


def export_all(out_dir: pathlib.Path | None = None) -> dict:
    cfg = config.load()
    out_dir = out_dir or (config.REPO_ROOT / "exports")
    out_dir.mkdir(parents=True, exist_ok=True)
    conn = db.connect(cfg.db_path)
    counts = {}
    for table in TABLES:
        cols = [r[1] for r in conn.execute(f"PRAGMA table_info({table})")]
        # Deterministic row order so the CSVs diff cleanly between runs.
        rows = conn.execute(f"SELECT {', '.join(cols)} FROM {table} ORDER BY 1").fetchall()
        path = out_dir / f"{table}.csv"
        with path.open("w", newline="", encoding="utf-8") as fh:
            writer = csv.writer(fh, lineterminator="\n")
            writer.writerow(cols)
            writer.writerows(rows)
        counts[table] = len(rows)
    conn.close()
    return counts


if __name__ == "__main__":
    for table, n in export_all().items():
        print(f"  {table:16} {n:>6} rows -> exports/{table}.csv")
