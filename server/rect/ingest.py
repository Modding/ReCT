"""TCP 8899: accepts the portal connection of the inverters.

The inverter pushes RESPONSE frames on its own; nothing is ever sent back.
Values that arrive before inverter_sn (sent every ~30 s) are held per
connection until the serial number identifies the inverter.
"""

import asyncio
import logging

from rctclient.frame import ReceiveFrame
from rctclient.registry import REGISTRY
from rctclient.types import Command
from rctclient.utils import decode_value

from .live import SN_RE, Hub, clean, is_excluded

log = logging.getLogger("rect.ingest")

FIRST_FRAME_TIMEOUT_S = 60  # scanners send no valid frame; drop them
IDLE_TIMEOUT_S = 900
MAX_PENDING = 500


class Connection:
    def __init__(self, hub: Hub, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        self.hub = hub
        self.reader = reader
        self.writer = writer
        peer = writer.get_extra_info("peername")
        self.peer = peer[0] if peer else "?"
        self.inverter = None
        self.pending: dict[str, object] = {}
        self.valid_frames = 0

    async def run(self) -> None:
        frame = ReceiveFrame()
        try:
            while True:
                timeout = IDLE_TIMEOUT_S if self.valid_frames else FIRST_FRAME_TIMEOUT_S
                data = await asyncio.wait_for(self.reader.read(4096), timeout)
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
                            self.valid_frames += 1
                            self.on_frame(frame)
                            frame = ReceiveFrame()
                        elif not used:
                            break
                    buf = buf[used:]
        except (asyncio.TimeoutError, ConnectionError, OSError):
            pass
        finally:
            self.writer.close()

    def on_frame(self, frame: ReceiveFrame) -> None:
        if self.inverter:
            self.inverter.touch()
        if frame.command not in (Command.RESPONSE, Command.LONG_RESPONSE):
            return
        try:
            info = REGISTRY.get_by_id(frame.id)
        except KeyError:
            return
        if is_excluded(info.name):
            return
        try:
            value = decode_value(info.response_data_type, frame.data)
        except Exception:
            return
        if info.name == "inverter_sn":
            self.identify(value)
        elif self.inverter:
            self.inverter.update(info.name, value)
        elif len(self.pending) < MAX_PENDING:
            self.pending[info.name] = value

    def identify(self, value) -> None:
        sn = clean(value) if isinstance(value, str) else ""
        if self.inverter or not sn or not SN_RE.match(sn):
            return
        self.inverter = self.hub.attach(sn, self.peer)
        for name, pending_value in self.pending.items():
            self.inverter.update(name, pending_value)
        self.pending.clear()
