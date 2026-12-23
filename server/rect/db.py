"""SQLite storage: accounts, sessions, inverters and the condensed history."""

import sqlite3
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id            INTEGER PRIMARY KEY,
    username      TEXT    NOT NULL UNIQUE COLLATE NOCASE,
    password_hash TEXT    NOT NULL,
    is_admin      INTEGER NOT NULL DEFAULT 0,
    api_enabled   INTEGER NOT NULL DEFAULT 0,  -- API access when the admin allows it per user
    export_enabled INTEGER NOT NULL DEFAULT 0,  -- data export when the admin allows it per user
    notify_enabled INTEGER NOT NULL DEFAULT 0,  -- notifications when the admin allows them per user
    economics_enabled INTEGER NOT NULL DEFAULT 0,  -- economics page when the admin allows it per user
    forecast_enabled INTEGER NOT NULL DEFAULT 0,  -- forecast and expected yield, per user
    battery_enabled INTEGER NOT NULL DEFAULT 0,  -- battery health, per user
    monitoring_enabled INTEGER NOT NULL DEFAULT 0,  -- insulation, strings, grid voltage, feed-in limit, per user
    reports_enabled INTEGER NOT NULL DEFAULT 0,  -- monthly and yearly reports, per user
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

-- A user asks for a system; an admin approves (web.py pair / admin_pair_requests).
-- No foreign key to inverters: a system is only stored once the request is approved.
CREATE TABLE IF NOT EXISTS pair_requests (
    user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    sn         TEXT    NOT NULL,
    created_at INTEGER NOT NULL,
    PRIMARY KEY (user_id, sn)
) WITHOUT ROWID;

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
    u_max    REAL,  -- highest phase voltage in the 5 minutes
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

-- Admin-requested import of the inverter's own logs for days without data (history.py).
CREATE TABLE IF NOT EXISTS history_import (
    sn        TEXT PRIMARY KEY REFERENCES inverters(sn) ON DELETE CASCADE,
    requested INTEGER NOT NULL DEFAULT 0,
    samples   INTEGER NOT NULL DEFAULT 0,
    days      INTEGER NOT NULL DEFAULT 0,
    last_done INTEGER,
    utc       INTEGER NOT NULL DEFAULT 0  -- values from the logs are stored at their true time (history.correct_times)
);

-- Days the history import wrote: a later import may complete them, unlike days ReCT recorded.
CREATE TABLE IF NOT EXISTS history_days (
    sn  TEXT NOT NULL REFERENCES inverters(sn) ON DELETE CASCADE,
    day TEXT NOT NULL,
    PRIMARY KEY (sn, day)
) WITHOUT ROWID;

-- 5-minute gaps already asked for in the inverter's log, which may not have them (history.fill_gaps).
CREATE TABLE IF NOT EXISTS gap_tries (
    sn    TEXT    NOT NULL REFERENCES inverters(sn) ON DELETE CASCADE,
    ts    INTEGER NOT NULL,
    tries INTEGER NOT NULL,
    PRIMARY KEY (sn, ts)
) WITHOUT ROWID;

-- Days to which the history of a slave was added (slave_history.py), once per slave.
CREATE TABLE IF NOT EXISTS slave_history_days (
    sn       TEXT NOT NULL REFERENCES inverters(sn) ON DELETE CASCADE,
    slave_sn TEXT NOT NULL,
    day      TEXT NOT NULL,
    PRIMARY KEY (sn, slave_sn, day)
) WITHOUT ROWID;

-- Daily figures beyond energy (live.py): battery state, insulation, grid voltage, feed-in limit.
CREATE TABLE IF NOT EXISTS daily_stats (
    sn            TEXT NOT NULL,
    day           TEXT NOT NULL,
    soh           REAL,     -- battery state of health, 0..1
    cycles        REAL,
    capacity_ah   REAL,
    charged_ah    REAL,     -- counters since installation
    discharged_ah REAL,
    bat_temp_min  REAL,
    bat_temp_max  REAL,
    calib_ts      INTEGER,  -- next battery calibration
    riso_min      REAL,     -- lowest insulation resistance of the PV side, ohm
    r_min         REAL,     -- the inverter's own limit for it
    u_max         REAL,     -- highest phase voltage
    u_high_s      INTEGER NOT NULL DEFAULT 0,  -- seconds with a phase at or above 253 V
    limit_w       REAL,     -- feed-in limit
    limit_s       INTEGER NOT NULL DEFAULT 0,  -- seconds of export at the limit
    PRIMARY KEY (sn, day)
) WITHOUT ROWID;

