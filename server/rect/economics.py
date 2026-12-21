"""Economics of a system: electricity prices and what they mean in money.

Prices are in ct/kWh, amounts in euro. A tariff is valid from its day until the next
tariff of the same direction (import = buying from the grid, export = feed-in).

Kinds of tariff:
  fixed    one price
  tou      time windows in local time with their own price; `price` applies outside
  dynamic  a price per interval from the prices table: market prices fetched from
           aWATTar (awattar-de, awattar-at) or prices uploaded as CSV (csv:<sn>);
           final price = (price + surcharge) * (1 + vat / 100)

Each day is calculated from its 5-minute samples. Days whose samples have expired
(RETENTION_DAYS) use the day totals and the mean price of that day; they are marked
as estimated.
  cost      grid import × import price
  revenue   feed-in × export price
  savings   self-consumed energy (house consumption − grid import) × import price
"""

import asyncio
import bisect
import json
import logging
import re
import sqlite3
import statistics
import time
from datetime import date, datetime, timedelta
from pathlib import Path

import aiohttp

from . import config
from .db import Database
from .live import BUCKET_S, day_bounds

log = logging.getLogger("rect.economics")

DIRECTIONS = ("import", "export")
KINDS = ("fixed", "tou", "dynamic")
SOURCES = ("csv", "awattar-de", "awattar-at")
MARKET_URLS = {
    "awattar-de": "https://api.awattar.de/v1/marketdata",
    "awattar-at": "https://api.awattar.at/v1/marketdata",
}
MAX_WINDOWS = 6
MAX_PRICE = 1000.0  # ct/kWh; anything above is a typo
MAX_CSV_ROWS = 50_000
MAX_CSV_PRICES = 250_000  # uploaded prices per system: 7 years of 15-minute prices
MIN_GAP_S = 300  # between two updates, however often settings are saved
MARKET_REFRESH_S = 3 * 3600
MARKET_CHUNK_DAYS = 31
MARKET_MAX_CHUNKS = 13  # per run: one year of backfill, well within the aWATTar fair use
MARKET_BACKFILL_DAYS = 366
TIME_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")


class Invalid(ValueError):
    """Invalid input; the message is an error code of the web app (errors.<code>)."""


# -- tariffs ----------------------------------------------------------------------


