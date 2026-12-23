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

Master/slave systems: only the master connects. It reports the devices of the
system in net.slave_data (not pushed, read on request, see ingest.py): one
record per answer, alternating between the slaves and the master itself, so
records are collected per serial number. The S0 value of the master is then the
AC power of the slaves, not a separate generator. The PV power of each slave
comes from plant READs through the master (see ingest.py); while none is
fresh, it is estimated from the slave's record.
"""

import asyncio
import logging
import math
import re
import struct
import time
from datetime import date, datetime, time as dtime, timedelta

from rctclient.registry import REGISTRY

from . import config
from .db import Database

log = logging.getLogger("rect.live")

TICK_S = 10
BUCKET_S = 300
U_HIGH_V = 253.0  # 230 V + 10 %: above this inverters must reduce their power
LIMIT_SHARE = 0.97  # export at 97 % of the feed-in limit counts as limited
FRESH_S = 90  # older values are not used for power figures
OFFLINE_S = 600  # the inverter reconnects every 5 minutes
NOTIFY_DELAY_S = 1.0  # values arrive in bursts; send one update per burst
MAINTENANCE_S = 3600

SN_RE = re.compile(r"^[A-Za-z0-9]{6,32}$")
BATTERY_SERIAL_NAME_RE = re.compile(r"^battery\.(bms_sn|module_sn\[\d+\])$")
MAX_BATTERY_SERIALS = 64  # per inverter; caps what a spoofed connection can add
MAX_SLAVES = 16  # per inverter, same reason
MAX_TEXT = 64  # longest text value kept from an inverter (the longest real one, the name, has 64 bytes)
MAX_POWER_W = 1_000_000  # power values beyond this are not real
UNOWNED_KEEP_DAYS = 30  # registered inverters no account has any more are forgotten after this
MAX_UNREGISTERED = 200  # unregistered inverters held in memory at once; more are refused
# Never kept: wifi.* carries the WLAN settings including wifi.password.
EXCLUDED_PREFIXES = ("wifi.",)
EXCLUDED_NAMES = frozenset({"net.package"})

SAMPLE_FIELDS = ("pv1", "pv2", "pv_slave", "ext", "house", "grid_in", "grid_out", "bat_in", "bat_out", "soc")
DAILY_FIELDS = ("pv_wh", "ext_wh", "house_wh", "import_wh", "export_wh", "charge_wh", "discharge_wh")

SLAVE_DATA = "net.slave_data"
SLAVE_RECORD_LEN = 108
# The inverter's own clock, read on request: its wall-clock time encoded as Unix time (see LogClock).
CLOCK = "flash_rtc.time_stamp"
CLOCK_DST = "flash_rtc.flag_time_auto_switch"  # whether the clock follows daylight saving time
CLOCK_STEP_S = BUCKET_S  # the clock drifts by minutes; whole buckets keep converted times on the 5-minute grid
# Read from each slave through the master: its PV power per input.
SLAVE_PV_NAMES = ("dc_conv.dc_conv_struct[0].p_dc_lp", "dc_conv.dc_conv_struct[1].p_dc_lp")


def _cstr(raw: bytes) -> str:
    return raw.split(b"\x00", 1)[0].decode("ascii", "replace").strip()


def parse_slave_data(raw: bytes) -> list[dict]:
    """Decode net.slave_data of a master: 108-byte little-endian device records.

    Layout (reverse-engineered, checked against each device's own values):
      0..3 net.id (the address for plant frames), 4..27 name, 28..31 AC
      power W, 32..35 battery power W (> 0 discharging), 36..39 SOC 0..1,
      64..79 serial number.
    The record has no PV figure. Until plant READs bring the real one, PV is
    estimated as AC power minus battery power; this misses the inverter's own
    losses (a few percent) and is 0 at night.
    """
    devices = []
    for i in range(len(raw) // SLAVE_RECORD_LEN):
        rec = raw[i * SLAVE_RECORD_LEN : (i + 1) * SLAVE_RECORD_LEN]
        if not int.from_bytes(rec[0:4], "little"):
            continue
        ac, battery, soc = (clean(v) for v in struct.unpack_from("<fff", rec, 28))
        devices.append({
            "address": int.from_bytes(rec[0:4], "little"),
            "sn": _cstr(rec[64:80]),
            "name": _cstr(rec[4:28]),
            "pv": None if ac is None else max(ac - (battery or 0.0), 0.0),
            "battery": battery,
            "soc": None if soc is None else soc * 100,
        })
    return devices


def is_excluded(name: str) -> bool:
    return name in EXCLUDED_NAMES or name.startswith(EXCLUDED_PREFIXES)


def clean(value):
    """Make a decoded value JSON-safe; None for values to drop."""
    if isinstance(value, str):
        value = value.replace("\x00", "").strip()
        # Anyone can connect as an inverter: only short, printable ASCII text is kept.
        return value if len(value) <= MAX_TEXT and value.isascii() and value.isprintable() else None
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


STATS_LAST = {  # daily_stats column -> value; the latest value of the day is kept
    "soh": "battery.soh",
    "cycles": "battery.cycles",
    "capacity_ah": "battery.ah_capacity",
    "charged_ah": "battery.charged_amp_hours",
    "discharged_ah": "battery.discharged_amp_hours",
    "calib_ts": "power_mng.bat_next_calib_date",
    "r_min": "iso_struct.r_min",
    "limit_w": "buf_v_control.power_reduction_max_solar_grid",
}
STATS_FIELDS = (*STATS_LAST, "bat_temp_min", "bat_temp_max", "riso_min", "u_max", "u_high_s", "limit_s")


def new_stats() -> dict:
    return {**dict.fromkeys(STATS_FIELDS), "u_high_s": 0, "limit_s": 0}


def _low(a: float | None, b: float | None) -> float | None:
    return b if a is None else a if b is None else min(a, b)


def _high(a: float | None, b: float | None) -> float | None:
    return b if a is None else a if b is None else max(a, b)


def day_bounds(day: date) -> tuple[int, int]:
    start = datetime.combine(day, dtime.min, tzinfo=config.TZ)
    end = datetime.combine(day + timedelta(days=1), dtime.min, tzinfo=config.TZ)
    return int(start.timestamp()), int(end.timestamp())


class LogClock:
    """Converts between UTC and the times in an inverter's logs. These are times of its own clock:
    local time encoded as Unix time, and that clock may also be set wrong. offset: how far it was
    ahead of UTC at the time `at`; with dst it changes with the daylight saving time of TZ."""

    MAX_OFFSET_S = 15 * 3600  # more than any time zone: the clock is not set

    def __init__(self, offset: int, at: float, dst: bool = True):
        self.offset, self.dst = offset, dst
        self._base = offset - (self._zone(at) if dst else 0)

    @staticmethod
    def _zone(ts: float) -> int:
        return int(datetime.fromtimestamp(ts, config.TZ).utcoffset().total_seconds())

    @property
    def plausible(self) -> bool:
        return abs(self.offset) <= self.MAX_OFFSET_S

    def to_log(self, ts: int) -> int:
        return ts + self._base + (self._zone(ts) if self.dst else 0)

    def to_utc(self, log_ts: int) -> int:
        """The hour that occurs twice in autumn always gives the same one of its two times."""
        ts = log_ts - self.offset
        for _ in range(2):
            ts = log_ts - (self.to_log(ts) - ts)
        return ts


class Inverter:
    def __init__(
        self, hub: "Hub", sn: str, name: str = "", bms_sn: str = "", last_seen: float = 0.0,
        battery_serials: set[str] | None = None,
    ):
        self.hub = hub
        self.sn = sn
        self.name = name
        self.bms_sn = bms_sn
        self.last_seen = last_seen
        self.battery_serials = battery_serials or set()
        self.values: dict[str, tuple[object, float]] = {}
        self.slaves: dict[str, tuple[dict, float]] = {}  # serial number -> (record, received)
        self.slave_pv: dict[str, dict[int, tuple[float, float]]] = {}  # serial number -> input -> (W, received)
        self.subscribers: set[asyncio.Queue] = set()
        self._notify_handle: asyncio.TimerHandle | None = None
        self.bucket: int | None = None
        self._sums = dict.fromkeys(SAMPLE_FIELDS, 0.0)
        self._counts = dict.fromkeys(SAMPLE_FIELDS, 0)
        self._u_max: float | None = None
        self._stats = new_stats()
        self.connection = None  # the one ingest connection this inverter's values come from
        # Registered: an admin assigned it or approved a request. Only then is anything of it
        # written to the database; until then it lives in memory only (see Hub.register).
        self.registered = True
        self.first_seen = time.time()
        self.meta_changed = False  # name or battery serial changed; written with the next 5-minute bucket

    # -- incoming values --------------------------------------------------

    def touch(self) -> None:
        self.last_seen = time.time()

    def update(self, name: str, value) -> None:
        self.touch()
        if name == SLAVE_DATA:
            if isinstance(value, (bytes, bytearray)):
                self.slaves = {sn: entry for sn, entry in self.slaves.items() if self.last_seen - entry[1] <= FRESH_S}
                for record in parse_slave_data(bytes(value)):
                    if len(self.slaves) >= MAX_SLAVES and record["sn"] not in self.slaves:
                        break
                    # The master lists itself too; its own values come from its own frames.
                    if record["sn"] and record["sn"] != self.sn and SN_RE.match(record["sn"]):
                        self.slaves[record["sn"]] = (record, self.last_seen)
                self._schedule_notify()
            return
        value = clean(value)
        if value is None or is_excluded(name):
            return
        self.values[name] = (value, self.last_seen)
        if isinstance(value, str) and value and BATTERY_SERIAL_NAME_RE.match(name):
            self.hub.remember_battery_serial(self, value.upper())
        if name == "battery.bms_sn" and value and value != self.bms_sn:
            self.bms_sn = value
            self.meta_changed = True
        elif name == "android_description" and value and value != self.name:
            self.name = value
            self.meta_changed = True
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

    def log_clock(self) -> LogClock | None:
        """The clock behind the log times, its offset to the nearest 5 minutes; None while unknown."""
        value, received = self.values.get(CLOCK, (None, 0.0))
        if isinstance(value, bool) or not isinstance(value, int):
            return None
        offset = round((value - received) / CLOCK_STEP_S) * CLOCK_STEP_S
        return LogClock(offset, received, self.values.get(CLOCK_DST, (True, 0.0))[0] is not False)

    def online(self, now: float | None = None) -> bool:
        return bool(self.last_seen) and (now or time.time()) - self.last_seen < OFFLINE_S

    def update_slave_pv(self, sn: str, index: int, value) -> None:
        """PV power of one input of a slave, read through the master."""
        value = clean(value)
        if sn in self.slaves and isinstance(value, float):
            self.slave_pv.setdefault(sn, {})[index] = (value, time.time())

    def fresh_slaves(self) -> list[dict]:
        """Records of the slaves, with their real PV power where it is fresh."""
        now = time.time()
        records = []
        for sn, (record, ts) in sorted(self.slaves.items()):
            if now - ts > FRESH_S:
                continue
            pvs = [w for w, at in self.slave_pv.get(sn, {}).values() if now - at <= FRESH_S]
            if len(pvs) == len(SLAVE_PV_NAMES):
                record = {**record, "pv": max(sum(pvs), 0.0)}
            records.append(record)
        return records

    @property
    def has_slaves(self) -> bool:
        return (self.num("net.n_slaves", fresh=False) or 0) > 0 or bool(self.slaves)

    @property
    def has_battery(self) -> bool:
        return (
            bool(self.bms_sn)
            or (self.num("power_mng.n_batteries", fresh=False) or 0) > 0
            or any(record["soc"] is not None for record, _ in self.slaves.values())
        )

    @property
    def has_ext(self) -> bool:
        # With slaves the S0 value is their AC power, already covered by the slave figures.
        return (self.num("energy.e_ext_total", fresh=False) or 0) > 0 and not self.has_slaves

    def metrics(self) -> dict:
        pv1 = positive(self.num("dc_conv.dc_conv_struct[0].p_dc_lp"))
        pv2 = positive(self.num("dc_conv.dc_conv_struct[1].p_dc_lp"))
        slaves = self.fresh_slaves()
        slave_pvs = [s["pv"] for s in slaves if s["pv"] is not None]
        pv_slave = sum(slave_pvs) if slave_pvs else None
        s0 = self.num("io_board.s0_external_power")
        load = self.num("g_sync.p_ac_load_sum_lp")
        battery = soc = None
        if self.has_battery:
            parts = [self.num("g_sync.p_acc_lp"), *(s["battery"] for s in slaves)]
            parts = [p for p in parts if p is not None]
            battery = sum(parts) if parts else None
            soc = self.num("net.soc_av") if slaves else None
            if soc is None:
                soc = self.num("battery.soc")
        pvs = [v for v in (pv1, pv2, pv_slave) if v is not None]
        return {
            "pv1": pv1,
            "pv2": pv2,
            "pv_slave": pv_slave,
            "pv": sum(pvs) if pvs else None,
            "ext": s0 if self.has_ext else None,
            "house": None if load is None else load + (s0 or 0.0),
            "grid": self.num("g_sync.p_ac_grid_sum_lp"),
            "battery": battery,
            "soc": None if soc is None else soc * 100,
        }

    def devices(self) -> list[dict]:
        """Per-device figures of a master/slave system; empty for a single inverter."""
        slaves = self.fresh_slaves()
        if not slaves:
            return []
        pvs = [v for v in (self.num("dc_conv.dc_conv_struct[0].p_dc_lp"), self.num("dc_conv.dc_conv_struct[1].p_dc_lp")) if v is not None]
        soc = self.num("battery.soc")
        master = {
            "sn": self.sn,
            "name": self.name,
            "role": "master",
            "pv": max(sum(pvs), 0.0) if pvs else None,
            "battery": self.num("g_sync.p_acc_lp"),
            "soc": None if soc is None else soc * 100,
        }
        return [master, *({k: v for k, v in s.items() if k != "address"} | {"role": "slave"} for s in slaves)]

    def faults(self) -> list[dict]:
        active = []
        for field in range(4):
            entry = self.values.get(f"fault[{field}].flt")
            if entry and isinstance(entry[0], int) and entry[0]:
                active += [
                    {"field": field, "bit": bit, "code": field * 32 + bit}
                    for bit in range(32)
                    if entry[0] >> bit & 1
                ]
        return active

    # -- 5-minute buckets -------------------------------------------------

    def accumulate(self, now: float) -> None:
        if not self.online(now):
            return
        m = self.metrics()
        point = {
            "pv1": m["pv1"],
            "pv2": m["pv2"],
            "pv_slave": m["pv_slave"],
            "ext": m["ext"],
            "house": m["house"],
            "grid_in": positive(m["grid"]),
            "grid_out": negative_part(m["grid"]),
            "bat_in": negative_part(m["battery"]),
            "bat_out": positive(m["battery"]),
            "soc": m["soc"],
        }
        point = {k: None if v is None or abs(v) > MAX_POWER_W else v for k, v in point.items()}
        if point["soc"] is not None and not 0 <= point["soc"] <= 100:
            point["soc"] = None
        if all(v is None for v in point.values()):
            return
        if self.bucket is None:
            self.bucket = int(now // BUCKET_S) * BUCKET_S
        for key, value in point.items():
            if value is not None:
                self._sums[key] += value
                self._counts[key] += 1
        self._track_stats(m)

    def _track_stats(self, m: dict) -> None:
        """Daily figures beyond energy; one call per tick."""
        s = self._stats
        volts = [v for v in (self.num(f"g_sync.u_l_rms[{i}]") for i in range(3)) if v is not None and v > 0]
        if volts:
            self._u_max = _high(self._u_max, max(volts))
            s["u_max"] = _high(s["u_max"], max(volts))
            if max(volts) >= U_HIGH_V:
                s["u_high_s"] += TICK_S
        for column, name in STATS_LAST.items():
            if column in ("soh", "cycles", "capacity_ah", "charged_ah", "discharged_ah", "calib_ts") and not self.has_battery:
                continue
            value = self.num(name, fresh=False)
            if value is not None and value > 0:
                s[column] = value
        if s["limit_w"] and m["grid"] is not None and -m["grid"] >= LIMIT_SHARE * s["limit_w"]:
            s["limit_s"] += TICK_S
        riso = self.num("iso_struct.Riso")
        if riso is not None and riso > 0:
            s["riso_min"] = _low(s["riso_min"], riso)
        temp = self.num("battery.temperature") if self.has_battery else None
        if temp is not None:
            s["bat_temp_min"] = _low(s["bat_temp_min"], temp)
            s["bat_temp_max"] = _high(s["bat_temp_max"], temp)

    def take_stats(self) -> tuple[float | None, dict]:
        """Highest voltage of the bucket and the daily figures since the last call."""
        u_max, stats = self._u_max, self._stats
        self._u_max, self._stats = None, new_stats()
        return u_max, stats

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
        self.last_tick = time.monotonic()  # sign of life for /health and the watchdog (__main__.py)

    def get(self, sn: str) -> Inverter | None:
        inv = self.inverters.get(sn)
        if inv is None:
            row = self.db.one("SELECT sn, name, bms_sn, last_seen FROM inverters WHERE sn = ?", sn)
            if row is None:
                return None
            serials = {r["serial"] for r in self.db.q("SELECT serial FROM battery_serials WHERE sn = ?", sn)}
            inv = Inverter(self, row["sn"], row["name"], row["bms_sn"], row["last_seen"], serials)
            self.inverters[sn] = inv
        return inv

    def attach(self, sn: str, peer: str) -> Inverter | None:
        """The inverter of a new connection. An unknown serial number is kept in memory only,
        so connections with made-up serials cannot fill the disk; None when too many are."""
        now = time.time()
        inv = self.get(sn)
        if inv is None:
            if len(self.unregistered()) >= MAX_UNREGISTERED:
                log.warning("too many unregistered inverters, %s from %s refused", sn, peer)
                return None
            inv = Inverter(self, sn)
            inv.registered = False
            self.inverters[sn] = inv
            log.info("new inverter %s from %s (not registered)", sn, peer)
        elif not inv.online(now):
            log.info("inverter %s online from %s", sn, peer)
        inv.touch()
        return inv

    def unregistered(self) -> list[Inverter]:
        return [inv for inv in self.inverters.values() if not inv.registered]

    def register(self, sn: str) -> Inverter:
        """Stores the inverter from now on: when an admin assigns it or approves a request."""
        inv = self.get(sn)
        if inv is not None and inv.registered:
            return inv
        if inv is None:  # e.g. after a restart, before it connected again
            inv = Inverter(self, sn)
            self.inverters[sn] = inv
        self.db.run(
            "INSERT OR IGNORE INTO inverters (sn, name, bms_sn, first_seen, last_seen) VALUES (?, ?, ?, ?, ?)",
            sn, inv.name, inv.bms_sn, int(time.time()), int(inv.last_seen),  # stored from now on
        )
        for serial in inv.battery_serials:
            self.db.run("INSERT OR IGNORE INTO battery_serials (sn, serial) VALUES (?, ?)", sn, serial)
        inv.registered = True
        log.info("inverter %s registered", sn)
        return inv

    def remember_battery_serial(self, inv: Inverter, serial: str) -> None:
        if serial in inv.battery_serials or not SN_RE.match(serial):
            return
        if len(inv.battery_serials) >= MAX_BATTERY_SERIALS:
            return
        inv.battery_serials.add(serial)
        if inv.registered:
            self.db.run("INSERT OR IGNORE INTO battery_serials (sn, serial) VALUES (?, ?)", inv.sn, serial)

    def save_meta(self, inv: Inverter) -> None:
        if inv.registered:
            self.db.run("UPDATE inverters SET name = ?, bms_sn = ? WHERE sn = ?", inv.name, inv.bms_sn, inv.sn)

    # -- history ----------------------------------------------------------

    def flush(self, inv: Inverter) -> None:
        if inv.meta_changed:
            inv.meta_changed = False
            self.save_meta(inv)
        bucket, means = inv.take_bucket()
        u_max, stats = inv.take_stats()
        if bucket is None or not inv.registered:
            return  # values of an unregistered inverter are only shown live
        columns = ", ".join(SAMPLE_FIELDS)
        marks = ", ".join("?" * (len(SAMPLE_FIELDS) + 3))
        self.db.run(
            f"INSERT OR REPLACE INTO samples (sn, ts, {columns}, u_max) VALUES ({marks})",
            inv.sn, bucket, *(means[f] for f in SAMPLE_FIELDS), u_max,
        )
        self.db.run("UPDATE inverters SET last_seen = ? WHERE sn = ?", int(inv.last_seen), inv.sn)
        day = datetime.fromtimestamp(bucket, config.TZ).date()
        self.update_daily(inv.sn, day)
        self.update_stats(inv.sn, day, stats)

    def update_stats(self, sn: str, day: date, stats: dict) -> None:
        """Merges the figures of one bucket into the day's row: latest, lowest, highest or sum."""
        merge = {
            **{c: f"COALESCE(excluded.{c}, {c})" for c in STATS_LAST},
            "bat_temp_min": "MIN(COALESCE(bat_temp_min, excluded.bat_temp_min), COALESCE(excluded.bat_temp_min, bat_temp_min))",
            "riso_min": "MIN(COALESCE(riso_min, excluded.riso_min), COALESCE(excluded.riso_min, riso_min))",
            "bat_temp_max": "MAX(COALESCE(bat_temp_max, excluded.bat_temp_max), COALESCE(excluded.bat_temp_max, bat_temp_max))",
            "u_max": "MAX(COALESCE(u_max, excluded.u_max), COALESCE(excluded.u_max, u_max))",
            "u_high_s": "u_high_s + excluded.u_high_s",
            "limit_s": "limit_s + excluded.limit_s",
        }
        columns = ", ".join(STATS_FIELDS)
        marks = ", ".join("?" * (len(STATS_FIELDS) + 2))
        updates = ", ".join(f"{c} = {merge[c]}" for c in STATS_FIELDS)
        self.db.run(
            f"INSERT INTO daily_stats (sn, day, {columns}) VALUES ({marks}) ON CONFLICT(sn, day) DO UPDATE SET {updates}",
            sn, day.isoformat(), *(stats[c] for c in STATS_FIELDS),
        )

    def flush_all(self) -> None:
        for inv in self.inverters.values():
            self.flush(inv)

    def update_daily(self, sn: str, day: date) -> None:
        start, end = day_bounds(day)
        row = self.db.one(
            """SELECT SUM(COALESCE(pv1, 0) + COALESCE(pv2, 0) + COALESCE(pv_slave, 0)), SUM(ext), SUM(house),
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
        for sn, inv in list(self.inverters.items()):
            # Loaded again from the database when needed; keeps memory small with many (or fake) inverters.
            if not inv.online(now) and inv.bucket is None and not inv.subscribers and inv.connection is None:
                del self.inverters[sn]
        stale = [r["sn"] for r in self.db.q(
            """SELECT sn FROM inverters WHERE last_seen < ? AND sn NOT IN (SELECT sn FROM user_inverters)
                 AND sn NOT IN (SELECT sn FROM pair_requests)""",
            int(now - UNOWNED_KEEP_DAYS * 86400),
        )]
        for sn in stale:
            self.inverters.pop(sn, None)
            for table in ("samples", "daily", "daily_stats", "history_import", "slave_history_days"):
                self.db.run(f"DELETE FROM {table} WHERE sn = ?", sn)  # tables without a foreign key
            self.db.run("DELETE FROM inverters WHERE sn = ?", sn)
        if stale:
            log.info("forgot %d inverters without an account, not seen for %d days", len(stale), UNOWNED_KEEP_DAYS)
        self.db.run("DELETE FROM samples WHERE ts < ?", int(now - config.RETENTION_DAYS * 86400))
        self.db.run("DELETE FROM forecast WHERE ts < ?", int(now - config.RETENTION_DAYS * 86400))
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
            "devices": inv.devices(),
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
            self.last_tick = time.monotonic()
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
