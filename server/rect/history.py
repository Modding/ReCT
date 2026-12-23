"""Imports the inverter's own logs for days without any history in ReCT.

The inverter keeps logs of its own: 5-minute means for roughly the last one to
three months, and day totals reaching back much further. A log is read by
sending a WRITE frame with a timestamp to the log's object id; the answer holds
the entries up to that time (5-minute logs: back to the start of that day,
at most 287 entries; day logs: 288 days). Older entries need another request
ending just before the oldest entry of the answer. A request for a time before
the oldest entry of a log gets no answer at all: the import takes that as the
end of the log.
These WRITE frames select what to read and change no setting. They are the only
WRITE frames ReCT ever sends, and only to the ids in LOG_IDS (see log_request).

The import runs only when an admin asks for it, and it fills only past days
that ReCT did not record: days without any data, and days an earlier import
wrote (it completes them; days before the inverter's first connection to ReCT
count as such). A day ReCT recorded, even in part, is never touched, and
neither is the running day. The reason: the logs only know the
inverter that answers, so in a master/slave system imported data lacks the
slaves' PV and battery; mixing it into recorded days would make them worse.
House consumption stays complete, because the master's S0 value covers the
slaves' AC power.

Gaps are a different case: 5-minute values missing in the last GAP_DAYS days since the
inverter was registered, because the server or the connection was down. ReCT fills
them on its own from the 5-minute logs as soon as the inverter is connected again
(fill_gaps), without an admin request. Only missing values are added, recorded ones
stay. In a master/slave system the filled values lack the slaves' PV and battery,
like imported ones; that is still better than a hole in the day.

Log timestamps are times of the inverter's own clock (live.LogClock), and so are the days
above; in_utc converts them. A 5-minute entry at T is the mean power over (T - 300, T]; a day
entry at 23:59:59 holds that day of the clock. ReCT first took them as UTC and stored values
from the logs hours off; correct_times moves those once per inverter.
"""

import asyncio
import logging
import math
import struct
import time
from datetime import date, datetime, timedelta, timezone
from typing import Awaitable, Callable

from rctclient.frame import make_frame
from rctclient.registry import REGISTRY
from rctclient.types import Command

from . import backup, config
from .live import BUCKET_S, Hub, Inverter, LogClock, day_bounds, negative_part, positive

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
REQUEST_TIMEOUT_S = 15
ATTEMPTS = 3  # per log request; the inverter now and then drops an answer
RETRY_AFTER_S = 300  # after an interrupted import
REQUEST_PAUSE_S = 0.3  # keep the load on the inverter low
MAX_PAGES = 4  # requests per 5-minute log and day; a day can span two days of the log
EMPTY_DAYS_STOP = 2  # the 5-minute log ends after this many days without entries
GAP_DAYS = 28  # gaps in recorded data are filled this far back
GAP_TRIES = 3  # a gap is asked for this often, also across restarts; the log may not have it
GAP_CHECK_S = 600  # at most this often per inverter
MAX_DAY_REQUESTS = 40  # per day log, 288 days each
MIN_TS = int(datetime(2015, 1, 1, tzinfo=timezone.utc).timestamp())  # unset entries carry the year 2000
MAX_W = 100_000
MAX_WH = 2_000_000

running: dict[str, bool] = {}  # serial number -> import past its start delay
retry_at: dict[str, float] = {}  # serial number -> monotonic time of the next try after an interruption
next_gap_check: dict[str, float] = {}  # serial number -> monotonic time

_copy_lock = asyncio.Lock()

ReadLog = Callable[[int, int], Awaitable[dict[int, float]]]


def log_request(object_id: int, ts: int) -> bytes:
    """The WRITE frame that asks a log for its entries up to ts."""
    if object_id not in ALLOWED_IDS:
        raise ValueError(f"not a log id: {object_id:#x}")
    return make_frame(Command.WRITE, object_id, struct.pack(">i", int(ts)))


def log_header(data: bytes) -> int | None:
    """The timestamp an answer belongs to: the one of its request. The inverter sends log
    answers to all its open connections, so this tells our answers from those of others."""
    return struct.unpack_from(">I", data)[0] if len(data) >= 4 else None


