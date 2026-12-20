"""Imports the inverter's own logs into the gaps of ReCT's history.

The inverter keeps logs of its own: 5-minute means for roughly the last one to
three months, and day totals reaching back much further. A log is read by
sending a WRITE frame with a timestamp to the log's object id; the answer holds
the entries up to that time (5-minute logs: 12 hours, day logs: 288 days).
These WRITE frames select what to read and change no setting. They are the only
WRITE frames ReCT ever sends, and only to the ids in LOG_IDS (see log_request).

Only gaps are filled; existing rows are never replaced, and a bucket written
by the live data later replaces an imported one. The logs only know the
inverter that answers, so in a master/slave system the slaves' PV and battery
are missing from imported rows. House consumption stays complete, because the
master's S0 value covers the slaves' AC power.

Log timestamps are UTC: a 5-minute entry at T is the mean power over
(T - 300, T]; a day entry at 23:59:59 holds that UTC day.
"""

import asyncio
import logging
import math
import struct
import time
from datetime import date, datetime, timezone
from typing import Awaitable, Callable

from rctclient.frame import make_frame
from rctclient.registry import REGISTRY
from rctclient.types import Command

from . import config
from .live import BUCKET_S, Hub, Inverter, negative_part, positive

log = logging.getLogger("rect.history")

MINUTE_LOGS = {
    "pv1": "logger.minutes_ea_log_ts",
    "pv2": "logger.minutes_eb_log_ts",
    "ext": "logger.minutes_eext_log_ts",
    "load": "logger.minutes_eload_log_ts",  # without the S0 source, like g_sync.p_ac_load_sum_lp
    "grid_in": "logger.minutes_egrid_load_log_ts",
    "grid_out": "logger.minutes_egrid_feed_log_ts",  # negative
    "battery": "logger.minutes_ebat_log_ts",  # > 0 discharging, like g_sync.p_acc_lp
    "soc": "logger.minutes_soc_log_ts",  # 0..1
}
DAY_LOGS = {
    "pv1": "logger.day_ea_log_ts",
    "pv2": "logger.day_eb_log_ts",
    "ext": "logger.day_eext_log_ts",
    "load": "logger.day_eload_log_ts",
    "grid_in": "logger.day_egrid_load_log_ts",
    "grid_out": "logger.day_egrid_feed_log_ts",
}
LOG_IDS = {name: REGISTRY.get_by_name(name).object_id for name in (*MINUTE_LOGS.values(), *DAY_LOGS.values())}
ALLOWED_IDS = frozenset(LOG_IDS.values())

START_DELAY_S = 60  # let the slave and battery values arrive first
RUN_INTERVAL_S = 3600  # after a complete run; gaps only appear while offline
REQUEST_TIMEOUT_S = 15
REQUEST_PAUSE_S = 0.3  # keep the load on the inverter low
WINDOW_S = 12 * 3600  # one answer of a 5-minute log
GAP_TOLERANCE = 2  # buckets a window may miss before it is fetched
EMPTY_WINDOWS_STOP = 2  # the 5-minute log ends after this many empty answers
MAX_DAY_REQUESTS = 40  # per day log, 288 days each
MIN_TS = int(datetime(2015, 1, 1, tzinfo=timezone.utc).timestamp())  # unset entries carry the year 2000
MAX_W = 100_000
MAX_WH = 2_000_000

running: dict[str, bool] = {}  # serial number -> import past its start delay

ReadLog = Callable[[int, int], Awaitable[dict[int, float]]]


def log_request(object_id: int, ts: int) -> bytes:
    """The WRITE frame that asks a log for its entries up to ts."""
    if object_id not in ALLOWED_IDS:
        raise ValueError(f"not a log id: {object_id:#x}")
    return make_frame(Command.WRITE, object_id, struct.pack(">i", int(ts)))


def decode_log(data: bytes) -> dict[int, float]:
    """Answer of a log: a header timestamp, then (uint32 UTC timestamp, float) pairs."""
    out: dict[int, float] = {}
    if len(data) < 4 or (len(data) - 4) % 8:
        return out
    for offset in range(4, len(data), 8):
        ts, value = struct.unpack_from(">If", data, offset)
        if ts >= MIN_TS and math.isfinite(value):
            out[ts] = value
    return out


def _bounded(value: float | None, limit: float) -> float | None:
    return value if value is not None and abs(value) <= limit else None


def state(hub: Hub, sn: str) -> dict:
    row = hub.db.one("SELECT * FROM history_import WHERE sn = ?", sn)
    return {
        "running": running.get(sn, False),
        "requested": bool(row and row["requested"]),
        "samples": row["samples"] if row else 0,
        "days": row["days"] if row else 0,
        "last_done": row["last_done"] if row else None,
    }


def request(hub: Hub, sn: str) -> None:
    """Asks for a full run, day logs included, at the next connection."""
    hub.db.run(
        "INSERT INTO history_import (sn, requested) VALUES (?, 1) "
        "ON CONFLICT(sn) DO UPDATE SET requested = 1, days_done = 0",
        sn,
    )


def due(hub: Hub, sn: str, now: float) -> bool:
    row = hub.db.one("SELECT requested, last_done FROM history_import WHERE sn = ?", sn)
    return row is None or bool(row["requested"]) or not row["last_done"] or now - row["last_done"] >= RUN_INTERVAL_S


