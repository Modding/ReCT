"""Adds the history of a slave, read by tools/slave_history.py, to its master's data.

The master forwards only small log answers from its slaves (about 1 KB), and an
answer always starts at midnight, so the slaves' logs cannot be read over
the portal connection. The tool reads them directly from the slave in the home
network; an admin uploads its file here.

Only days the history import wrote are changed (see history.imported): on days
ReCT recorded, the slaves' power is in the data already. Each slave is added
once per day (slave_history_days), so uploading a file again changes nothing.
  5-minute values: the slave's PV power is added to pv_slave, its battery power
    to bat_in/bat_out, its SOC averaged with the SOC of the devices before it.
  Day totals: on days that only have day totals (older than the 5-minute log),
    the slave's PV energy is added to pv_wh.
House consumption needs no change: the master's S0 value covers the slaves.
"""

import asyncio
import math
from datetime import date, datetime, timezone

from . import config
from .history import MAX_W, MAX_WH, imported
from .live import BUCKET_S, CLOCK_STEP_S, SN_RE, Hub, LogClock, day_bounds, negative_part, positive

FORMAT = "rect-slave-history"
VERSION = 2  # 1 had no clock, so its times cannot be converted
MINUTE_KEYS = ("pv1", "pv2", "battery", "soc")
DAY_KEYS = ("pv1", "pv2")
MAX_VALUES = 400 * 288  # per series: more than the inverter's 5-minute log holds
MAX_DAYS = 4000
MIN_TS = int(datetime(2015, 1, 1, tzinfo=timezone.utc).timestamp())


class InvalidFile(ValueError):
    pass


class OutdatedFile(InvalidFile):
    pass


def _clock(data) -> LogClock:
    """The slave's clock when the tool read its logs: {"time": its time, "at": UTC, "dst": bool}."""
    if not isinstance(data, dict):
        raise InvalidFile("clock")
    clock_time, at, dst = data.get("time"), data.get("at"), data.get("dst")
    if any(isinstance(v, bool) or not isinstance(v, int) or not MIN_TS <= v < 2**32 for v in (clock_time, at)) or not isinstance(dst, bool):
        raise InvalidFile("clock")
    clock = LogClock(round((clock_time - at) / CLOCK_STEP_S) * CLOCK_STEP_S, at, dst)
    if not clock.plausible:
        raise InvalidFile("clock")
    return clock


def _number(value, limit: float) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise InvalidFile("value")
    return float(value) if abs(value) <= limit else None


def parse(data: dict) -> tuple[str, dict[str, dict[int, float]], dict[str, dict[date, float]]]:
    """Checks a file of the tool; returns the slave's serial number, its 5-minute
    values (series -> end of the 5 minutes -> value) and day totals (series -> day -> Wh)."""
    if not isinstance(data, dict) or data.get("format") != FORMAT:
        raise InvalidFile("format")
    if data.get("version") == 1:
        raise OutdatedFile("version")
    if data.get("version") != VERSION:
        raise InvalidFile("format")
    clock = _clock(data.get("clock"))
    sn = data.get("sn")
    if not isinstance(sn, str) or not SN_RE.match(sn):
        raise InvalidFile("sn")
    minutes_in, days_in = data.get("minutes"), data.get("days")
    if not isinstance(minutes_in, dict) or not isinstance(days_in, dict):
        raise InvalidFile("structure")
    start, step = minutes_in.get("start"), minutes_in.get("step")
    minutes: dict[str, dict[int, float]] = {}
    if any(isinstance(minutes_in.get(k), list) and minutes_in[k] for k in MINUTE_KEYS):
        if step != BUCKET_S or isinstance(start, bool) or not isinstance(start, int) or not MIN_TS <= start < 2**32 or start % BUCKET_S:
            raise InvalidFile("start")
    for key in MINUTE_KEYS:
        values = minutes_in.get(key, [])
        if not isinstance(values, list) or len(values) > MAX_VALUES:
            raise InvalidFile(key)
        limit = 1.0 if key == "soc" else MAX_W
        series = {}
        for index, value in enumerate(values):
            value = _number(value, limit)
            if value is not None:
                series[clock.to_utc(start + index * BUCKET_S)] = value
        minutes[key] = series
    days: dict[str, dict[date, float]] = {}
    for key in DAY_KEYS:
        values = days_in.get(key, {})
        if not isinstance(values, dict) or len(values) > MAX_DAYS:
            raise InvalidFile(key)
        series = {}
        for day, value in values.items():
            try:
                parsed = date.fromisoformat(day)
            except (TypeError, ValueError):
                raise InvalidFile("day") from None
            value = _number(value, MAX_WH)
            if value is not None:
                series[parsed] = value
        days[key] = series
    return sn, minutes, days