def decode_log(data: bytes) -> dict[int, float]:
    """Answer of a log: a header timestamp, then (uint32 timestamp, float) pairs."""
    out: dict[int, float] = {}
    if len(data) < 4 or (len(data) - 4) % 8:
        return out
    latest = time.time() + 86400  # nothing from the future, and every time fits the next request (int32)
    for offset in range(4, len(data), 8):
        ts, value = struct.unpack_from(">If", data, offset)
        if MIN_TS <= ts <= latest and math.isfinite(value):
            out[ts] = value
    return out


def in_utc(read_log: ReadLog, clock: LogClock) -> ReadLog:
    """read_log for UTC times, asked and answered."""
    async def read(object_id: int, ts: int) -> dict[int, float]:
        return {clock.to_utc(t): value for t, value in (await read_log(object_id, clock.to_log(ts))).items()}
    return read


async def _read(read_log: ReadLog, object_id: int, ts: int) -> dict[int, float]:
    for attempt in range(ATTEMPTS):
        try:
            return await read_log(object_id, ts)
        except asyncio.TimeoutError:
            if attempt == ATTEMPTS - 1:
                raise
    raise AssertionError("unreachable")


async def _read_or_end(read_log: ReadLog, object_id: int, ts: int) -> dict[int, float]:
    """Like _read, but no answer at all means the log ends before ts: the inverter
    does not answer requests for times before its oldest entry. Should an answer be
    lost after all, the day stays incomplete and the next import completes it."""
    try:
        return await _read(read_log, object_id, ts)
    except asyncio.TimeoutError:
        return {}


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
    """Admin request: the import runs on the inverter's connection until it is complete."""
    hub.db.run(
        "INSERT INTO history_import (sn, requested) VALUES (?, 1) ON CONFLICT(sn) DO UPDATE SET requested = 1",
        sn,
    )


def requested(hub: Hub, sn: str) -> bool:
    row = hub.db.one("SELECT requested FROM history_import WHERE sn = ?", sn)
    return bool(row and row["requested"])


def imported(hub: Hub, sn: str, day: date) -> bool:
    """A day the import wrote, or a day before the inverter's first connection: its data can only be imported."""
    row = hub.db.one("SELECT first_seen FROM inverters WHERE sn = ?", sn)
    if row and day < datetime.fromtimestamp(row["first_seen"], config.TZ).date():
        return True
    return hub.db.one("SELECT 1 FROM history_days WHERE sn = ? AND day = ?", sn, day.isoformat()) is not None


def complete(hub: Hub, sn: str, day: date) -> bool:
    start, end = day_bounds(day)
    row = hub.db.one("SELECT COUNT(*) AS n FROM samples WHERE sn = ? AND ts >= ? AND ts < ?", sn, start, end)
    return row["n"] >= (end - start) // BUCKET_S


def has_data(hub: Hub, sn: str, day: date) -> bool:
    start, end = day_bounds(day)
    return (
        hub.db.one("SELECT 1 FROM samples WHERE sn = ? AND ts >= ? AND ts < ? LIMIT 1", sn, start, end) is not None
        or hub.db.one("SELECT 1 FROM daily WHERE sn = ? AND day = ?", sn, day.isoformat()) is not None
    )


def times_correct(hub: Hub, sn: str) -> bool:
    row = hub.db.one("SELECT utc FROM history_import WHERE sn = ?", sn)
    return bool(row and row["utc"])


def may_retry(sn: str) -> bool:
    return time.monotonic() >= retry_at.get(sn, 0)


def _from_log(row) -> bool:
    """Whether a value was filled in from the log: those are single-precision numbers without a grid
    voltage, while means ReCT recorded practically never are single-precision in every column."""
    keys = ["pv1", "pv2", "grid_in", "grid_out", "bat_in", "bat_out"]
    if not row["ext"]:
        keys.append("house")  # otherwise a sum of two values
    values = [row[k] for k in keys if row[k] is not None]
    return (row["u_max"] is None and row["pv_slave"] is None and row["house"] is not None
            and row["grid_in"] is not None and any(values)
            and all(struct.unpack("f", struct.pack("f", v))[0] == v for v in values))


