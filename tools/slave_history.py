#!/usr/bin/env python3
"""Read the stored history of a slave inverter for upload to ReCT.

ReCT is an independent community open-source project and is not affiliated with
RCT Power GmbH. Use this tool at your own risk: no liability or warranty of any kind.

In master/slave systems only the master connects to ReCT, and the master does
not pass the logs of its slaves on. Run this tool once on a computer in the same
network as the slave (Windows, macOS or Linux, Python 3.9 or newer):

    pip install -r requirements.txt
    python slave_history.py 192.168.1.51

It writes rect-slave-history-<serial>.json. Upload that file in ReCT under
Administration, Systems, "Upload slave history" of the master.

The tool changes no setting. It sends READ requests and log requests: a log is
read by writing a timestamp to one of the log ids in LOG_IDS, which selects the
entries to send and changes nothing else. No other value is ever written.
"""

from __future__ import annotations

import argparse
import json
import locale
import os
import socket
import struct
import sys
import time
from datetime import datetime, timezone

from rctclient.frame import ReceiveFrame, make_frame
from rctclient.registry import REGISTRY
from rctclient.types import Command
from rctclient.utils import decode_value

PORT = 8899
TIMEOUT_S = 5.0
ATTEMPTS = 2
STEP = 300  # 5-minute log
EMPTY_DAYS_STOP = 2  # the 5-minute log ends after this many days without entries
MAX_DAY_PAGES = 40  # 288 days each
MIN_TS = int(datetime(2015, 1, 1, tzinfo=timezone.utc).timestamp())  # unset entries carry the year 2000
FORMAT, VERSION = "rect-slave-history", 2
CLOCK, CLOCK_DST = "flash_rtc.time_stamp", "flash_rtc.flag_time_auto_switch"

MINUTE_LOGS = {
    "pv1": "logger.minutes_ea_log_ts",
    "pv2": "logger.minutes_eb_log_ts",
    "battery": "logger.minutes_ebat_log_ts",  # > 0 discharging
    "soc": "logger.minutes_soc_log_ts",  # 0..1
}
DAY_LOGS = {"pv1": "logger.day_ea_log_ts", "pv2": "logger.day_eb_log_ts"}
# The only ids this tool ever writes to, and only a timestamp.
LOG_IDS = {name: REGISTRY.get_by_name(name).object_id for name in (*MINUTE_LOGS.values(), *DAY_LOGS.values())}

TEXT = {
    "en": {
        "disclaimer": (
            "ReCT is an independent community open-source project, not affiliated with RCT Power GmbH.\n"
            "Use at your own risk. No liability or warranty of any kind. This tool changes no setting."
        ),
        "connecting": "Connecting to {host}:{port} …",
        "no_answer": "The inverter did not answer for {name}.",
        "device": "Inverter {sn} ({name})",
        "minutes": "5-minute log, {day}: {count} values",
        "minutes_end": "5-minute log ends before {day}.",
        "days": "Day log {name}: {count} days",
        "written": "Written: {path}\nUpload it in ReCT: Administration, Systems, \"Upload slave history\" of the master.",
        "empty": "The inverter returned no log entries. Nothing written.",
    },
    "de": {
        "disclaimer": (
            "ReCT ist ein unabhängiges Community-Open-Source-Projekt ohne Verbindung zur RCT Power GmbH.\n"
            "Nutzung auf eigene Gefahr. Keinerlei Haftung oder Gewährleistung. Das Werkzeug ändert keine Einstellung."
        ),
        "connecting": "Verbinde mit {host}:{port} …",
        "no_answer": "Der Wechselrichter hat auf {name} nicht geantwortet.",
        "device": "Wechselrichter {sn} ({name})",
        "minutes": "5-Minuten-Log, {day}: {count} Werte",
        "minutes_end": "Das 5-Minuten-Log endet vor dem {day}.",
        "days": "Tages-Log {name}: {count} Tage",
        "written": "Geschrieben: {path}\nHochladen in ReCT: Verwaltung, Anlagen, „Slave-Historie hochladen“ beim Master.",
        "empty": "Der Wechselrichter hat keine Log-Einträge geliefert. Nichts geschrieben.",
    },
}


