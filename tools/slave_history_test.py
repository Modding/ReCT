"""Test for slave_history.py against a fake slave that answers its logs like a real one.

    python tools/slave_history_test.py
"""

import asyncio
import json
import struct
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

from rctclient.frame import ReceiveFrame, make_frame
from rctclient.registry import REGISTRY
from rctclient.types import Command
from rctclient.utils import encode_value

sys.path.insert(0, str(Path(__file__).resolve().parent))
import slave_history  # noqa: E402

TOOL = Path(__file__).resolve().parent / "slave_history.py"
AHEAD = 7200  # the clock of the slave; all its log times are times of this clock
NOW = int(time.time()) + AHEAD
LOG_FIRST = (NOW // 86400 - 3) * 86400 + 12 * 3600  # the 5-minute log begins at noon three days ago
DAY_ENDS = [(NOW // 86400 - k) * 86400 - 1 for k in range(1, 401)]  # 400 days of day totals
VALUES = {"ea": 500.0, "eb": 0.0, "ebat": -100.0, "soc": 0.25}
store = {"inverter_sn": "0000A000000002", "android_description": "TEST SLAVE",
         "flash_rtc.time_stamp": NOW, "flash_rtc.flag_time_auto_switch": True}
writes = []


def log_answer(name: str, until: int) -> bytes | None:
    """Like the real inverter: 5-minute answers cover the day of `until` up to it, at most
    287 entries; day answers 288 days; no answer at all for times before the oldest entry."""
    kind, key = name.split(".")[1].split("_", 1)
    key = key[: -len("_log_ts")]
    if kind == "minutes":
        if until < LOG_FIRST:
            return None
        day0 = until // 86400 * 86400
        points = [(t, VALUES[key]) for t in range(LOG_FIRST, NOW + 1, 300) if day0 <= t <= until][-287:]
    else:
        points = [(t, 1000.0) for t in DAY_ENDS if t <= until][:288]
        if not points:
            return None
    return struct.pack(">I", until) + b"".join(struct.pack(">If", t, v) for t, v in points)


async def handle(reader, writer):
    frame = ReceiveFrame()
    try:
        while data := await reader.read(4096):
            buf = memoryview(data)
            while buf:
                try:
                    used = frame.consume(buf)
                except Exception as exc:
                    used = getattr(exc, "consumed_bytes", 0) or 1
                    frame = ReceiveFrame()
                else:
                    if frame.complete():
                        info = REGISTRY.get_by_id(frame.id)
                        if frame.command == Command.READ and info.name in store:
                            payload = encode_value(info.response_data_type, store[info.name])
                            writer.write(make_frame(command=Command.RESPONSE, id=info.object_id, payload=payload))
                        elif frame.command == Command.WRITE:
                            writes.append(info.name)
                            until = struct.unpack(">i", bytes(frame.data))[0]
                            # an answer to another client first, as the real inverter sends to all connections
                            for answer in (log_answer(info.name, until - 3600), log_answer(info.name, until)):
                                if answer is not None:
                                    writer.write(make_frame(command=Command.LONG_RESPONSE, id=info.object_id, payload=answer))
                        frame = ReceiveFrame()
                    elif not used:
                        break
                buf = buf[used:]
    except ConnectionError:
        pass
    finally:
        writer.close()


def start_fake() -> int:
    loop = asyncio.new_event_loop()
    server = loop.run_until_complete(asyncio.start_server(handle, "127.0.0.1", 0))
    threading.Thread(target=loop.run_forever, daemon=True).start()
    return server.sockets[0].getsockname()[1]


failed = False


def check(cond, msg):
    global failed
    print(("OK   " if cond else "FAIL ") + msg)
    failed |= not cond


def main() -> int:
    port = start_fake()
    work = tempfile.mkdtemp()
    cmd = [sys.executable, str(TOOL), "127.0.0.1", "--inverter-port", str(port), "--lang", "en", "--timeout", "0.3"]
    r = subprocess.run(cmd, capture_output=True, text=True, cwd=work, timeout=120)
    check(r.returncode == 0, f"tool ran {r.stdout[-300:]} {r.stderr[-300:]}")
    check(writes and set(writes) <= set(slave_history.LOG_IDS), f"only log requests written {set(writes)}")
    path = Path(work) / "rect-slave-history-0000A000000002.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    m = data["minutes"]
    expected = list(range(LOG_FIRST, NOW // 300 * 300 + 1, 300))
    check(data["format"] == "rect-slave-history" and data["version"] == 2 and data["sn"] == "0000A000000002", "file header")
    clock = data["clock"]
    check(clock["time"] == NOW and abs(clock["at"] + AHEAD - NOW) < 60 and clock["dst"] is True, f"clock of the slave {clock}")
    check(m["step"] == 300 and m["start"] == LOG_FIRST and len(m["pv1"]) == len(expected), f"all 5-minute entries ({len(m['pv1'])} of {len(expected)})")
    check(all(v == 500.0 for v in m["pv1"]) and all(v == -100.0 for v in m["battery"]) and all(v == 0.25 for v in m["soc"]),
          "values in place, no gaps")
    check(len(data["days"]["pv1"]) == 400 and set(data["days"]["pv1"].values()) == {1000.0}, f"day totals ({len(data['days']['pv1'])})")
    try:
        slave_history.log_request(REGISTRY.get_by_name("wifi.server_ip").object_id, 0)
        check(False, "log requests only to log ids")
    except ValueError:
        check(True, "log requests only to log ids")
    print("FAILED" if failed else "ALL OK")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