async def correct_times(hub: Hub, sn: str, clock: LogClock) -> None:
    """Once per inverter: moves values from the logs, stored as if the log times were UTC, to their
    true time. Recorded values stay; a copy of the database is kept in the backup folder."""
    db = hub.db

    def wrong() -> list:
        days = {r["day"] for r in db.q("SELECT day FROM history_days WHERE sn = ?", sn)}
        return [
            r for r in db.q("SELECT * FROM samples WHERE sn = ? AND u_max IS NULL ORDER BY ts", sn)
            if datetime.fromtimestamp(r["ts"], config.TZ).date().isoformat() in days or _from_log(r)
        ]

    try:
        if wrong():
            async with _copy_lock:
                copy = config.DATA_DIR / "backup" / "before-log-times.db"
                if not copy.exists():
                    await asyncio.to_thread(backup.write, db.path, copy)
        # no await from here on: nothing else writes in between
        rows = wrong()
        first = db.one("SELECT first_seen FROM inverters WHERE sn = ?", sn)["first_seen"]
        first_day = datetime.fromtimestamp(first, config.TZ).date().isoformat()
        imported_days = {r["day"] for r in db.q("SELECT day FROM history_days WHERE sn = ?", sn)}
        touched: set[date] = set()
        kept = 0
        db.run("BEGIN")
        try:
            for r in rows:
                db.run("DELETE FROM samples WHERE sn = ? AND ts = ?", sn, r["ts"])
                touched.add(datetime.fromtimestamp(r["ts"], config.TZ).date())
            for r in rows:
                values = dict(r)
                values["ts"] = clock.to_utc(r["ts"] + BUCKET_S) - BUCKET_S
                day = datetime.fromtimestamp(values["ts"], config.TZ).date()
                if day.isoformat() not in imported_days and day.isoformat() < first_day:
                    continue  # the day has a total from the day log; a few values would replace it
                kept += db.run(
                    f"INSERT OR IGNORE INTO samples ({', '.join(values)}) VALUES ({', '.join('?' * len(values))})",
                    *values.values(),
                ).rowcount
                touched.add(day)
            for day in touched:
                start, end = day_bounds(day)
                if db.one("SELECT 1 FROM samples WHERE sn = ? AND ts >= ? AND ts < ? LIMIT 1", sn, start, end):
                    hub.update_daily(sn, day)
                else:
                    db.run("DELETE FROM daily WHERE sn = ? AND day = ?", sn, day.isoformat())
            db.run("INSERT INTO history_import (sn, utc) VALUES (?, 1) ON CONFLICT(sn) DO UPDATE SET utc = 1", sn)
            if rows and imported_days:  # the last hours before the first recorded value are free now
                db.run("UPDATE history_import SET requested = 1 WHERE sn = ? AND last_done IS NOT NULL", sn)
            db.run("COMMIT")
        except BaseException:
            db.run("ROLLBACK")
            raise
        if rows:
            log.info("%s: %d values from the inverter's log moved to their true time, %d dropped "
                     "where recorded ones exist", sn, kept, len(rows) - kept)
    except Exception:
        retry_at[sn] = time.monotonic() + RETRY_AFTER_S
        log.exception("%s: correcting the times of imported values failed; tries again in %d s", sn, RETRY_AFTER_S)


async def run(read_log: ReadLog, hub: Hub, inv: Inverter, clock: LogClock) -> None:
    """One import pass over an open connection of the inverter, if an admin asked for it."""
    sn = inv.sn
    if sn in running or not may_retry(sn) or not requested(hub, sn):
        return
    running[sn] = False
    log.info("history import for %s: starts in %d s", sn, START_DELAY_S)
    try:
        await asyncio.sleep(START_DELAY_S)
        running[sn] = True
        samples = await import_samples(in_utc(read_log, clock), hub, inv)
        days = await import_days(read_log, hub, inv, clock)
        hub.db.run("UPDATE history_import SET requested = 0, last_done = ? WHERE sn = ?", int(time.time()), sn)
        log.info("history import for %s complete: %d 5-minute values, %d days", sn, samples, days)
    except (asyncio.TimeoutError, ConnectionError, OSError) as exc:
        retry_at[sn] = time.monotonic() + RETRY_AFTER_S
        log.info("history import for %s interrupted (%s); tries again in %d s", sn, type(exc).__name__, RETRY_AFTER_S)
    except asyncio.CancelledError:
        log.info("history import for %s stopped: the connection ended; continues when the inverter reconnects", sn)
        raise
    finally:
        running.pop(sn, None)