def default_language() -> str:
    tag = os.environ.get("LANG") or (locale.getlocale()[0] or "")
    return "de" if tag.lower().startswith(("de", "german")) else "en"


def log_request(object_id: int, ts: int) -> bytes:
    """The WRITE frame that asks a log for its entries up to ts."""
    if object_id not in LOG_IDS.values():
        raise ValueError(f"not a log id: {object_id:#x}")
    return make_frame(command=Command.WRITE, id=object_id, payload=struct.pack(">i", int(ts)))


def decode_log(data: bytes) -> dict[int, float]:
    """A log answer: the request's timestamp, then (uint32 timestamp, float) pairs. The
    times are those of the inverter's clock, not UTC; ReCT converts them on upload."""
    out = {}
    for offset in range(4, len(data) - 7, 8):
        ts, value = struct.unpack_from(">If", data, offset)
        if ts >= MIN_TS and value == value and abs(value) != float("inf"):
            out[ts] = value
    return out


class Inverter:
    """Request/response over the RCT serial protocol. The device also sends unrelated
    frames, and answers to other clients; they are skipped until the expected answer arrives."""

    def __init__(self, host: str, port: int, timeout: float = TIMEOUT_S):
        self.timeout = timeout
        self.sock = socket.create_connection((host, port), timeout=timeout)

    def close(self) -> None:
        self.sock.close()

    def read(self, name: str):
        info = REGISTRY.get_by_name(name)
        self.sock.sendall(make_frame(command=Command.READ, id=info.object_id))
        data = self._answer(info.object_id, lambda d: True)
        return None if data is None else decode_value(info.response_data_type, data)

    def read_log(self, name: str, ts: int) -> dict[int, float] | None:
        """Entries of one log up to ts; None if the inverter does not answer, which it
        does for times before the oldest entry of the log."""
        object_id = LOG_IDS[name]
        for _ in range(ATTEMPTS):
            self.sock.sendall(log_request(object_id, ts))
            # only the answer to this request: the header repeats its timestamp
            data = self._answer(object_id, lambda d: len(d) >= 4 and struct.unpack_from(">I", d)[0] == ts & 0xFFFFFFFF)
            if data is not None:
                return decode_log(data)
        return None

    def _answer(self, object_id: int, matches) -> bytes | None:
        deadline = time.monotonic() + self.timeout
        frame = ReceiveFrame()
        while time.monotonic() < deadline:
            self.sock.settimeout(max(0.1, deadline - time.monotonic()))
            try:
                data = self.sock.recv(16384)
            except socket.timeout:
                break
            if not data:
                break
            buf = memoryview(data)
            while buf:
                try:
                    used = frame.consume(buf)
                except Exception as exc:  # CRC mismatch, unknown command, ...
                    used = getattr(exc, "consumed_bytes", 0) or 1
                    frame = ReceiveFrame()
                else:
                    if frame.complete():
                        if (frame.id == object_id and frame.command in (Command.RESPONSE, Command.LONG_RESPONSE)
                                and matches(bytes(frame.data))):
                            return bytes(frame.data)
                        frame = ReceiveFrame()
                    elif not used:
                        break
                buf = buf[used:]
        return None


def read_minutes(inverter: Inverter, text: dict, now: int) -> dict[str, dict[int, float]]:
    """All 5-minute entries, one day after the other back from today (now:
    the inverter's clock). An answer covers the day of its timestamp up to that time, at most 287 entries:
    the day up to 23:59:59 gives 00:05 to 23:55, a second request the entry at 00:00."""
    series: dict[str, dict[int, float]] = {key: {} for key in MINUTE_LOGS}
    day = now // 86400 * 86400
    empty = 0
    while empty < EMPTY_DAYS_STOP:
        found = 0
        for key, name in MINUTE_LOGS.items():
            for until in (min(day + 86399, now), day):
                entries = inverter.read_log(name, until)
                if entries is None:
                    if key == "pv1" and until != day:
                        break  # no answer: the log does not reach back to this day
                    continue
                series[key].update({ts: v for ts, v in entries.items() if day <= ts <= day + 86400})
                if key == "pv1":
                    found += len(entries)
            if key == "pv1" and not found:
                break  # nothing logged on this day
        stamp = datetime.fromtimestamp(day, timezone.utc).date().isoformat()
        if found:
            empty = 0
            print(text["minutes"].format(day=stamp, count=found), flush=True)
        else:
            empty += 1
            if empty == EMPTY_DAYS_STOP:
                print(text["minutes_end"].format(day=stamp), flush=True)
        day -= 86400
    return series


