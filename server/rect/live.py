"""Live state of the connected inverters and the condensed history.

Values pushed by an inverter are kept in memory only. Every TICK_S seconds the
derived power figures are added to a 5-minute bucket; each finished bucket
becomes one row in `samples`, and the day's totals in `daily` are recomputed
from those rows. Raw frames are never stored.

Sign conventions, derived from captured data (check against the vendor app):
  g_sync.p_ac_grid_sum_lp   > 0 import from the grid, < 0 export
  g_sync.p_acc_lp           > 0 battery discharging, < 0 charging
  g_sync.p_ac_load_sum_lp   house load without the external S0 source, so
                            house consumption = load + io_board.s0_external_power
"""

import asyncio
import logging
import math
import re
import time
from datetime import date, datetime, time as dtime, timedelta

from rctclient.registry import REGISTRY

from . import config
from .db import Database

log = logging.getLogger("rect.live")

TICK_S = 10
BUCKET_S = 300
FRESH_S = 90  # older values are not used for power figures
OFFLINE_S = 600  # the inverter reconnects every 5 minutes
NOTIFY_DELAY_S = 1.0  # values arrive in bursts; send one update per burst
MAINTENANCE_S = 3600

SN_RE = re.compile(r"^[A-Za-z0-9]{6,32}$")
# Never kept: wifi.* carries the WLAN settings including wifi.password.
EXCLUDED_PREFIXES = ("wifi.",)
EXCLUDED_NAMES = frozenset({"net.package"})

SAMPLE_FIELDS = ("pv1", "pv2", "ext", "house", "grid_in", "grid_out", "bat_in", "bat_out", "soc")
DAILY_FIELDS = ("pv_wh", "ext_wh", "house_wh", "import_wh", "export_wh", "charge_wh", "discharge_wh")


def is_excluded(name: str) -> bool:
    return name in EXCLUDED_NAMES or name.startswith(EXCLUDED_PREFIXES)


def clean(value):
    """Make a decoded value JSON-safe; None for values to drop."""
    if isinstance(value, str):
        return value.replace("\x00", "").strip()
    if isinstance(value, (bool, int)):
        return value
    if isinstance(value, float):
        if math.isnan(value) or math.isinf(value) or abs(value) > 1e12:
            return None  # broken counters, e.g. energy.e_grid_feed_total
        return 0.0 if abs(value) < 1e-30 else value  # denormals mean zero
    return None


def positive(value: float | None) -> float | None:
    return None if value is None else max(value, 0.0)


def negative_part(value: float | None) -> float | None:
    return None if value is None else max(-value, 0.0)


def day_bounds(day: date) -> tuple[int, int]:
    start = datetime.combine(day, dtime.min, tzinfo=config.TZ)
    end = datetime.combine(day + timedelta(days=1), dtime.min, tzinfo=config.TZ)
    return int(start.timestamp()), int(end.timestamp())