def _number(value, low: float, high: float, code: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not low <= value <= high:
        raise Invalid(code)
    return float(value)


def _minutes(text: str) -> int:
    match = TIME_RE.match(text) if isinstance(text, str) else None
    if not match:
        raise Invalid("tariff_window_invalid")
    return int(match[1]) * 60 + int(match[2])


def check_tariff(data: dict) -> dict:
    """Validates a tariff from the web app; raises Invalid with an error code."""
    direction, kind = data.get("direction"), data.get("kind")
    if direction not in DIRECTIONS or kind not in KINDS:
        raise Invalid("invalid_request")
    try:
        valid_from = date.fromisoformat(data.get("valid_from", "")).isoformat()
    except (TypeError, ValueError):
        raise Invalid("tariff_date_invalid") from None
    tariff = {
        "direction": direction, "valid_from": valid_from, "kind": kind,
        "price": None, "windows": [], "source": "", "surcharge": 0.0, "vat": 0.0,
    }
    if kind in ("fixed", "tou"):
        tariff["price"] = _number(data.get("price"), 0, MAX_PRICE, "tariff_price_invalid")
    if kind == "tou":
        windows = data.get("windows")
        if not isinstance(windows, list) or not 1 <= len(windows) <= MAX_WINDOWS:
            raise Invalid("tariff_window_invalid")
        for window in windows:
            if not isinstance(window, dict) or _minutes(window.get("from")) == _minutes(window.get("to")):
                raise Invalid("tariff_window_invalid")
            tariff["windows"].append({
                "from": window["from"], "to": window["to"],
                "price": _number(window.get("price"), 0, MAX_PRICE, "tariff_price_invalid"),
            })
    if kind == "dynamic":
        if data.get("source") not in SOURCES:
            raise Invalid("invalid_request")
        tariff["source"] = data["source"]
        tariff["surcharge"] = _number(data.get("surcharge", 0), -MAX_PRICE, MAX_PRICE, "tariff_price_invalid")
        tariff["vat"] = _number(data.get("vat", 0), 0, 100, "tariff_vat_invalid")
    return tariff


def save_tariff(db: Database, sn: str, tariff: dict) -> None:
    """Adds a tariff; one with the same direction and start day is replaced."""
    db.run(
        """INSERT INTO tariffs (sn, direction, valid_from, kind, price, windows, source, surcharge, vat)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(sn, direction, valid_from) DO UPDATE SET kind = excluded.kind, price = excluded.price,
             windows = excluded.windows, source = excluded.source, surcharge = excluded.surcharge, vat = excluded.vat""",
        sn, tariff["direction"], tariff["valid_from"], tariff["kind"], tariff["price"],
        json.dumps(tariff["windows"]), tariff["source"], tariff["surcharge"], tariff["vat"],
    )


def tariffs(db: Database | sqlite3.Connection, sn: str) -> list[dict]:
    rows = db.execute(
        "SELECT * FROM tariffs WHERE sn = ? ORDER BY direction, valid_from", (sn,)
    ).fetchall() if isinstance(db, sqlite3.Connection) else db.q(
        "SELECT * FROM tariffs WHERE sn = ? ORDER BY direction, valid_from", sn
    )
    return [{**dict(r), "windows": json.loads(r["windows"])} for r in rows]


def price_source(tariff: dict, sn: str) -> str:
    return f"csv:{sn}" if tariff["source"] == "csv" else tariff["source"]


# -- uploaded prices ----------------------------------------------------------------


def _parse_time(text: str) -> int:
    moment = datetime.fromisoformat(text.strip().replace(" ", "T", 1))
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=config.TZ)
    return int(moment.timestamp())


