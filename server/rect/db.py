"""SQLite storage: accounts, sessions, inverters and the condensed history."""

import sqlite3
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id            INTEGER PRIMARY KEY,
    username      TEXT    NOT NULL UNIQUE COLLATE NOCASE,
    password_hash TEXT    NOT NULL,
    is_admin      INTEGER NOT NULL DEFAULT 0,
    created_at    INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT    PRIMARY KEY,
    user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    expires_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS inverters (
    sn         TEXT    PRIMARY KEY,
    name       TEXT    NOT NULL DEFAULT '',
    bms_sn     TEXT    NOT NULL DEFAULT '',
    first_seen INTEGER NOT NULL,
    last_seen  INTEGER NOT NULL
);

-- Every battery serial number (BMS and modules) an inverter has reported.
-- The module order changes on restarts, so pairing checks membership only.
CREATE TABLE IF NOT EXISTS battery_serials (
    sn     TEXT NOT NULL REFERENCES inverters(sn) ON DELETE CASCADE,
    serial TEXT NOT NULL,
    PRIMARY KEY (sn, serial)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS user_inverters (
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    sn      TEXT    NOT NULL REFERENCES inverters(sn) ON DELETE CASCADE,
    PRIMARY KEY (user_id, sn)
);

-- 5-minute means in watts (soc in percent); grid and battery split by direction.
CREATE TABLE IF NOT EXISTS samples (
    sn       TEXT    NOT NULL,
    ts       INTEGER NOT NULL,
    pv1      REAL,
    pv2      REAL,
    pv_slave REAL,
    ext      REAL,
    house    REAL,
    grid_in  REAL,
    grid_out REAL,
    bat_in   REAL,
    bat_out  REAL,
    soc      REAL,
    PRIMARY KEY (sn, ts)
) WITHOUT ROWID;

-- Day totals in Wh, computed from samples; kept after samples expire.
CREATE TABLE IF NOT EXISTS daily (
    sn           TEXT NOT NULL,
    day          TEXT NOT NULL,
    pv_wh        REAL,
    ext_wh       REAL,
    house_wh     REAL,
    import_wh    REAL,
    export_wh    REAL,
    charge_wh    REAL,
    discharge_wh REAL,
    PRIMARY KEY (sn, day)
) WITHOUT ROWID;

-- Instance settings edited by the admin, e.g. the legal pages.
CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
) WITHOUT ROWID;
"""


class Database:
    def __init__(self, path: Path):
        self.conn = sqlite3.connect(path, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode = WAL")
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.executescript(SCHEMA)
        self._migrate()

    def _migrate(self) -> None:
        columns = {row["name"] for row in self.q("PRAGMA table_info(samples)")}
        if "pv_slave" not in columns:  # added for master/slave systems
            self.run("ALTER TABLE samples ADD COLUMN pv_slave REAL")
        # battery_serials was added later; seed it from the BMS serials known so far.
        self.run(
            "INSERT OR IGNORE INTO battery_serials (sn, serial) "
            "SELECT sn, UPPER(bms_sn) FROM inverters WHERE bms_sn != ''"
        )

    def q(self, sql: str, *args) -> list[sqlite3.Row]:
        return self.conn.execute(sql, args).fetchall()

    def one(self, sql: str, *args) -> sqlite3.Row | None:
        return self.conn.execute(sql, args).fetchone()

    def run(self, sql: str, *args) -> sqlite3.Cursor:
        return self.conn.execute(sql, args)