async def run(read_log: ReadLog, hub: Hub, inv: Inverter) -> None:
    """One import pass over an open connection of the inverter."""
    sn = inv.sn
    if sn in running or not due(hub, sn, time.time()):
        return
    running[sn] = False
    try:
        await asyncio.sleep(START_DELAY_S)
        running[sn] = True
        hub.db.run("INSERT OR IGNORE INTO history_import (sn, requested) VALUES (?, 0)", sn)
        await import_samples(read_log, hub, inv)
        row = hub.db.one("SELECT days_done FROM history_import WHERE sn = ?", sn)
        if not row["days_done"]:
            await import_days(read_log, hub, inv)
        hub.db.run(
            "UPDATE history_import SET requested = 0, days_done = 1, last_done = ? WHERE sn = ?",
            int(time.time()), sn,
        )
        log.info("history import for %s complete", sn)
    except (asyncio.TimeoutError, ConnectionError, OSError):
        log.info("history import for %s interrupted; continues at the next connection", sn)
    finally:
        running.pop(sn, None)


async def import_samples(read_log: ReadLog, hub: Hub, inv: Inverter) -> int:
    """Walks back from now in 12-hour windows and fills those with missing buckets."""
    db, sn = hub.db, inv.sn
    now = time.time()
    end = int((now - 3 * BUCKET_S) // BUCKET_S) * BUCKET_S  # leave the live bucket alone
    floor = now - config.RETENTION_DAYS * 86400
    expected = WINDOW_S // BUCKET_S
    empty = added = 0
    while end - WINDOW_S >= floor and empty < EMPTY_WINDOWS_STOP:
        start = end - WINDOW_S
        have = db.one("SELECT COUNT(*) AS n FROM samples WHERE sn = ? AND ts >= ? AND ts < ?", sn, start, end)["n"]
        if have < expected - GAP_TOLERANCE:
            logs: dict[str, dict[int, float]] = {}
            for key, name in MINUTE_LOGS.items():
                if key in ("battery", "soc") and not inv.has_battery:
                    continue
                logs[key] = await read_log(LOG_IDS[name], end)
                await asyncio.sleep(REQUEST_PAUSE_S)
                if key == "pv1" and not logs[key]:
                    break  # nothing logged here
            if logs.get("pv1"):
                empty = 0
                count = store_samples(hub, inv, logs, start, end)
                added += count
                db.run("UPDATE history_import SET samples = samples + ? WHERE sn = ?", count, sn)
            else:
                empty += 1
        end = start
    return added


def store_samples(hub: Hub, inv: Inverter, logs: dict[str, dict[int, float]], start: int, end: int) -> int:
    db, sn = hub.db, inv.sn
    days: set[date] = set()
    added = 0
    db.run("BEGIN")
    try:
        for ts in sorted(logs["pv1"]):
            bucket = ts - BUCKET_S
            if not start <= bucket < end:
                continue

            def value(key: str) -> float | None:
                return _bounded(logs.get(key, {}).get(ts), MAX_W)

            load, ext, battery, soc = value("load"), value("ext"), value("battery"), value("soc")
            row = (
                positive(value("pv1")),
                positive(value("pv2")),
                ext if inv.has_ext else None,
                None if load is None else load + (ext or 0.0),
                positive(value("grid_in")),
                negative_part(value("grid_out")),
                negative_part(battery),
                positive(battery),
                None if soc is None or not 0 <= soc <= 1 else soc * 100,
            )
            cur = db.run(
                "INSERT OR IGNORE INTO samples (sn, ts, pv1, pv2, ext, house, grid_in, grid_out, bat_in, bat_out, soc) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                sn, bucket, *row,
            )
            if cur.rowcount:
                added += 1
                days.add(datetime.fromtimestamp(bucket, config.TZ).date())
        db.run("COMMIT")
    except BaseException:
        db.run("ROLLBACK")
        raise
    for day in sorted(days):
        hub.update_daily(sn, day)
    return added


async def import_days(read_log: ReadLog, hub: Hub, inv: Inverter) -> int:
    """Adds day totals for days without any row; these are UTC days."""
    db, sn = hub.db, inv.sn
    totals: dict[date, dict[str, float]] = {}
    for key, name in DAY_LOGS.items():
        ts = int(time.time())
        for _ in range(MAX_DAY_REQUESTS):
            entries = await read_log(LOG_IDS[name], ts)
            await asyncio.sleep(REQUEST_PAUSE_S)
            if not entries:
                break
            for entry_ts, value in entries.items():
                if _bounded(value, MAX_WH) is not None:
                    totals.setdefault(datetime.fromtimestamp(entry_ts, timezone.utc).date(), {})[key] = value
            ts = min(entries) - 1
    today = datetime.now(config.TZ).date()
    added = 0
    db.run("BEGIN")
    try:
        for day, t in sorted(totals.items()):
            if day >= today or not any(t.get(k) for k in ("pv1", "load", "grid_in")):
                continue  # running day, or before the inverter was installed
            load, ext = t.get("load"), t.get("ext")
            cur = db.run(
                "INSERT OR IGNORE INTO daily (sn, day, pv_wh, ext_wh, house_wh, import_wh, export_wh, charge_wh, discharge_wh) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                sn, day.isoformat(),
                (positive(t.get("pv1")) or 0.0) + (positive(t.get("pv2")) or 0.0),
                (ext or 0.0) if inv.has_ext else 0.0,
                None if load is None else load + (ext or 0.0),
                positive(t.get("grid_in")),
                negative_part(t.get("grid_out")),
                None if inv.has_battery else 0.0,  # the day logs have no battery figures
                None if inv.has_battery else 0.0,
            )
            added += cur.rowcount
        db.run("UPDATE history_import SET days = days + ? WHERE sn = ?", added, sn)
        db.run("COMMIT")
    except BaseException:
        db.run("ROLLBACK")
        raise
    return added
