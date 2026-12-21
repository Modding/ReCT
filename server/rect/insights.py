"""Views beyond the energy history: forecast, expected yield, battery health,
monitoring of the PV side and the grid, and the checks behind their warnings.

All figures come from tables ReCT keeps anyway (samples, daily, daily_stats) and
from the weather data of plant.py. Nothing here talks to the inverter.
"""

import statistics
import time
from datetime import date, datetime, timedelta

from . import config, plant
from .db import Database
from .live import BUCKET_S, U_HIGH_V, day_bounds

HOURS = BUCKET_S / 3600
SURPLUS_MIN_W = 1000  # a window worth using: at least 1 kW above the usual consumption
TYPICAL_DAYS = 14  # usual consumption per hour from these days
MONITOR_DAYS = 90
ISO_WARN_SHARE = 0.5  # insulation below half of its usual value
STRING_WARN_SHARE = 0.7  # a string below 70 % of its usual share of the PV
STRING_MIN_DAY_WH = 1000  # skip dark days
REFERENCE_DAYS = 30


def _today() -> date:
    return datetime.now(config.TZ).date()


def _local_hour(ts: int) -> int:
    return datetime.fromtimestamp(ts, config.TZ).hour


# -- forecast -------------------------------------------------------------------


def typical_load(db: Database, sn: str) -> dict[int, float]:
    """Mean house consumption per local hour over the last days, W."""
    start = day_bounds(_today() - timedelta(days=TYPICAL_DAYS))[0]
    sums: dict[int, list[float]] = {}
    for row in db.q("SELECT ts, house FROM samples WHERE sn = ? AND ts >= ? AND house IS NOT NULL", sn, start):
        sums.setdefault(_local_hour(row["ts"]), []).append(row["house"])
    return {hour: sum(v) / len(v) for hour, v in sums.items()}


def surplus_windows(hours: list[dict]) -> list[dict]:
    """Stretches of hours with at least SURPLUS_MIN_W above the usual consumption, best first."""
    windows, current = [], []
    for hour in hours + [None]:
        if hour is not None and hour["surplus"] is not None and hour["surplus"] >= SURPLUS_MIN_W:
            current.append(hour)
            continue
        if current:
            windows.append({
                "start": current[0]["ts"],
                "end": current[-1]["ts"] + 3600,
                "mean_w": sum(h["surplus"] for h in current) / len(current),
                "wh": sum(h["surplus"] for h in current),
            })
            current = []
    return sorted(windows, key=lambda w: -w["wh"])[:3]