-- Location and PV arrays of a system, for the forecast and the expected yield (plant.py).
CREATE TABLE IF NOT EXISTS plant_setup (
    sn         TEXT PRIMARY KEY REFERENCES inverters(sn) ON DELETE CASCADE,
    lat        REAL NOT NULL,
    lon        REAL NOT NULL,
    arrays     TEXT NOT NULL,  -- [{"kwp": 6.2, "tilt": 30, "azimuth": 180}], azimuth 180 = south
    loss       REAL NOT NULL,  -- system losses in percent
    updated_at INTEGER NOT NULL
);

-- Expected PV power from the weather forecast, W, per hour from ts; later runs overwrite.
CREATE TABLE IF NOT EXISTS forecast (
    sn    TEXT    NOT NULL REFERENCES inverters(sn) ON DELETE CASCADE,
    ts    INTEGER NOT NULL,
    watts REAL    NOT NULL,
    PRIMARY KEY (sn, ts)
) WITHOUT ROWID;

-- Long-term expected yield per month (PVGIS), kWh.
CREATE TABLE IF NOT EXISTS pvgis (
    sn    TEXT    NOT NULL REFERENCES inverters(sn) ON DELETE CASCADE,
    month INTEGER NOT NULL,
    kwh   REAL    NOT NULL,
    PRIMARY KEY (sn, month)
) WITHOUT ROWID;

-- Instance settings edited by the admin, e.g. the legal pages.
CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
) WITHOUT ROWID;

-- Read-only API keys; the key itself is only stored as SHA-256.
CREATE TABLE IF NOT EXISTS api_keys (
    id            INTEGER PRIMARY KEY,
    user_id       INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    name          TEXT    NOT NULL,
    token_hash    TEXT    NOT NULL UNIQUE,
    prefix        TEXT    NOT NULL,
    all_inverters INTEGER NOT NULL,
    allow_json    INTEGER NOT NULL,
    allow_metrics INTEGER NOT NULL,
    disabled      INTEGER NOT NULL DEFAULT 0,
    created_at    INTEGER NOT NULL,
    last_used_at  INTEGER
);

-- Notification rules of a user; 0 switches a rule off.
CREATE TABLE IF NOT EXISTS notify_prefs (
    user_id     INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    offline_min INTEGER NOT NULL DEFAULT 0,
    faults      INTEGER NOT NULL DEFAULT 0,
    soc_below   INTEGER NOT NULL DEFAULT 0,
    warn_iso     INTEGER NOT NULL DEFAULT 0,  -- insulation resistance low
    warn_string  INTEGER NOT NULL DEFAULT 0,  -- one PV string delivers less
    report_month INTEGER NOT NULL DEFAULT 0,  -- monthly report
    report_year  INTEGER NOT NULL DEFAULT 0,  -- yearly report
    ntfy_topic  TEXT    NOT NULL DEFAULT '',
    lang        TEXT    NOT NULL DEFAULT 'en'
);

-- Web Push subscriptions, one per browser or installed app.
CREATE TABLE IF NOT EXISTS push_subscriptions (
    id         INTEGER PRIMARY KEY,
    user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    endpoint   TEXT    NOT NULL UNIQUE,
    p256dh     TEXT    NOT NULL,
    auth       TEXT    NOT NULL,
    created_at INTEGER NOT NULL
);

-- Conditions already notified (offline, soc, fault:<code>), so they are sent once.
CREATE TABLE IF NOT EXISTS notify_state (
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    sn      TEXT    NOT NULL,
    kind    TEXT    NOT NULL,
    PRIMARY KEY (user_id, sn, kind)
) WITHOUT ROWID;

-- Electricity prices of a system, in ct/kWh; each row is valid from its day on.
CREATE TABLE IF NOT EXISTS tariffs (
    id         INTEGER PRIMARY KEY,
    sn         TEXT    NOT NULL REFERENCES inverters(sn) ON DELETE CASCADE,
    direction  TEXT    NOT NULL,              -- import | export
    valid_from TEXT    NOT NULL,              -- YYYY-MM-DD
    kind       TEXT    NOT NULL,              -- fixed | tou | dynamic
    price      REAL,                          -- fixed price; for tou the price outside the windows
    windows    TEXT    NOT NULL DEFAULT '[]', -- tou: [{"from": "22:00", "to": "06:00", "price": 25.0}]
    source     TEXT    NOT NULL DEFAULT '',   -- dynamic: csv | awattar-de | awattar-at
    surcharge  REAL    NOT NULL DEFAULT 0,    -- dynamic: added to the market price
    vat        REAL    NOT NULL DEFAULT 0,    -- dynamic: percent on top of price + surcharge
    UNIQUE (sn, direction, valid_from)
);