def read_days(inverter: Inverter, text: dict, now: int) -> dict[str, dict[str, float]]:
    """Day totals; a day entry at 23:59:59 holds that day."""
    out: dict[str, dict[str, float]] = {}
    for key, name in DAY_LOGS.items():
        totals: dict[str, float] = {}
        ts = now
        for _ in range(MAX_DAY_PAGES):
            entries = inverter.read_log(name, ts)
            if not entries:
                break
            for entry_ts, value in entries.items():
                totals[datetime.fromtimestamp(entry_ts, timezone.utc).date().isoformat()] = round(value, 1)
            ts = min(entries) - 1
        print(text["days"].format(name=name, count=len(totals)), flush=True)
        out[key] = totals
    return out


def to_file(sn: str, name: str, minutes: dict[str, dict[int, float]], days: dict[str, dict[str, float]],
            clock: dict) -> dict:
    """The upload format: 5-minute series as lists on a common time axis, gaps as null."""
    stamps = sorted(ts for series in minutes.values() for ts in series if ts % STEP == 0)
    block: dict = {"step": STEP, "start": stamps[0] if stamps else None}
    for key, series in minutes.items():
        if not stamps:
            block[key] = []
            continue
        values = [None] * ((stamps[-1] - stamps[0]) // STEP + 1)
        for ts, value in series.items():
            if ts % STEP == 0:
                values[(ts - stamps[0]) // STEP] = round(value, 4 if key == "soc" else 1)
        block[key] = values
    return {
        "format": FORMAT,
        "version": VERSION,
        "sn": sn,
        "name": name,
        "created": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "clock": clock,  # for the conversion of the times in "minutes"
        "minutes": block,
        "days": days,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("inverter", help="IP address or host name of the slave inverter")
    parser.add_argument("--out", help="output file (default: rect-slave-history-<serial>.json)")
    parser.add_argument("--inverter-port", type=int, default=PORT, help=argparse.SUPPRESS)
    parser.add_argument("--timeout", type=float, default=TIMEOUT_S, help=argparse.SUPPRESS)
    parser.add_argument("--lang", choices=sorted(TEXT), default=default_language())
    args = parser.parse_args()
    text = TEXT[args.lang]
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(errors="replace")  # consoles without „ or …

    print(text["disclaimer"])
    print()
    print(text["connecting"].format(host=args.inverter, port=args.inverter_port))
    inverter = Inverter(args.inverter, args.inverter_port, args.timeout)
    try:
        sn = inverter.read("inverter_sn")
        if not sn:
            print(text["no_answer"].format(name="inverter_sn"))
            return 1
        name = inverter.read("android_description") or ""
        print(text["device"].format(sn=sn, name=name))
        dst = inverter.read(CLOCK_DST)
        now = inverter.read(CLOCK)
        if not now:
            print(text["no_answer"].format(name=CLOCK))
            return 1
        clock = {"time": now, "at": int(time.time()), "dst": dst is not False}
        minutes = read_minutes(inverter, text, now)
        days = read_days(inverter, text, now)
    finally:
        inverter.close()
    if not any(minutes.values()) and not any(days.values()):
        print(text["empty"])
        return 1
    path = args.out or f"rect-slave-history-{sn}.json"
    with open(path, "w", encoding="utf-8") as f:
        json.dump(to_file(sn, name, minutes, days, clock), f, separators=(",", ":"))
    print()
    print(text["written"].format(path=os.path.abspath(path)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
