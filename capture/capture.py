"""Listen on TCP 8899 for the inverter's portal connection and record everything.

Every connection gets a raw dump (<stamp>_<ip>_<port>.bin) and a readable log
(<stamp>_<ip>_<port>.log) in /captures. Received bytes are also decoded as RCT
frames with rctclient, passively.

With READ_ENABLED=true the service sends READ requests for a few values over the
same connection. Only Command.READ is ever sent; there is no write path.
"""

import asyncio
import os
from datetime import datetime, timezone
from pathlib import Path

from rctclient.frame import ReceiveFrame, make_frame
from rctclient.registry import REGISTRY
from rctclient.types import Command
from rctclient.utils import decode_value

PORT = 8899
CAPTURE_DIR = Path("/captures")
READ_ENABLED = os.environ.get("READ_ENABLED", "false").lower() == "true"
READ_INTERVAL_S = 10
READ_NAMES = [
    "battery.soc",
    "g_sync.p_ac_grid_sum_lp",
    "g_sync.p_ac_load_sum_lp",
    "g_sync.p_acc_lp",
    "dc_conv.dc_conv_struct[0].p_dc",
    "dc_conv.dc_conv_struct[1].p_dc",
]


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


class Connection:
    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        self.reader = reader
        self.writer = writer
        ip, port = writer.get_extra_info("peername")[:2]
        self.peer = f"{ip}:{port}"
        stem = f"{datetime.now(timezone.utc):%Y%m%d-%H%M%S}_{ip}_{port}"
        CAPTURE_DIR.mkdir(parents=True, exist_ok=True)
        self.raw = open(CAPTURE_DIR / f"{stem}.bin", "ab")
        self.log_file = open(CAPTURE_DIR / f"{stem}.log", "a", encoding="utf-8")
        self.frame = ReceiveFrame()

    def log(self, text: str) -> None:
        line = f"{now()} {self.peer} {text}"
        print(line)
        self.log_file.write(line + "\n")
        self.log_file.flush()

    def on_received(self, data: bytes) -> None:
        self.raw.write(data)
        self.raw.flush()
        self.log(f"<< {len(data)} B {data.hex(' ')}")
        self.decode(data)

    def decode(self, data: bytes) -> None:
        buf = memoryview(data)
        while buf:
            try:
                used = self.frame.consume(buf)
            except Exception as exc:  # CRC mismatch, unknown command, ...
                used = getattr(exc, "consumed_bytes", 0) or 1
                self.log(f"   frame error: {exc!r}")
                self.frame = ReceiveFrame()
            else:
                if self.frame.complete():
                    self.log_frame(self.frame)
                    self.frame = ReceiveFrame()
            buf = buf[used:]

    def log_frame(self, frame: ReceiveFrame) -> None:
        try:
            info = REGISTRY.get_by_id(frame.id)
            name = info.name
        except KeyError:
            info, name = None, "?"
        value = ""
        if info and frame.command in (Command.RESPONSE, Command.LONG_RESPONSE):
            try:
                value = f" = {decode_value(info.response_data_type, frame.data)!r}"
            except Exception as exc:
                value = f" (decode failed: {exc!r})"
        self.log(f"   frame {frame.command.name} id=0x{frame.id:08X} {name}{value}")

    async def poll_reads(self) -> None:
        ids = []
        for name in READ_NAMES:
            try:
                ids.append(REGISTRY.get_by_name(name).object_id)
            except KeyError:
                self.log(f"   unknown OID name skipped: {name}")
        while True:
            for oid in ids:
                request = make_frame(command=Command.READ, id=oid)
                self.log(f">> {len(request)} B {request.hex(' ')}")
                self.writer.write(request)
            await self.writer.drain()
            await asyncio.sleep(READ_INTERVAL_S)

    async def run(self) -> None:
        self.log("connected")
        poller = asyncio.create_task(self.poll_reads()) if READ_ENABLED else None
        try:
            while data := await self.reader.read(4096):
                self.on_received(data)
        except (ConnectionError, OSError) as exc:
            self.log(f"connection error: {exc!r}")
        finally:
            if poller:
                poller.cancel()
            self.log("disconnected")
            self.writer.close()
            self.raw.close()
            self.log_file.close()


async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    await Connection(reader, writer).run()


async def main() -> None:
    server = await asyncio.start_server(handle, "0.0.0.0", PORT)
    print(f"{now()} listening on :{PORT}, READ_ENABLED={READ_ENABLED}")
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(main())