-- Prices of dynamic tariffs in ct/kWh: market prices (awattar-de, awattar-at) or uploaded (csv:<sn>).
CREATE TABLE IF NOT EXISTS prices (
    source TEXT    NOT NULL,
    start  INTEGER NOT NULL,
    end    INTEGER NOT NULL,
    price  REAL    NOT NULL,
    PRIMARY KEY (source, start)
) WITHOUT ROWID;

-- Inverters of a key that is not valid for all inverters of its user.
CREATE TABLE IF NOT EXISTS api_key_inverters (
    key_id INTEGER NOT NULL REFERENCES api_keys(id) ON DELETE CASCADE,
    sn     TEXT    NOT NULL REFERENCES inverters(sn) ON DELETE CASCADE,
    PRIMARY KEY (key_id, sn)
) WITHOUT ROWID;
"""


class Database:
    def __init__(self, path: Path):
        self.path = Path(path)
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
        if "u_max" not in columns:
            self.run("ALTER TABLE samples ADD COLUMN u_max REAL")
        user_columns = {row["name"] for row in self.q("PRAGMA table_info(users)")}
        for column in ("api_enabled", "export_enabled", "notify_enabled", "economics_enabled", "forecast_enabled",
                       "battery_enabled", "monitoring_enabled", "reports_enabled"):  # added later
            if column not in user_columns:
                self.run(f"ALTER TABLE users ADD COLUMN {column} INTEGER NOT NULL DEFAULT 0")
        pref_columns = {row["name"] for row in self.q("PRAGMA table_info(notify_prefs)")}
        for column in ("warn_iso", "warn_string", "report_month", "report_year"):
            if column not in pref_columns:
                self.run(f"ALTER TABLE notify_prefs ADD COLUMN {column} INTEGER NOT NULL DEFAULT 0")
        if "utc" not in {row["name"] for row in self.q("PRAGMA table_info(history_import)")}:
            self.run("ALTER TABLE history_import ADD COLUMN utc INTEGER NOT NULL DEFAULT 0")
        # pair_requests first referenced inverters; requests are now made before a system is stored.
        if any(r["table"] == "inverters" for r in self.q("PRAGMA foreign_key_list(pair_requests)")):
            self.run("ALTER TABLE pair_requests RENAME TO pair_requests_old")
            self.conn.executescript(SCHEMA)
            self.run("INSERT OR IGNORE INTO pair_requests SELECT user_id, sn, created_at FROM pair_requests_old")
            self.run("DROP TABLE pair_requests_old")
        # battery_serials was added later; seed it from the BMS serials known so far.
        self.run(
            "INSERT OR IGNORE INTO battery_serials (sn, serial) "
            "SELECT sn, UPPER(bms_sn) FROM inverters WHERE bms_sn != ''"
        )

    @classmethod
    def reader(cls, path: Path) -> "Database":
        """A read-only connection of its own, for work in a worker thread."""
        db = cls.__new__(cls)
        db.path = Path(path)
        db.conn = sqlite3.connect(db.path.resolve().as_uri() + "?mode=ro", uri=True)
        db.conn.row_factory = sqlite3.Row
        return db

    def close(self) -> None:
        self.conn.close()

    def q(self, sql: str, *args) -> list[sqlite3.Row]:
        return self.conn.execute(sql, args).fetchall()

    def one(self, sql: str, *args) -> sqlite3.Row | None:
        return self.conn.execute(sql, args).fetchone()

    def run(self, sql: str, *args) -> sqlite3.Cursor:
        return self.conn.execute(sql, args)

    def setting(self, key: str) -> str:
        row = self.one("SELECT value FROM settings WHERE key = ?", key)
        return row["value"] if row else ""

    def set_setting(self, key: str, value: str) -> None:
        """Stores a setting; an empty value removes it."""
        if value:
            self.run(
                "INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                key, value,
            )
        else:
            self.run("DELETE FROM settings WHERE key = ?", key)