async def import_samples(read_log: ReadLog, hub: Hub, inv: Inverter) -> int:
    """Walks back from yesterday; fills days without data and completes imported days."""
    db, sn = hub.db, inv.sn
    day = datetime.now(config.TZ).date() - timedelta(days=1)
    oldest = day - timedelta(days=config.RETENTION_DAYS - 2)
    empty = added = 0
    while day >= oldest and empty < EMPTY_DAYS_STOP:
        if imported(hub, sn, day) and not complete(hub, sn, day) or not has_data(hub, sn, day):
            start, end = day_bounds(day)
            logs = await read_day(read_log, inv, start, end)
            if logs.get("pv1"):
                empty = 0
                count = store_samples(hub, inv, logs, start, end)
                added += count
                db.run("UPDATE history_import SET samples = samples + ? WHERE sn = ?", count, sn)
                log.info("history import for %s: %s, %d 5-minute values", sn, day, count)
            else:
                empty += 1
                log.info("history import for %s: %s, no entries in the log", sn, day)
        day -= timedelta(days=1)
    return added


async def read_day(read_log: ReadLog, inv: Inverter, start: int, end: int) -> dict[str, dict[int, float]]:
    """All 5-minute entries of the logs for the buckets in [start, end)."""
    logs: dict[str, dict[int, float]] = {}
    for key, name in MINUTE_LOGS.items():
        if key in ("battery", "soc") and not inv.has_battery:
            continue
        entries: dict[int, float] = {}
        until = end
        for _ in range(MAX_PAGES):
            page = await _read_or_end(read_log, LOG_IDS[name], until)
            await asyncio.sleep(REQUEST_PAUSE_S)
            entries.update(page)
            if not page or min(page) <= start:
                break
            until = min(page) - 1  # the next answer ends just before this one
        logs[key] = {ts: v for ts, v in entries.items() if start < ts <= end}
        if key == "pv1" and not logs[key]:
            break  # nothing logged on this day
    return logs


def store_samples(hub: Hub, inv: Inverter, logs: dict[str, dict[int, float]], start: int, end: int,
                  mark: bool = True) -> int:
    """Writes the values in one transaction; existing values stay. mark: the local day of start
    counts as imported (not for filled gaps: such a day stays a recorded one)."""
    db, sn = hub.db, inv.sn
    added = 0
    days: set[date] = set()
    db.run("BEGIN")
    try:
        for ts in sorted(logs["pv1"]):
            bucket = ts - BUCKET_S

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
        if mark:
            day = datetime.fromtimestamp(start, config.TZ).date()
            db.run("INSERT OR IGNORE INTO history_days (sn, day) VALUES (?, ?)", sn, day.isoformat())
        db.run("COMMIT")
    except BaseException:
        db.run("ROLLBACK")
        raise
    for day in sorted(days):
        hub.update_daily(sn, day)
    return added


