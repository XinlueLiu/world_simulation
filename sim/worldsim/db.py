"""SQLite schema and small helpers. The database is the single source of truth."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path

SCHEMA = """
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);

CREATE TABLE places (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, desc TEXT NOT NULL,
    x REAL NOT NULL, y REAL NOT NULL, gossip REAL NOT NULL
);
CREATE TABLE edges (
    a TEXT NOT NULL, b TEXT NOT NULL, days REAL NOT NULL, kind TEXT NOT NULL,
    PRIMARY KEY (a, b)
);

CREATE TABLE factions (id TEXT PRIMARY KEY, name TEXT NOT NULL, goal TEXT NOT NULL, head TEXT NOT NULL);

-- Accounts hold food (斗) and money (文). Households, the townsfolk group and the
-- off-map county are all accounts, so every transfer has a source and a sink.
CREATE TABLE accounts (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, kind TEXT NOT NULL,
    food REAL NOT NULL, money INTEGER NOT NULL,
    seller INTEGER NOT NULL DEFAULT 0, reserve REAL NOT NULL DEFAULT 0,
    faction TEXT, controllers TEXT NOT NULL DEFAULT '[]',
    rice_mu REAL NOT NULL DEFAULT 0, wheat_mu REAL NOT NULL DEFAULT 0,
    landlord TEXT, rent_share REAL NOT NULL DEFAULT 0,
    temple_income INTEGER NOT NULL DEFAULT 0, size INTEGER NOT NULL DEFAULT 0,
    hoard_until INTEGER NOT NULL DEFAULT 0, closed INTEGER NOT NULL DEFAULT 0,
    fertility REAL NOT NULL DEFAULT 50, young_mu REAL NOT NULL DEFAULT 0, young_turn INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE flows (
    turn INTEGER NOT NULL, account TEXT NOT NULL, phase TEXT NOT NULL,
    money INTEGER NOT NULL DEFAULT 0, food REAL NOT NULL DEFAULT 0,
    PRIMARY KEY (turn, account, phase)
);

CREATE TABLE jobs (
    id INTEGER PRIMARY KEY, employer TEXT NOT NULL, worker TEXT NOT NULL, wage INTEGER NOT NULL,
    start INTEGER NOT NULL, ended INTEGER
);

CREATE TABLE ventures (
    id INTEGER PRIMARY KEY, person TEXT NOT NULL, household TEXT NOT NULL, kind TEXT NOT NULL,
    cost INTEGER NOT NULL, start INTEGER NOT NULL, due INTEGER NOT NULL, status TEXT NOT NULL,
    origin_event INTEGER NOT NULL
);

CREATE TABLE usage (
    turn INTEGER NOT NULL, kind TEXT NOT NULL, calls INTEGER NOT NULL, ai_decisions INTEGER NOT NULL,
    code_decisions INTEGER NOT NULL, prompt_tokens INTEGER NOT NULL, reply_tokens INTEGER NOT NULL,
    forks_ruled INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE world_state (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE regions (id TEXT PRIMARY KEY, name TEXT NOT NULL, kind TEXT NOT NULL, population INTEGER NOT NULL,
    price INTEGER NOT NULL, mood INTEGER NOT NULL, detail TEXT NOT NULL, updated INTEGER NOT NULL);

CREATE TABLE people (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, age INTEGER NOT NULL, birth_month INTEGER NOT NULL,
    job TEXT NOT NULL, home TEXT NOT NULL, work_place TEXT NOT NULL, location TEXT NOT NULL,
    household TEXT NOT NULL, income INTEGER NOT NULL, faction TEXT, public INTEGER NOT NULL,
    traits TEXT NOT NULL, want TEXT NOT NULL, fear TEXT NOT NULL, secret TEXT,
    hunger INTEGER NOT NULL DEFAULT 0, sick INTEGER NOT NULL DEFAULT 0,
    gender TEXT NOT NULL, alive INTEGER NOT NULL DEFAULT 1, spouse TEXT,
    father TEXT, mother TEXT, born_turn INTEGER NOT NULL DEFAULT 0,
    died_turn INTEGER, death_cause TEXT, origin TEXT NOT NULL DEFAULT 'seed',
    background TEXT NOT NULL DEFAULT '{}',
    numeracy INTEGER NOT NULL DEFAULT 1, rationality INTEGER NOT NULL DEFAULT 90,
    drive INTEGER NOT NULL DEFAULT 0,
    away_until INTEGER NOT NULL DEFAULT 0, last_birth INTEGER NOT NULL DEFAULT -999
);

CREATE TABLE relationships (
    a TEXT NOT NULL, b TEXT NOT NULL, kind TEXT NOT NULL, trust INTEGER NOT NULL,
    PRIMARY KEY (a, b)
);

CREATE TABLE facts (
    id TEXT PRIMARY KEY, kind TEXT NOT NULL, text TEXT NOT NULL, truth INTEGER,
    subject TEXT, harm_to TEXT, spread REAL NOT NULL DEFAULT 0,
    created_turn INTEGER NOT NULL, source_event INTEGER
);
-- Who knows what, since when, and how they learned it.
CREATE TABLE knowledge (
    person TEXT NOT NULL, fact TEXT NOT NULL, turn INTEGER NOT NULL,
    via_person TEXT, via_event INTEGER,
    PRIMARY KEY (person, fact)
);

CREATE TABLE tenancies (
    id INTEGER PRIMARY KEY, landlord TEXT NOT NULL, tenant TEXT NOT NULL, mu REAL NOT NULL,
    rent_share REAL NOT NULL, start INTEGER NOT NULL, ended INTEGER, origin_event INTEGER
);

CREATE TABLE debts (
    id INTEGER PRIMARY KEY, lender TEXT NOT NULL, borrower TEXT NOT NULL,
    principal INTEGER NOT NULL, balance REAL NOT NULL, rate REAL NOT NULL,
    due INTEGER NOT NULL, status TEXT NOT NULL, note TEXT NOT NULL,
    created_turn INTEGER NOT NULL, origin_event INTEGER
);

CREATE TABLE weather (turn INTEGER PRIMARY KEY, rain INTEGER NOT NULL, label TEXT NOT NULL,
    pass_open INTEGER NOT NULL, mountain_open INTEGER NOT NULL, event INTEGER NOT NULL);
CREATE TABLE prices (turn INTEGER PRIMARY KEY, price INTEGER NOT NULL, offered REAL NOT NULL,
    demand REAL NOT NULL, event INTEGER NOT NULL);
CREATE TABLE village (turn INTEGER PRIMARY KEY, size INTEGER NOT NULL, mood INTEGER NOT NULL,
    unmet REAL NOT NULL);

-- Every event names its causes: other events (event ids) and/or a decision.
CREATE TABLE events (
    id INTEGER PRIMARY KEY, turn INTEGER NOT NULL, kind TEXT NOT NULL, place TEXT,
    actors TEXT NOT NULL, summary TEXT NOT NULL, data TEXT NOT NULL,
    causes TEXT NOT NULL, decision INTEGER, important INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE decisions (
    id INTEGER PRIMARY KEY, turn INTEGER NOT NULL, person TEXT NOT NULL,
    prompt_sha TEXT NOT NULL, reply TEXT NOT NULL, parsed TEXT,
    status TEXT NOT NULL, reasons TEXT NOT NULL, checks TEXT NOT NULL,
    trigger_events TEXT NOT NULL
);

CREATE INDEX events_turn ON events (turn);
CREATE INDEX knowledge_fact ON knowledge (fact);
CREATE INDEX people_household ON people (household);

CREATE TABLE snapshots (
    turn INTEGER NOT NULL, account TEXT NOT NULL, food REAL NOT NULL, money INTEGER NOT NULL,
    PRIMARY KEY (turn, account)
);
"""


def connect(path: str | Path) -> sqlite3.Connection:
    con = sqlite3.connect(str(path))
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    return con


def create(path: str | Path) -> sqlite3.Connection:
    path = Path(path)
    if path.exists():
        path.unlink()
    con = connect(path)
    con.executescript(SCHEMA)
    return con


def jdump(obj) -> str:
    """Canonical JSON: stable key order and no ASCII escaping, so dumps hash the same."""
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def get_meta(con: sqlite3.Connection, key: str, default: str | None = None) -> str | None:
    row = con.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def set_meta(con: sqlite3.Connection, key: str, value) -> None:
    con.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)", (key, str(value)))


# Tables that make up the world's history. meta is left out because it holds run
# bookkeeping (model name, file paths) that may differ between a run and its replay.
HISTORY_TABLES = (
    "places", "edges", "factions", "accounts", "people", "relationships", "facts",
    "knowledge", "debts", "weather", "prices", "village", "events", "decisions", "snapshots",
    "flows", "jobs", "ventures", "usage", "world_state", "regions", "tenancies",
)


def history_digest(con: sqlite3.Connection) -> str:
    """SHA-256 over every history table, row by row in primary-key order."""
    h = hashlib.sha256()
    for table in HISTORY_TABLES:
        cols = [r["name"] for r in con.execute(f"PRAGMA table_info({table})")]
        h.update(f"#{table}:{','.join(cols)}\n".encode())
        for row in con.execute(f"SELECT * FROM {table} ORDER BY {cols[0]}, {cols[1]}"):
            h.update(jdump([row[c] for c in cols]).encode())
            h.update(b"\n")
    return h.hexdigest()
