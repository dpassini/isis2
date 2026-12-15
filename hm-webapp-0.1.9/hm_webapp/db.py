"""SQLite helpers and schema."""
import sqlite3
import time
from contextlib import contextmanager

from . import config

SCHEMA_VERSION = 1

SCHEMA = """
CREATE TABLE IF NOT EXISTS hosts (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    mac             TEXT NOT NULL UNIQUE,
    name            TEXT NOT NULL UNIQUE,
    uuid            TEXT NOT NULL DEFAULT '',
    serial          TEXT NOT NULL DEFAULT '',
    manufacturer    TEXT NOT NULL DEFAULT '',
    product         TEXT NOT NULL DEFAULT '',
    last_ip         TEXT NOT NULL DEFAULT '',
    first_seen      INTEGER NOT NULL,
    last_seen       INTEGER NOT NULL,
    agent_last_seen INTEGER NOT NULL DEFAULT 0,
    agent_version   TEXT NOT NULL DEFAULT '',
    checked_in      INTEGER NOT NULL DEFAULT 0,
    default_boot    TEXT NOT NULL DEFAULT 'local' CHECK (default_boot IN ('local','agent')),
    inventory       TEXT NOT NULL DEFAULT '{}',
    notes           TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS actions (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    host_id     INTEGER NOT NULL REFERENCES hosts(id) ON DELETE CASCADE,
    action      TEXT NOT NULL,
    args        TEXT NOT NULL DEFAULT '{}',
    after       TEXT NOT NULL DEFAULT 'wait',
    status      TEXT NOT NULL DEFAULT 'queued'
                CHECK (status IN ('queued','dispatched','running','done','failed','canceled')),
    created     INTEGER NOT NULL,
    dispatched  INTEGER,
    finished    INTEGER,
    detail      TEXT NOT NULL DEFAULT '',
    created_by  TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_actions_host_status ON actions(host_id, status);

CREATE TABLE IF NOT EXISTS events (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    host_id  INTEGER NOT NULL REFERENCES hosts(id) ON DELETE CASCADE,
    ts       INTEGER NOT NULL,
    level    TEXT NOT NULL DEFAULT 'info',
    message  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_events_host ON events(host_id, id);
"""


def now() -> int:
    return int(time.time())


def connect(path=None) -> sqlite3.Connection:
    # isolation_level=None: we manage transactions explicitly with tx()
    conn = sqlite3.connect(
        path or config.DB_PATH,
        timeout=15,
        isolation_level=None,
        check_same_thread=False,
    )
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init_db(path=None) -> None:
    conn = connect(path)
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript(SCHEMA)
        conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
    finally:
        conn.close()


@contextmanager
def tx(conn: sqlite3.Connection):
    """BEGIN IMMEDIATE ... COMMIT, so concurrent boots/polls can't double-dispatch."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    else:
        conn.execute("COMMIT")


def add_event(conn, host_id: int, message: str, level: str = "info") -> None:
    conn.execute(
        "INSERT INTO events(host_id, ts, level, message) VALUES (?,?,?,?)",
        (host_id, now(), level, message[:500]),
    )
    # keep the last 500 events per host
    conn.execute(
        "DELETE FROM events WHERE host_id=? AND id NOT IN "
        "(SELECT id FROM events WHERE host_id=? ORDER BY id DESC LIMIT 500)",
        (host_id, host_id),
    )