class Inverter:
    def __init__(self, hub: "Hub", sn: str, name: str = "", bms_sn: str = "", last_seen: float = 0.0):
        self.hub = hub
        self.sn = sn
        self.name = name
        self.bms_sn = bms_sn
        self.last_seen = last_seen
        self.values: dict[str, tuple[object, float]] = {}
        self.subscribers: set[asyncio.Queue] = set()
        self._notify_handle: asyncio.TimerHandle | None = None
        self.bucket: int | None = None
        self._sums = dict.fromkeys(SAMPLE_FIELDS, 0.0)
        self._counts = dict.fromkeys(SAMPLE_FIELDS, 0)

    # -- incoming values --------------------------------------------------

    def touch(self) -> None:
        self.last_seen = time.time()

    def update(self, name: str, value) -> None:
        self.touch()
        value = clean(value)
        if value is None or is_excluded(name):
            return
        self.values[name] = (value, self.last_seen)
        if name == "battery.bms_sn" and value and value != self.bms_sn:
            self.bms_sn = value
            self.hub.save_meta(self)
        elif name == "android_description" and value and value != self.name:
            self.name = value
            self.hub.save_meta(self)
        self._schedule_notify()

    # -- derived figures --------------------------------------------------

    def num(self, name: str, fresh: bool = True) -> float | None:
        entry = self.values.get(name)
        if entry is None:
            return None
        value, ts = entry
        if fresh and time.time() - ts > FRESH_S:
            return None
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        return float(value)

    def online(self, now: float | None = None) -> bool:
        return bool(self.last_seen) and (now or time.time()) - self.last_seen < OFFLINE_S

    @property
    def has_battery(self) -> bool:
        return bool(self.bms_sn) or (self.num("power_mng.n_batteries", fresh=False) or 0) > 0

    @property
    def has_ext(self) -> bool:
        return (self.num("energy.e_ext_total", fresh=False) or 0) > 0

    def metrics(self) -> dict:
        pv1 = positive(self.num("dc_conv.dc_conv_struct[0].p_dc_lp"))
        pv2 = positive(self.num("dc_conv.dc_conv_struct[1].p_dc_lp"))
        ext = self.num("io_board.s0_external_power") if self.has_ext else None
        load = self.num("g_sync.p_ac_load_sum_lp")
        battery = soc = None
        if self.has_battery:
            battery = self.num("g_sync.p_acc_lp")
            soc = self.num("battery.soc")
        pvs = [v for v in (pv1, pv2) if v is not None]
        return {
            "pv1": pv1,
            "pv2": pv2,
            "pv": sum(pvs) if pvs else None,
            "ext": ext,
            "house": None if load is None else load + (ext or 0.0),
            "grid": self.num("g_sync.p_ac_grid_sum_lp"),
            "battery": battery,
            "soc": None if soc is None else soc * 100,
        }

    def faults(self) -> list[dict]:
        active = []
        for field in range(4):
            entry = self.values.get(f"fault[{field}].flt")
            if entry and isinstance(entry[0], int) and entry[0]:
                active += [{"field": field, "bit": bit} for bit in range(32) if entry[0] >> bit & 1]
        return active

    # -- 5-minute buckets -------------------------------------------------

    def accumulate(self, now: float) -> None:
        if not self.online(now):
            return
        m = self.metrics()
        point = {
            "pv1": m["pv1"],
            "pv2": m["pv2"],
            "ext": m["ext"],
            "house": m["house"],
            "grid_in": positive(m["grid"]),
            "grid_out": negative_part(m["grid"]),
            "bat_in": negative_part(m["battery"]),
            "bat_out": positive(m["battery"]),
            "soc": m["soc"],
        }
        if all(v is None for v in point.values()):
            return
        if self.bucket is None:
            self.bucket = int(now // BUCKET_S) * BUCKET_S
        for key, value in point.items():
            if value is not None:
                self._sums[key] += value
                self._counts[key] += 1

    def take_bucket(self) -> tuple[int | None, dict]:
        bucket = self.bucket
        means = {k: self._sums[k] / self._counts[k] if self._counts[k] else None for k in SAMPLE_FIELDS}
        self.bucket = None
        self._sums = dict.fromkeys(SAMPLE_FIELDS, 0.0)
        self._counts = dict.fromkeys(SAMPLE_FIELDS, 0)
        return bucket, means

    # -- live updates for the web clients ---------------------------------

    def subscribe(self) -> asyncio.Queue:
        queue: asyncio.Queue = asyncio.Queue(maxsize=1)
        self.subscribers.add(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue) -> None:
        self.subscribers.discard(queue)

    def _schedule_notify(self) -> None:
        if self.subscribers and self._notify_handle is None:
            self._notify_handle = asyncio.get_running_loop().call_later(NOTIFY_DELAY_S, self._notify)

    def _notify(self) -> None:
        self._notify_handle = None
        snapshot = self.hub.snapshot(self)
        for queue in list(self.subscribers):
            if queue.full():
                queue.get_nowait()
            queue.put_nowait(snapshot)


class Hub:
    def __init__(self, db: Database):
        self.db = db
        self.inverters: dict[str, Inverter] = {}

    def get(self, sn: str) -> Inverter | None:
        inv = self.inverters.get(sn)
        if inv is None:
            row = self.db.one("SELECT sn, name, bms_sn, last_seen FROM inverters WHERE sn = ?", sn)
            if row is None:
                return None
            inv = Inverter(self, row["sn"], row["name"], row["bms_sn"], row["last_seen"])
            self.inverters[sn] = inv
        return inv

    def attach(self, sn: str, peer: str) -> Inverter:
        now = time.time()
        inv = self.get(sn)
        if inv is None:
            self.db.run("INSERT INTO inverters (sn, first_seen, last_seen) VALUES (?, ?, ?)", sn, int(now), int(now))
            inv = Inverter(self, sn)
            self.inverters[sn] = inv
            log.info("new inverter %s from %s", sn, peer)
        elif not inv.online(now):
            log.info("inverter %s online from %s", sn, peer)
        inv.touch()
        return inv

    def save_meta(self, inv: Inverter) -> None:
        self.db.run("UPDATE inverters SET name = ?, bms_sn = ? WHERE sn = ?", inv.name, inv.bms_sn, inv.sn)

    # -- history ----------------------------------------------------------

    def flush(self, inv: Inverter) -> None:
        bucket, means = inv.take_bucket()
        if bucket is None:
            return
        columns = ", ".join(SAMPLE_FIELDS)
        marks = ", ".join("?" * (len(SAMPLE_FIELDS) + 2))
        self.db.run(
            f"INSERT OR REPLACE INTO samples (sn, ts, {columns}) VALUES ({marks})",
            inv.sn, bucket, *(means[f] for f in SAMPLE_FIELDS),
        )
        self.db.run("UPDATE inverters SET last_seen = ? WHERE sn = ?", int(inv.last_seen), inv.sn)
        self.update_daily(inv.sn, datetime.fromtimestamp(bucket, config.TZ).date())

    def flush_all(self) -> None:
        for inv in self.inverters.values():
            self.flush(inv)

    def update_daily(self, sn: str, day: date) -> None:
        start, end = day_bounds(day)
        row = self.db.one(
            """SELECT SUM(COALESCE(pv1, 0) + COALESCE(pv2, 0)), SUM(ext), SUM(house),
                      SUM(grid_in), SUM(grid_out), SUM(bat_in), SUM(bat_out)
               FROM samples WHERE sn = ? AND ts >= ? AND ts < ?""",
            sn, start, end,
        )
        hours = BUCKET_S / 3600
        totals = [(value or 0.0) * hours for value in row]
        columns = ", ".join(DAILY_FIELDS)
        marks = ", ".join("?" * (len(DAILY_FIELDS) + 2))
        self.db.run(f"INSERT OR REPLACE INTO daily (sn, day, {columns}) VALUES ({marks})", sn, day.isoformat(), *totals)

    def today(self, sn: str) -> dict:
        row = self.db.one("SELECT * FROM daily WHERE sn = ? AND day = ?", sn, datetime.now(config.TZ).date().isoformat())
        return {f: (row[f] or 0.0) if row else 0.0 for f in DAILY_FIELDS}

    def maintenance(self, now: float) -> None:
        self.db.run("DELETE FROM samples WHERE ts < ?", int(now - config.RETENTION_DAYS * 86400))
        self.db.run("DELETE FROM sessions WHERE expires_at < ?", int(now))

    # -- views for the API ------------------------------------------------

    def summary(self, inv: Inverter) -> dict:
        return {"sn": inv.sn, "name": inv.name, "online": inv.online(), "has_battery": inv.has_battery}

    def snapshot(self, inv: Inverter) -> dict:
        now = time.time()
        return {
            "sn": inv.sn,
            "name": inv.name,
            "online": inv.online(now),
            "age_s": round(now - inv.last_seen) if inv.last_seen else None,
            "has_battery": inv.has_battery,
            "has_ext": inv.has_ext,
            "power": inv.metrics(),
            "faults": inv.faults(),
            "today": self.today(inv.sn),
        }

    def details(self, inv: Inverter) -> list[dict]:
        now = time.time()
        out = []
        for name, (value, ts) in sorted(inv.values.items()):
            try:
                info = REGISTRY.get_by_name(name)
                desc, unit = getattr(info, "description", "") or "", getattr(info, "unit", "") or ""
            except KeyError:
                desc = unit = ""
            out.append({"name": name, "value": value, "unit": unit, "desc": desc, "age_s": round(now - ts)})
        return out

    # -- background loop --------------------------------------------------

    async def run(self) -> None:
        last_maintenance = 0.0
        while True:
            await asyncio.sleep(TICK_S)
            now = time.time()
            try:
                for inv in list(self.inverters.values()):
                    if inv.bucket is not None and now >= inv.bucket + BUCKET_S:
                        self.flush(inv)
                    inv.accumulate(now)
                if now - last_maintenance > MAINTENANCE_S:
                    self.maintenance(now)
                    last_maintenance = now
            except Exception:
                log.exception("tick failed")