def missing_buckets(hub: Hub, inv: Inverter, now: float | None = None) -> list[int]:
    """5-minute buckets without a value since the inverter was registered, at most GAP_DAYS back,
    leaving out those asked for GAP_TRIES times. The running and the previous bucket may still be open."""
    row = hub.db.one("SELECT first_seen FROM inverters WHERE sn = ?", inv.sn)
    if row is None:
        return []
    now = time.time() if now is None else now
    start = max(int(row["first_seen"]), int(now - min(GAP_DAYS, config.RETENTION_DAYS - 1) * 86400))
    start = -(-start // BUCKET_S) * BUCKET_S  # first whole bucket
    end = (int(now) // BUCKET_S - 1) * BUCKET_S
    have = {r["ts"] for r in hub.db.q("SELECT ts FROM samples WHERE sn = ? AND ts >= ? AND ts < ?", inv.sn, start, end)}
    hub.db.run("DELETE FROM gap_tries WHERE sn = ? AND ts < ?", inv.sn, start)
    done = {r["ts"] for r in hub.db.q("SELECT ts FROM gap_tries WHERE sn = ? AND tries >= ?", inv.sn, GAP_TRIES)}
    return [b for b in range(start, end, BUCKET_S) if b not in have and b not in done]


def gaps_due(hub: Hub, inv: Inverter) -> bool:
    """Whether a registered inverter has gaps to fill; checks at most every GAP_CHECK_S."""
    if not inv.registered or inv.sn in running or time.monotonic() < next_gap_check.get(inv.sn, 0):
        return False
    next_gap_check[inv.sn] = time.monotonic() + GAP_CHECK_S
    return bool(missing_buckets(hub, inv))


def count_tries(hub: Hub, sn: str, first: int, last: int) -> None:
    """Counts one try for the buckets first..last that still have no value."""
    db = hub.db
    have = {r["ts"] for r in db.q("SELECT ts FROM samples WHERE sn = ? AND ts >= ? AND ts <= ?", sn, first, last)}
    db.run("BEGIN")
    try:
        for bucket in range(first, last + BUCKET_S, BUCKET_S):
            if bucket not in have:
                db.run("INSERT INTO gap_tries (sn, ts, tries) VALUES (?, ?, 1) "
                       "ON CONFLICT(sn, ts) DO UPDATE SET tries = tries + 1", sn, bucket)
        db.run("COMMIT")
    except BaseException:
        db.run("ROLLBACK")
        raise


def _runs(buckets: list[int]) -> list[tuple[int, int]]:
    """Consecutive buckets as (first, last), split at UTC midnight: read_day reads at most about a day."""
    out: list[tuple[int, int]] = []
    for b in buckets:
        if out and b == out[-1][1] + BUCKET_S and (b + BUCKET_S - 1) // 86400 == (out[-1][1] + BUCKET_S - 1) // 86400:
            out[-1] = (out[-1][0], b)
        else:
            out.append((b, b))
    return out


async def fill_gaps(read_log: ReadLog, hub: Hub, inv: Inverter) -> int:
    """Fills missing 5-minute values of the last GAP_DAYS days from the inverter's log."""
    sn = inv.sn
    try:
        await asyncio.sleep(START_DELAY_S)
        added = 0
        for first, last in _runs(missing_buckets(hub, inv)):
            # an entry at T is the mean of (T - 300, T], so it belongs to bucket T - 300
            logs = await read_day(read_log, inv, first, last + BUCKET_S)
            if logs.get("pv1"):
                added += store_samples(hub, inv, logs, first, last + BUCKET_S, mark=False)
            count_tries(hub, sn, first, last)
        if added:
            log.info("%s: %d missing 5-minute values filled from the inverter's log", sn, added)
        return added
    except (asyncio.TimeoutError, ConnectionError, OSError) as exc:
        next_gap_check.pop(sn, None)  # the connection ended: the next one checks right away
        log.info("%s: filling gaps interrupted (%s); tries again later", sn, type(exc).__name__)
        return 0


async def import_days(read_log: ReadLog, hub: Hub, inv: Inverter, clock: LogClock) -> int:
    """Adds day totals for past days without any data; these are days of the inverter's clock, so
    read_log is the plain one: their dates need no conversion."""
    db, sn = hub.db, inv.sn
    totals: dict[date, dict[str, float]] = {}
    for key, name in DAY_LOGS.items():
        log.info("history import for %s: reading %s", sn, name)
        ts = clock.to_log(int(time.time()))
        for _ in range(MAX_DAY_REQUESTS):
            entries = await _read_or_end(read_log, LOG_IDS[name], ts)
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
            if day >= today or not any(t.get(k) for k in ("pv1", "load", "grid_in")) or has_data(hub, sn, day):
                continue  # running day, before the inverter was installed, or recorded by ReCT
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