def _done(hub: Hub, sn: str, slave: str, day: date) -> bool:
    return hub.db.one(
        "SELECT 1 FROM slave_history_days WHERE sn = ? AND slave_sn = ? AND day = ?", sn, slave, day.isoformat()
    ) is not None


def _mergeable(hub: Hub, sn: str, slave: str, day: date, today: date) -> bool:
    return day < today and imported(hub, sn, day) and not _done(hub, sn, slave, day)


async def merge(hub: Hub, sn: str, slave: str, minutes: dict[str, dict[int, float]],
                days: dict[str, dict[date, float]]) -> dict:
    """Adds the slave's values to the master `sn`; one transaction per day."""
    db = hub.db
    today = datetime.now(config.TZ).date()
    result = {"samples": 0, "days": 0, "day_totals": 0}

    by_day: dict[date, list[int]] = {}
    for ts in set().union(*(minutes[k] for k in MINUTE_KEYS)):
        by_day.setdefault(datetime.fromtimestamp(ts - BUCKET_S, config.TZ).date(), []).append(ts)
    for day, stamps in sorted(by_day.items()):
        if not _mergeable(hub, sn, slave, day, today):
            continue
        # devices whose SOC is in the rows already: the master and the slaves added before
        devices = 1 + db.one("SELECT COUNT(*) AS n FROM slave_history_days WHERE sn = ? AND day = ?",
                             sn, day.isoformat())["n"]
        added = 0
        db.run("BEGIN")
        try:
            for ts in sorted(stamps):
                pvs = [positive(minutes[k].get(ts)) for k in ("pv1", "pv2")]
                pvs = [v for v in pvs if v is not None]
                battery, soc = minutes["battery"].get(ts), minutes["soc"].get(ts)
                soc = None if soc is None or not 0 <= soc <= 1 else soc * 100
                cur = db.run(
                    """UPDATE samples SET
                         pv_slave = CASE WHEN ? IS NULL THEN pv_slave ELSE COALESCE(pv_slave, 0) + ? END,
                         bat_in   = CASE WHEN ? IS NULL THEN bat_in   ELSE COALESCE(bat_in, 0) + ? END,
                         bat_out  = CASE WHEN ? IS NULL THEN bat_out  ELSE COALESCE(bat_out, 0) + ? END,
                         soc      = CASE WHEN ? IS NULL THEN soc WHEN soc IS NULL THEN ? ELSE (soc * ? + ?) / (? + 1) END
                       WHERE sn = ? AND ts = ?""",
                    *(2 * [sum(pvs) if pvs else None]),
                    *(2 * [negative_part(battery)]),
                    *(2 * [positive(battery)]),
                    soc, soc, devices, soc, devices,
                    sn, ts - BUCKET_S,
                )
                added += cur.rowcount
            db.run("INSERT INTO slave_history_days (sn, slave_sn, day) VALUES (?, ?, ?)", sn, slave, day.isoformat())
            db.run("COMMIT")
        except BaseException:
            db.run("ROLLBACK")
            raise
        if added:
            hub.update_daily(sn, day)
            result["samples"] += added
            result["days"] += 1
        await asyncio.sleep(0)  # keep the server responsive

    totals: dict[date, list[float]] = {}
    for key in DAY_KEYS:
        for day, value in days[key].items():
            totals.setdefault(day, []).append(positive(value) or 0.0)
    db.run("BEGIN")
    try:
        for day, values in sorted(totals.items()):
            if not _mergeable(hub, sn, slave, day, today):
                continue
            start, end = day_bounds(day)
            if db.one("SELECT 1 FROM samples WHERE sn = ? AND ts >= ? AND ts < ? LIMIT 1", sn, start, end):
                continue  # a day with 5-minute values: the part above added the slave
            cur = db.run("UPDATE daily SET pv_wh = COALESCE(pv_wh, 0) + ? WHERE sn = ? AND day = ?",
                         sum(values), sn, day.isoformat())
            if cur.rowcount:
                db.run("INSERT INTO slave_history_days (sn, slave_sn, day) VALUES (?, ?, ?)", sn, slave, day.isoformat())
                result["day_totals"] += 1
        db.run("COMMIT")
    except BaseException:
        db.run("ROLLBACK")
        raise
    return result
