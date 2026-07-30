"""SQLite helpers. The schema lives in schema.sql; this module only applies it."""
from __future__ import annotations

import pathlib
import sqlite3

from .config import REPO_ROOT

SCHEMA_PATH = REPO_ROOT / "schema.sql"


def connect(db_path: pathlib.Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    return conn


def init(db_path: pathlib.Path) -> sqlite3.Connection:
    conn = connect(db_path)
    conn.executescript(SCHEMA_PATH.read_text())
    conn.commit()
    return conn
