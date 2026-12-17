"""Summarize what the inverter pushed, from the capture logs in /captures.

The .bin dumps carry no timestamps, so this reads the "<<" lines of the .log
files (timestamp + received hex), feeds the bytes through rctclient again and
reports per connection and per object ID. Connections with fewer than
MIN_FRAMES valid frames (internet scanners) are skipped.

Run inside the capture image, without touching the running service:
    docker compose run --rm -v ./capture/analyze.py:/analyze.py capture python /analyze.py
"""

import math
import statistics
import struct
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path

from rctclient.frame import ReceiveFrame
from rctclient.registry import REGISTRY
from rctclient.types import Command
from rctclient.utils import decode_value

CAPTURE_DIR = Path(sys.argv[1] if len(sys.argv) > 1 else "/captures")
MIN_FRAMES = 10
VALUE_COMMANDS = (Command.RESPONSE, Command.LONG_RESPONSE, Command.WRITE, Command.LONG_WRITE)


def read_chunks(log_path: Path):
    """Yield (timestamp, bytes) for every received chunk in a capture log."""
    with open(log_path, encoding="utf-8", errors="replace") as f:
        for line in f:
            parts = line.rstrip("\n").split(" ", 3)
            if len(parts) < 4 or parts[2] != "<<":
                continue
            _, _, hex_part = parts[3].partition(" B ")
            try:
                yield datetime.fromisoformat(parts[0]), bytes.fromhex(hex_part)
            except ValueError:
                continue


def parse_frames(log_path: Path):
    """Return (frames, error_count); frames are (timestamp, ReceiveFrame)."""
    frames, errors = [], 0
    frame = ReceiveFrame()
    for ts, data in read_chunks(log_path):
        buf = memoryview(data)
        while buf:
            try:
                used = frame.consume(buf)
            except Exception as exc:  # CRC mismatch, unknown command, ...
                used = getattr(exc, "consumed_bytes", 0) or 1
                errors += 1
                frame = ReceiveFrame()
            else:
                if frame.complete():
                    frames.append((ts, frame))
                    frame = ReceiveFrame()
            buf = buf[used:]
    return frames, errors


def suspicious(value) -> bool:
    """True for floats that look like a wrong data type (denormals, huge, NaN)."""
    if not isinstance(value, float):
        return False
    if math.isnan(value) or math.isinf(value):
        return True
    return value != 0 and (abs(value) < 1e-30 or abs(value) > 1e12)


def alternatives(data: bytes) -> str:
    """Other readings of 4 bytes, to find the right type for a suspicious value."""
    if len(data) != 4:
        return ""
    i32, u32, f32 = struct.unpack(">i", data)[0], struct.unpack(">I", data)[0], struct.unpack(">f", data)[0]
    return f"int32={i32} uint32={u32} float={f32:g}"


def fmt_value(value) -> str:
    text = repr(value)
    return text if len(text) <= 60 else text[:57] + "..."


def main() -> None:
    logs = sorted(CAPTURE_DIR.glob("*.log"))
    if not logs:
        print(f"no .log files in {CAPTURE_DIR}")
        return

    per_oid = defaultdict(lambda: {"times": [], "lengths": set(), "commands": set(), "last": b""})
    print("== connections ==")
    skipped = 0
    for log in logs:
        frames, errors = parse_frames(log)
        if len(frames) < MIN_FRAMES:
            skipped += 1
            continue
        start, end = frames[0][0], frames[-1][0]
        print(f"{log.stem}: {len(frames)} frames, {errors} errors, "
              f"{start:%Y-%m-%d %H:%M:%S} .. {end:%Y-%m-%d %H:%M:%S} ({end - start})")
        for ts, frame in frames:
            entry = per_oid[frame.id]
            entry["times"].append(ts)
            entry["lengths"].add(len(frame.data))
            entry["commands"].add(frame.command.name)
            entry["last"] = bytes(frame.data)
    print(f"({skipped} connections with < {MIN_FRAMES} frames skipped)")

    print("\n== object IDs ==")
    print("id         count  interval_s  len   commands        name = last value")
    suspects = []
    for oid, entry in sorted(per_oid.items(), key=lambda item: -len(item[1]["times"])):
        times = sorted(entry["times"])
        gaps = [(b - a).total_seconds() for a, b in zip(times, times[1:])]
        interval = f"{statistics.median(gaps):10.1f}" if gaps else "         -"
        try:
            info = REGISTRY.get_by_id(oid)
            name = info.name
        except KeyError:
            info, name = None, "?"
        value_text = ""
        if info and entry["commands"] & {c.name for c in VALUE_COMMANDS}:
            try:
                value = decode_value(info.response_data_type, entry["last"])
                value_text = f" = {fmt_value(value)}"
                if suspicious(value):
                    suspects.append((oid, name, info.response_data_type.name, value, entry["last"]))
            except Exception as exc:
                value_text = f" (decode failed: {exc!r})"
        lengths = ",".join(str(n) for n in sorted(entry["lengths"]))
        commands = ",".join(sorted(entry["commands"]))
        print(f"0x{oid:08X} {len(times):6d} {interval} {lengths:>5} {commands:15} {name}{value_text}")

    if suspects:
        print("\n== suspicious values (probably wrong data type) ==")
        for oid, name, dtype, value, data in suspects:
            print(f"0x{oid:08X} {name} [{dtype}] = {value!r}  raw={data.hex(' ')}  {alternatives(data)}")


if __name__ == "__main__":
    main()
