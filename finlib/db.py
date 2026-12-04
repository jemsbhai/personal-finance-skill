"""SQLite storage. Amounts are integer cents; negative means money left the account."""
from __future__ import annotations

import os
import sqlite3
from datetime import datetime
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS accounts (
    id          TEXT PRIMARY KEY,
    name        TEXT NOT NULL,
    institution TEXT,
    type        TEXT NOT NULL,          -- credit | bank | brokerage
    folder      TEXT
);

CREATE TABLE IF NOT EXISTS imports (
    file_hash   TEXT PRIMARY KEY,
    path        TEXT NOT NULL,
    account_id  TEXT NOT NULL,
    format      TEXT NOT NULL,
    rows        INTEGER NOT NULL,
    added       INTEGER NOT NULL,
    imported_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS transactions (
    id            INTEGER PRIMARY KEY,
    uid           TEXT NOT NULL UNIQUE,  -- de-duplication key
    account_id    TEXT NOT NULL REFERENCES accounts(id),
    date          TEXT NOT NULL,         -- YYYY-MM-DD
    description   TEXT NOT NULL,         -- raw text from the bank
    merchant      TEXT NOT NULL,         -- cleaned display name
    merchant_key  TEXT NOT NULL,         -- grouping key
    amount_cents  INTEGER NOT NULL,      -- negative = money out
    bank_category TEXT,
    bank_type     TEXT,
    merchant_hint TEXT,                  -- clean merchant name, when the export has one (Apple Card)
    hint_kind     TEXT,                  -- kind suggested by the file format, if any
    category      TEXT NOT NULL,
    kind          TEXT NOT NULL,         -- spend | income | transfer | investing
    source_file   TEXT
);
CREATE INDEX IF NOT EXISTS tx_date     ON transactions(date);
CREATE INDEX IF NOT EXISTS tx_merchant ON transactions(merchant_key);
CREATE INDEX IF NOT EXISTS tx_account  ON transactions(account_id);

-- Every imported source row keeps its identity even when two sources describe
-- the same transaction. A CSV row must not be reused to hide a later bank row.
CREATE TABLE IF NOT EXISTS transaction_sources (
    source_uid       TEXT PRIMARY KEY,
    transaction_id   INTEGER NOT NULL REFERENCES transactions(id) ON DELETE CASCADE,
    source_type      TEXT NOT NULL,
    account_identity TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS source_transaction ON transaction_sources(transaction_id);
CREATE INDEX IF NOT EXISTS source_account ON transaction_sources(account_identity);

-- Keep established reconciliation links after a bank account is remapped, so
-- remapping it back can rejoin the original CSV row instead of duplicating it.
CREATE TABLE IF NOT EXISTS source_matches (
    bank_source_uid TEXT NOT NULL REFERENCES transaction_sources(source_uid) ON DELETE CASCADE,
    csv_source_uid  TEXT NOT NULL REFERENCES transaction_sources(source_uid) ON DELETE CASCADE,
    PRIMARY KEY(bank_source_uid, csv_source_uid)
);

-- Fixes made in the dashboard: one category per merchant.
CREATE TABLE IF NOT EXISTS merchant_rules (
    merchant_key TEXT PRIMARY KEY,
    category     TEXT NOT NULL,
    updated_at   TEXT NOT NULL
);

-- Keep / cancel decisions for recurring charges.
CREATE TABLE IF NOT EXISTS recurring_status (
    stream_key TEXT PRIMARY KEY,
    status     TEXT NOT NULL,            -- review | keep | cancel | canceled | ignore
    note       TEXT,
    updated_at TEXT NOT NULL
);

-- Quick actions you marked done or put off, and transfers you made.
CREATE TABLE IF NOT EXISTS action_status (
    id         TEXT PRIMARY KEY,
    status     TEXT NOT NULL,            -- done | later
    until      TEXT,                     -- for later: hide until this date
    data       TEXT,                     -- JSON, e.g. a transfer you made
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT
);
"""


def connect(path: str | Path) -> sqlite3.Connection:
    path = Path(path)
    os.makedirs(path.parent, exist_ok=True)
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(SCHEMA)
    # Older CSV rows already have deterministic ids. Bank rows are adopted when
    # their provider ids are next seen, since old databases did not retain them.
    conn.execute("INSERT OR IGNORE INTO transaction_sources(source_uid, transaction_id, source_type, account_identity) "
                 "SELECT 'csv:' || uid, id, 'csv', account_id FROM transactions "
                 "WHERE source_file IS NULL OR source_file NOT LIKE 'simplefin:%'")
    conn.execute("INSERT OR IGNORE INTO source_matches(bank_source_uid, csv_source_uid) "
                 "SELECT bank.source_uid, csv.source_uid FROM transaction_sources bank "
                 "JOIN transaction_sources csv ON csv.transaction_id = bank.transaction_id "
                 "WHERE bank.source_type = 'simplefin' AND csv.source_type = 'csv'")
    conn.commit()
    return conn


def now_iso() -> str:
    return datetime.now().replace(microsecond=0).isoformat()


def set_meta(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO meta(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )


def get_meta(conn: sqlite3.Connection, key: str, default: str | None = None) -> str | None:
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default