def forecast_view(db: Database, sn: str) -> dict:
    setup = plant.get_setup(db, sn)
    today = _today()
    load = typical_load(db, sn)
    days = []
    for day in (today, today + timedelta(days=1)):
        start, end = day_bounds(day)
        expected = {r["ts"]: r["watts"] for r in db.q("SELECT ts, watts FROM forecast WHERE sn = ? AND ts >= ? AND ts < ?", sn, start, end)}
        actual: dict[int, list[float]] = {}
        for row in db.q(
            "SELECT ts, COALESCE(pv1, 0) + COALESCE(pv2, 0) + COALESCE(pv_slave, 0) AS pv FROM samples "
            "WHERE sn = ? AND ts >= ? AND ts < ?", sn, start, end,
        ):
            actual.setdefault(row["ts"] // 3600 * 3600, []).append(row["pv"])
        hours = []
        for ts in range(start, end, 3600):
            exp = expected.get(ts)
            usual = load.get(_local_hour(ts))
            hours.append({
                "ts": ts,
                "expected_w": exp,
                "actual_w": sum(actual[ts]) / len(actual[ts]) if ts in actual else None,
                "load_w": usual,
                "surplus": None if exp is None or usual is None else exp - usual,
            })
        days.append({
            "day": day.isoformat(),
            "expected_wh": sum(h["expected_w"] for h in hours if h["expected_w"] is not None) if expected else None,
            "actual_wh": sum(h["actual_w"] for h in hours if h["actual_w"] is not None) if actual else None,
            "hours": hours,
            "windows": surplus_windows([h for h in hours if h["ts"] + 3600 > time.time()]),
        })
    return {"setup": setup, "days": days, "accuracy": accuracy(db, sn)}


def accuracy(db: Database, sn: str) -> dict | None:
    """Forecast against actual generation over the last full days with both."""
    ratios = []
    for back in range(1, 15):
        day = _today() - timedelta(days=back)
        start, end = day_bounds(day)
        exp = db.one("SELECT SUM(watts) AS wh, COUNT(*) AS n FROM forecast WHERE sn = ? AND ts >= ? AND ts < ?", sn, start, end)
        act = db.one("SELECT pv_wh FROM daily WHERE sn = ? AND day = ?", sn, day.isoformat())
        if exp["n"] >= 20 and exp["wh"] and exp["wh"] > 500 and act and act["pv_wh"]:
            ratios.append(act["pv_wh"] / exp["wh"])
    if not ratios:
        return None
    return {"days": len(ratios), "ratio": statistics.median(ratios)}


def target_view(db: Database, sn: str, year: int) -> dict:
    """Expected (PVGIS) against actual generation per month of a year."""
    expected = {r["month"]: r["kwh"] for r in db.q("SELECT month, kwh FROM pvgis WHERE sn = ?", sn)}
    actual: dict[int, float] = {}
    for row in db.q("SELECT day, pv_wh FROM daily WHERE sn = ? AND day >= ? AND day <= ?", sn, f"{year}-01-01", f"{year}-12-31"):
        month = int(row["day"][5:7])
        actual[month] = actual.get(month, 0.0) + (row["pv_wh"] or 0.0) / 1000
    today = _today()
    months = []
    for month in range(1, 13):
        first = date(year, month, 1)
        if first > today:
            break
        months.append({"month": month, "expected_kwh": expected.get(month), "actual_kwh": actual.get(month),
                       "running": first.year == today.year and month == today.month})
    done = [m for m in months if not m["running"] and m["expected_kwh"] and m["actual_kwh"] is not None]
    return {
        "year": year,
        "months": months,
        "expected_year_kwh": sum(expected.values()) if len(expected) == 12 else None,
        "ratio": sum(m["actual_kwh"] for m in done) / sum(m["expected_kwh"] for m in done) if done else None,
        "has_setup": plant.get_setup(db, sn) is not None,
    }


# -- battery --------------------------------------------------------------------


def battery_view(db: Database, sn: str, inv) -> dict:
    rows = [dict(r) for r in db.q(
        "SELECT day, soh, cycles, capacity_ah, charged_ah, discharged_ah, bat_temp_min, bat_temp_max, calib_ts "
        "FROM daily_stats WHERE sn = ? AND (soh IS NOT NULL OR cycles IS NOT NULL) ORDER BY day", sn,
    )]
    current = {}
    if inv is not None and inv.has_battery:
        for key, name in (("soh", "battery.soh"), ("cycles", "battery.cycles"), ("capacity_ah", "battery.ah_capacity"),
                          ("temperature", "battery.temperature"), ("calib_ts", "power_mng.bat_next_calib_date"),
                          ("stored_wh", "battery.stored_energy"), ("used_wh", "battery.used_energy")):
            current[key] = inv.num(name, fresh=False)
    last = rows[-1] if rows else {}
    for key in ("soh", "cycles", "capacity_ah", "calib_ts"):  # no live value: the latest of the days
        if current.get(key) is None and last.get(key) is not None:
            current[key] = last[key]
    trend = None
    points = [(date.fromisoformat(r["day"]).toordinal(), r["soh"]) for r in rows if r["soh"]]
    if len(points) >= 2 and points[-1][0] - points[0][0] >= 60:
        trend = statistics.linear_regression([p[0] for p in points], [p[1] for p in points]).slope * 365
    cycles = [(r["day"], r["cycles"]) for r in rows if r["cycles"] is not None]
    per_month: dict[str, float] = {}
    for (d0, c0), (d1, c1) in zip(cycles, cycles[1:]):
        if c1 >= c0:
            per_month[d1[:7]] = per_month.get(d1[:7], 0.0) + (c1 - c0)
    return {"current": current, "days": rows[-400:], "soh_per_year": trend, "cycles_per_month": per_month}


# -- monitoring -----------------------------------------------------------------


def string_days(db: Database, sn: str, first: date, last: date) -> list[dict]:
    """PV energy of the two inputs of the master per day."""
    start, end = day_bounds(first)[0], day_bounds(last)[1]
    days: dict[str, list[float]] = {}
    for row in db.q("SELECT ts, pv1, pv2 FROM samples WHERE sn = ? AND ts >= ? AND ts < ?", sn, start, end):
        key = datetime.fromtimestamp(row["ts"], config.TZ).date().isoformat()
        entry = days.setdefault(key, [0.0, 0.0])
        entry[0] += (row["pv1"] or 0.0) * HOURS
        entry[1] += (row["pv2"] or 0.0) * HOURS
    return [{"day": d, "pv1_wh": v[0], "pv2_wh": v[1]} for d, v in sorted(days.items())]


def _share(day: dict) -> float | None:
    total = day["pv1_wh"] + day["pv2_wh"]
    return day["pv2_wh"] / total if total >= STRING_MIN_DAY_WH else None


def lost_energy(db: Database, sn: str, first: date, last: date) -> dict[str, float]:
    """Estimated PV energy lost per day while export was at the limit or the voltage was high:
    the forecast power (with the weather of that hour) minus the actual generation."""
    start, end = day_bounds(first)[0], day_bounds(last)[1]
    limits = {r["day"]: r["limit_w"] for r in db.q("SELECT day, limit_w FROM daily_stats WHERE sn = ? AND day >= ? AND day <= ?",
                                                   sn, first.isoformat(), last.isoformat())}
    expected = {r["ts"]: r["watts"] for r in db.q("SELECT ts, watts FROM forecast WHERE sn = ? AND ts >= ? AND ts < ?", sn, start, end)}
    if not expected:
        return {}
    lost: dict[str, float] = {}
    for row in db.q(
        "SELECT ts, COALESCE(pv1, 0) + COALESCE(pv2, 0) + COALESCE(pv_slave, 0) AS pv, grid_out, u_max "
        "FROM samples WHERE sn = ? AND ts >= ? AND ts < ?", sn, start, end,
    ):
        day = datetime.fromtimestamp(row["ts"], config.TZ).date().isoformat()
        limit = limits.get(day)
        limited = (limit and (row["grid_out"] or 0) >= 0.97 * limit) or (row["u_max"] or 0) >= U_HIGH_V
        exp = expected.get(row["ts"] // 3600 * 3600)
        if limited and exp is not None and exp > row["pv"]:
            lost[day] = lost.get(day, 0.0) + (exp - row["pv"]) * HOURS
    return lost


def monitoring_view(db: Database, sn: str) -> dict:
    last = _today()
    first = last - timedelta(days=MONITOR_DAYS)
    stats = [dict(r) for r in db.q(
        "SELECT day, riso_min, r_min, u_max, u_high_s, limit_w, limit_s FROM daily_stats "
        "WHERE sn = ? AND day >= ? ORDER BY day", sn, first.isoformat(),
    )]
    strings = string_days(db, sn, first, last)
    two_strings = sum(1 for d in strings if d["pv2_wh"] > STRING_MIN_DAY_WH / 10) > len(strings) / 2
    lost = lost_energy(db, sn, first, last)
    for row in stats:
        row["lost_wh"] = lost.get(row["day"])
    return {
        "days": stats,
        "strings": [{**d, "share": _share(d)} for d in strings] if two_strings else [],
        "has_forecast": db.one("SELECT 1 FROM forecast WHERE sn = ? LIMIT 1", sn) is not None,
        "u_high_v": U_HIGH_V,
    }


# -- warnings (checked once a day for the day before) ---------------------------


def iso_warning(db: Database, sn: str, day: date) -> dict | None:
    row = db.one("SELECT riso_min, r_min FROM daily_stats WHERE sn = ? AND day = ?", sn, day.isoformat())
    if row is None or not row["riso_min"]:
        return None
    before = [r["riso_min"] for r in db.q(
        "SELECT riso_min FROM daily_stats WHERE sn = ? AND day < ? AND day >= ? AND riso_min > 0",
        sn, day.isoformat(), (day - timedelta(days=REFERENCE_DAYS)).isoformat(),
    )]
    usual = statistics.median(before) if len(before) >= 7 else None
    floor = 2 * row["r_min"] if row["r_min"] else 0
    if row["riso_min"] < floor or (usual and row["riso_min"] < ISO_WARN_SHARE * usual):
        return {"riso": row["riso_min"], "usual": usual, "r_min": row["r_min"]}
    return None


def string_warning(db: Database, sn: str, day: date) -> dict | None:
    days = string_days(db, sn, day - timedelta(days=REFERENCE_DAYS), day)
    if not days or days[-1]["day"] != day.isoformat():
        return None
    shares = [s for s in (_share(d) for d in days[:-1]) if s is not None and 0 < s < 1]
    share = _share(days[-1])
    if len(shares) < 7 or share is None:
        return None
    usual = statistics.median(shares)
    if share < STRING_WARN_SHARE * usual:
        return {"string": 2, "share": share, "usual": usual}
    if (1 - share) < STRING_WARN_SHARE * (1 - usual):
        return {"string": 1, "share": 1 - share, "usual": 1 - usual}
    return None


# -- reports --------------------------------------------------------------------


def _period_days(period: str) -> tuple[date, date]:
    if len(period) == 4:
        year = int(period)
        return date(year, 1, 1), date(year, 12, 31)
    year, month = map(int, period.split("-"))
    nxt = date(year + 1, 1, 1) if month == 12 else date(year, month + 1, 1)
    return date(year, month, 1), nxt - timedelta(days=1)


def _previous_year(period: str) -> str:
    return str(int(period[:4]) - 1) + period[4:]


def _totals(db: Database, sn: str, first: date, last: date) -> dict | None:
    row = db.one(
        "SELECT COUNT(*) AS days, SUM(pv_wh) AS pv_wh, SUM(ext_wh) AS ext_wh, SUM(house_wh) AS house_wh, "
        "SUM(import_wh) AS import_wh, SUM(export_wh) AS export_wh, SUM(charge_wh) AS charge_wh, "
        "SUM(discharge_wh) AS discharge_wh FROM daily WHERE sn = ? AND day >= ? AND day <= ?",
        sn, first.isoformat(), last.isoformat(),
    )
    if not row["days"]:
        return None
    out = {k: row[k] or 0.0 for k in row.keys()}
    out["days"] = row["days"]
    house, gen = out["house_wh"], out["pv_wh"] + out["ext_wh"]
    out["autarky"] = max(0.0, 1 - out["import_wh"] / house) if house > 0 else None
    out["self_consumption"] = min(max((gen - out["export_wh"]) / gen, 0.0), 1.0) if gen > 0 else None
    return out


def report(db: Database, sn: str, period: str) -> dict:
    """Figures of a month (YYYY-MM) or a year (YYYY), with the same period a year before
    and the expected yield."""
    first, last = _period_days(period)
    totals = _totals(db, sn, first, last)
    before = _totals(db, sn, *_period_days(_previous_year(period)))
    best = db.one(
        "SELECT day, pv_wh FROM daily WHERE sn = ? AND day >= ? AND day <= ? ORDER BY pv_wh DESC LIMIT 1",
        sn, first.isoformat(), last.isoformat(),
    )
    months = range(first.month, last.month + 1)
    pvgis = {r["month"]: r["kwh"] for r in db.q("SELECT month, kwh FROM pvgis WHERE sn = ?", sn)}
    expected = sum(pvgis[m] for m in months) if all(m in pvgis for m in months) else None
    stats = db.one(
        "SELECT MAX(cycles) - MIN(cycles) AS cycles, MIN(soh) AS soh, MAX(u_max) AS u_max, SUM(u_high_s) AS u_high_s, "
        "SUM(limit_s) AS limit_s, MIN(riso_min) AS riso_min FROM daily_stats WHERE sn = ? AND day >= ? AND day <= ?",
        sn, first.isoformat(), last.isoformat(),
    )
    lost = lost_energy(db, sn, first, last)
    return {
        "period": period,
        "first": first.isoformat(),
        "last": last.isoformat(),
        "totals": totals,
        "previous": before,
        "best_day": dict(best) if best and best["pv_wh"] else None,
        "expected_kwh": expected,
        "battery": {"cycles": stats["cycles"], "soh": stats["soh"]},
        "grid": {"u_max": stats["u_max"], "u_high_s": stats["u_high_s"] or 0, "limit_s": stats["limit_s"] or 0,
                 "lost_wh": sum(lost.values()) if lost else None},
        "riso_min": stats["riso_min"],
    }
