"""Test for redirect.py against a fake inverter that also sends unrelated frames, like a real one.

    python tools/redirect_test.py
"""

import asyncio
import json
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

from rctclient.frame import ReceiveFrame, make_frame
from rctclient.registry import REGISTRY
from rctclient.types import Command
from rctclient.utils import decode_value, encode_value

TOOL = Path(__file__).resolve().parent / "redirect.py"
store = {
    "inverter_sn": "0000A000000001",
    "android_description": "TEST DEVICE",
    "wifi.server_ip": "portal.example.net",
    "wifi.server_port": 8899,
    "wifi.connect_to_server": 0,
}
writes = []


async def handle(reader, writer):
    async def noise():
        package = REGISTRY.get_by_name("net.package")
        load = REGISTRY.get_by_name("g_sync.p_ac_load_sum_lp")
        while True:
            writer.write(make_frame(command=Command.WRITE, id=package.object_id, payload=bytes(range(40))))
            writer.write(make_frame(command=Command.RESPONSE, id=load.object_id, payload=encode_value(load.response_data_type, 123.0)))
            writer.write(b"\x2b\x99garbage")
            await asyncio.sleep(0.05)

    task = asyncio.create_task(noise())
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
                            store[info.name] = decode_value(info.request_data_type, frame.data)
                        frame = ReceiveFrame()
                    elif not used:
                        break
                buf = buf[used:]
    except ConnectionError:
        pass
    finally:
        task.cancel()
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


def run(port, workdir, *args, answer=""):
    cmd = [sys.executable, str(TOOL), "127.0.0.1", "--inverter-port", str(port), "--lang", "en", *args]
    return subprocess.run(cmd, input=answer, capture_output=True, text=True, cwd=workdir, timeout=60)


def main() -> int:
    port = start_fake()
    work = tempfile.mkdtemp()

    r = run(port, work, "--show")
    check(r.returncode == 0 and "portal.example.net" in r.stdout and not writes, "show reads only")

    r = run(port, work, "--server", "rect.example.org", answer="no\n")
    check(r.returncode == 1 and not writes, "cancel writes nothing")

    r = run(port, work, "--server", "bad host!")
    check(r.returncode == 2 and not writes, "invalid host rejected")

    r = run(port, work, "--server", "rect.example.org", answer="YES\n")
    check(r.returncode == 0 and store["wifi.server_ip"] == "rect.example.org" and store["wifi.connect_to_server"] == 1,
          "redirect written and verified")
    check(set(writes) <= {"wifi.server_ip", "wifi.server_port", "wifi.connect_to_server"}, f"only portal values written {writes}")
    backups = list(Path(work).glob("rect-backup-0000A000000001-*.json"))
    check(len(backups) == 1 and json.loads(backups[0].read_text())["wifi.server_ip"] == "portal.example.net", "backup saved")

    r = run(port, work, "--server", "rect.example.org", "--yes")
    check(r.returncode == 0 and "Nothing to do" in r.stdout, "second run does nothing")

    r = run(port, work, "--restore", str(backups[0]), answer="YES\n")
    check(r.returncode == 0 and store["wifi.server_ip"] == "portal.example.net" and store["wifi.connect_to_server"] == 0,
          "restore from backup")

    print("FAILED" if failed else "ALL OK")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