def parse_csv(text: str) -> list[tuple[int, int, float]]:
    """Rows "time;price" (or "time,price" with a decimal point), price in ct/kWh, time in
    ISO 8601 (local time when it has no offset). A header line is skipped. Each price
    lasts until the next row; the last one as long as the most common interval."""
    points: dict[int, float] = {}
    for number, line in enumerate(text.splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = re.split(r"[;\t]", line) if (";" in line or "\t" in line) else line.split(",")
        try:
            if len(parts) < 2:
                raise ValueError
            ts = _parse_time(parts[0].strip().strip('"'))
            price = float(parts[1].strip().strip('"').replace(",", "."))
        except ValueError:
            if not points and number == 1:
                continue  # header
            raise Invalid("prices_csv_invalid") from None
        if not -MAX_PRICE <= price <= MAX_PRICE:
            raise Invalid("prices_csv_invalid")
        points[ts] = price
        if len(points) > MAX_CSV_ROWS:
            raise Invalid("prices_csv_too_long")
    if not points:
        raise Invalid("prices_csv_invalid")
    starts = sorted(points)
    gaps = [b - a for a, b in zip(starts, starts[1:])]
    step = int(statistics.mode(gaps)) if gaps else 3600
    out = []
    for i, start in enumerate(starts):
        end = starts[i + 1] if i + 1 < len(starts) and starts[i + 1] - start <= step * 2 else start + step
        out.append((start, end, points[start]))
    return out


def store_prices(db: Database, source: str, rows: list[tuple[int, int, float]]) -> None:
    """Replaces the prices of a source in the time span the rows cover."""
    db.run("BEGIN")
    try:
        db.run("DELETE FROM prices WHERE source = ? AND start >= ? AND start < ?", source, rows[0][0], rows[-1][1])
        db.conn.executemany(
            "INSERT OR REPLACE INTO prices (source, start, end, price) VALUES (?, ?, ?, ?)",
            [(source, start, end, price) for start, end, price in rows],
        )
        if source.startswith("csv:") and db.one("SELECT COUNT(*) AS n FROM prices WHERE source = ?", source)["n"] > MAX_CSV_PRICES:
            raise Invalid("too_many_prices")  # uploads of many years would fill the disk
        db.run("COMMIT")
    except Exception:
        db.run("ROLLBACK")
        raise


def price_range(db: Database, source: str) -> dict:
    row = db.one("SELECT MIN(start) AS first, MAX(end) AS last, COUNT(*) AS n FROM prices WHERE source = ?", source)
    return {"first": row["first"], "last": row["last"], "count": row["n"]}


# -- prices at a moment ---------------------------------------------------------------


class Pricer:
    """Prices of one system for a span of days, loaded once."""

    def __init__(self, conn: sqlite3.Connection, sn: str, first: date, last: date):
        self.tariffs = {d: [t for t in tariffs(conn, sn) if t["direction"] == d] for d in DIRECTIONS}
        start, end = day_bounds(first)[0], day_bounds(last)[1]
        self.series: dict[str, tuple[list[int], list[int], list[float]]] = {}
        for t in self.tariffs["import"] + self.tariffs["export"]:
            source = price_source(t, sn)
            if t["kind"] == "dynamic" and source not in self.series:
                rows = conn.execute(
                    "SELECT start, end, price FROM prices WHERE source = ? AND end > ? AND start < ? ORDER BY start",
                    (source, start, end),
                ).fetchall()
                self.series[source] = ([r[0] for r in rows], [r[1] for r in rows], [r[2] for r in rows])
        self.sn = sn
        self._means: dict[tuple, float | None] = {}

    def tariff(self, direction: str, day: date) -> dict | None:
        found = None
        for t in self.tariffs[direction]:
            if t["valid_from"] <= day.isoformat():
                found = t
        return found

    @staticmethod
    def _tou(t: dict, minute: int) -> float:
        for w in t["windows"]:
            start, end = _minutes(w["from"]), _minutes(w["to"])
            inside = start <= minute < end if start < end else (minute >= start or minute < end)
            if inside:
                return w["price"]
        return t["price"]

    def _dynamic(self, t: dict, ts: int) -> float | None:
        starts, ends, prices = self.series.get(price_source(t, self.sn), ([], [], []))
        i = bisect.bisect_right(starts, ts) - 1
        if i < 0 or ts >= ends[i]:
            return None
        return (prices[i] + t["surcharge"]) * (1 + t["vat"] / 100)

    def at(self, direction: str, ts: int) -> float | None:
        moment = datetime.fromtimestamp(ts, config.TZ)
        t = self.tariff(direction, moment.date())
        if t is None:
            return None
        if t["kind"] == "fixed":
            return t["price"]
        if t["kind"] == "tou":
            return self._tou(t, moment.hour * 60 + moment.minute)
        return self._dynamic(t, ts)

    def day_mean(self, direction: str, day: date) -> float | None:
        """Mean price of a day, for days without 5-minute samples."""
        t = self.tariff(direction, day)
        if t is None:
            return None
        key = (t["id"], day if t["kind"] == "dynamic" else None)
        if key not in self._means:
            if t["kind"] == "fixed":
                mean = t["price"]
            elif t["kind"] == "tou":
                mean = sum(self._tou(t, m) for m in range(1440)) / 1440
            else:
                start, end = day_bounds(day)
                values = [p for p in (self._dynamic(t, ts) for ts in range(start, end, 900)) if p is not None]
                mean = sum(values) / len(values) if values else None
            self._means[key] = mean
        return self._means[key]


# -- calculation ---------------------------------------------------------------------

ENERGY = ("generation_wh", "house_wh", "import_wh", "export_wh", "self_wh")
MONEY = ("cost", "revenue", "savings")


def _money(wh: float, price: float | None) -> float | None:
    return None if price is None else wh / 1000 * price / 100


def day_values(conn: sqlite3.Connection, pricer: Pricer, sn: str, day: date) -> dict | None:
    start, end = day_bounds(day)
    hours = BUCKET_S / 3600
    rows = conn.execute(
        """SELECT ts, COALESCE(pv1, 0) + COALESCE(pv2, 0) + COALESCE(pv_slave, 0) + COALESCE(ext, 0),
                  COALESCE(house, 0), COALESCE(grid_in, 0), COALESCE(grid_out, 0)
           FROM samples WHERE sn = ? AND ts >= ? AND ts < ? ORDER BY ts""",
        (sn, start, end),
    ).fetchall()
    out = dict.fromkeys(ENERGY, 0.0) | dict.fromkeys(MONEY, 0.0)
    missing = set()
    if rows:
        for ts, gen, house, grid_in, grid_out in rows:
            gen, house, grid_in, grid_out = gen * hours, house * hours, grid_in * hours, grid_out * hours
            self_wh = max(house - grid_in, 0.0)
            out["generation_wh"] += gen
            out["house_wh"] += house
            out["import_wh"] += grid_in
            out["export_wh"] += grid_out
            out["self_wh"] += self_wh
            p_in, p_out = pricer.at("import", ts), pricer.at("export", ts)
            for key, value in (("cost", _money(grid_in, p_in)), ("savings", _money(self_wh, p_in)),
                               ("revenue", _money(grid_out, p_out))):
                if value is None:
                    missing.add(key)
                else:
                    out[key] += value
        estimated = False
    else:
        row = conn.execute(
            "SELECT COALESCE(pv_wh, 0) + COALESCE(ext_wh, 0), COALESCE(house_wh, 0), COALESCE(import_wh, 0), "
            "COALESCE(export_wh, 0) FROM daily WHERE sn = ? AND day = ?",
            (sn, day.isoformat()),
        ).fetchone()
        if row is None:
            return None
        gen, house, grid_in, grid_out = row
        self_wh = max(house - grid_in, 0.0)
        out.update(generation_wh=gen, house_wh=house, import_wh=grid_in, export_wh=grid_out, self_wh=self_wh)
        p_in, p_out = pricer.day_mean("import", day), pricer.day_mean("export", day)
        for key, value in (("cost", _money(grid_in, p_in)), ("savings", _money(self_wh, p_in)),
                           ("revenue", _money(grid_out, p_out))):
            if value is None:
                missing.add(key)
            else:
                out[key] = value
        estimated = True
    for key in missing:  # no price for (part of) the day: no amount rather than a wrong one
        out[key] = None
    out["estimated"] = estimated
    return out


def total(days: list[dict]) -> dict:
    out: dict = {key: sum(d[key] for d in days) for key in ENERGY}
    for key in MONEY:
        values = [d[key] for d in days]
        out[key] = None if not values or any(v is None for v in values) else sum(values)
    out["benefit"] = None if out["savings"] is None or out["revenue"] is None else out["savings"] + out["revenue"]
    out["autarky"] = out["self_wh"] / out["house_wh"] if out["house_wh"] > 0 else None
    gen = out["generation_wh"]
    out["self_consumption"] = min(max((gen - out["export_wh"]) / gen, 0.0), 1.0) if gen > 0 else None
    out["estimated"] = any(d["estimated"] for d in days)
    out["days"] = len(days)
    return out


def _span(conn, sn: str, first: date, last: date) -> dict[date, dict]:
    pricer = Pricer(conn, sn, first, last)
    days = {}
    day = first
    while day <= last:
        values = day_values(conn, pricer, sn, day)
        if values is not None:
            days[day] = values
        day += timedelta(days=1)
    return days


def _year_before(day: date) -> date:
    try:
        return day.replace(year=day.year - 1)
    except ValueError:  # 29 February
        return day.replace(year=day.year - 1, day=28)


def report(db_path: Path, sn: str, period: str) -> dict:
    """Days of a month (period YYYY-MM) or months of a year (YYYY), the total and the
    total of the same span one year earlier. Runs in a worker thread."""
    today = datetime.now(config.TZ).date()
    if len(period) == 7:
        first = date.fromisoformat(f"{period}-01")
        last = (first.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
    else:
        first, last = date(int(period), 1, 1), date(int(period), 12, 31)
    last = min(last, today)
    conn = sqlite3.connect(Path(db_path).resolve().as_uri() + "?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        days = _span(conn, sn, first, last) if first <= last else {}
        previous = _span(conn, sn, _year_before(first), _year_before(last)) if first <= last else {}
        tariff_list = tariffs(conn, sn)
    finally:
        conn.close()
    if len(period) == 7:
        rows = [{"key": day.isoformat(), **total([values])} for day, values in sorted(days.items())]
    else:
        months: dict[str, list[dict]] = {}
        for day, values in sorted(days.items()):
            months.setdefault(day.isoformat()[:7], []).append(values)
        rows = [{"key": month, **total(values)} for month, values in months.items()]
    return {
        "period": period,
        "rows": rows,
        "total": total(list(days.values())) if days else None,
        "previous": total(list(previous.values())) if previous else None,
        "tariffs": {d: any(t["direction"] == d for t in tariff_list) for d in DIRECTIONS},
    }


# -- market prices -------------------------------------------------------------------


class MarketPrices:
    """Fetches the day-ahead prices of aWATTar for the dynamic tariffs that use them.
    Only the price request leaves the server; no data of a system is sent."""

    def __init__(self, db: Database):
        self.db = db
        self.session: aiohttp.ClientSession | None = None
        self.wakeup = asyncio.Event()

    def needed(self) -> dict[str, str]:
        """Sources in use and the first day they are needed from."""
        rows = self.db.q(
            "SELECT source, MIN(valid_from) AS first FROM tariffs WHERE kind = 'dynamic' AND source LIKE 'awattar-%' GROUP BY source"
        )
        return {r["source"]: r["first"] for r in rows if r["source"] in MARKET_URLS}

    async def fetch(self, source: str, start: int, end: int) -> list[tuple[int, int, float]]:
        if self.session is None:
            self.session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30))
        params = {"start": str(start * 1000), "end": str(end * 1000)}
        async with self.session.get(MARKET_URLS[source], params=params, allow_redirects=False) as response:
            response.raise_for_status()
            data = await response.json(content_type=None)
        rows = []
        for item in data.get("data", []) if isinstance(data, dict) else []:
            try:
                s, e, p = int(item["start_timestamp"]) // 1000, int(item["end_timestamp"]) // 1000, float(item["marketprice"])
            except (KeyError, TypeError, ValueError):
                continue
            if s < e and abs(p) < 100_000:
                rows.append((s, e, p / 10))  # EUR/MWh -> ct/kWh
        return rows

    async def update(self) -> None:
        now = int(time.time())
        horizon = now + 2 * 86400
        for source, first in self.needed().items():
            wanted = max(day_bounds(date.fromisoformat(first))[0], now - MARKET_BACKFILL_DAYS * 86400)
            stored = self.db.one("SELECT MIN(start) AS first, MAX(end) AS last FROM prices WHERE source = ?", source)
            start = wanted if stored["first"] is None or stored["first"] > wanted else max(stored["last"], wanted)
            for _ in range(MARKET_MAX_CHUNKS):
                if start >= horizon:
                    break
                end = min(start + MARKET_CHUNK_DAYS * 86400, horizon)
                rows = await self.fetch(source, start, end)
                if rows:
                    store_prices(self.db, source, rows)
                if not rows and end > now:
                    break  # prices for tomorrow are not published yet
                start = end

    async def run(self) -> None:
        while True:
            started = time.monotonic()
            try:
                await self.update()
            except Exception as exc:
                log.warning("market prices: %s", exc)
            self.wakeup.clear()
            try:
                await asyncio.wait_for(self.wakeup.wait(), MARKET_REFRESH_S)
            except asyncio.TimeoutError:
                pass
            # Saving settings wakes this up; repeated saves must not flood the external service.
            await asyncio.sleep(max(0.0, started + MIN_GAP_S - time.monotonic()))

    async def close(self) -> None:
        if self.session is not None:
            await self.session.close()
