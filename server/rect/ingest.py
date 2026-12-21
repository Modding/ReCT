"""TCP 8899: accepts the portal connection of the inverters.

The inverter pushes RESPONSE frames on its own. Sent back are READ requests for
the master/slave values in POLL_NAMES, which the master does not push, plant
READ requests for the PV power of the slaves (see on_frame), and the requests
of the history import (history.py): WRITE frames carrying a timestamp, only to
the inverter's log ids. No setting of the inverter is ever written.
Values that arrive before inverter_sn (sent every ~30 s) are held per
connection until the serial number identifies the inverter.
"""

import asyncio
import logging
import time

from rctclient.frame import ReceiveFrame, make_frame
from rctclient.registry import REGISTRY
from rctclient.types import Command, FrameType
from rctclient.utils import decode_value

from . import history
from .live import SLAVE_DATA, SLAVE_PV_NAMES, SN_RE, Hub, clean, is_excluded

log = logging.getLogger("rect.ingest")

FIRST_FRAME_TIMEOUT_S = 60  # scanners send no valid frame; drop them
IDLE_TIMEOUT_S = 900
MAX_PENDING = 500
MAX_CONNECTIONS_PER_IP = 10
MAX_CONNECTIONS = 1000
POLL_INTERVAL_S = 20
POLL_NAMES = ("net.n_slaves", SLAVE_DATA, "net.slave_p_total", "net.soc_av")
# Built once from READ frames only.
POLL_REQUEST = b"".join(make_frame(Command.READ, REGISTRY.get_by_name(n).object_id) for n in POLL_NAMES)
SLAVE_PV_IDS = {REGISTRY.get_by_name(n).object_id: index for index, n in enumerate(SLAVE_PV_NAMES)}
PLANT_ANSWER_S = 2.0  # a slave answers within a second


def plant_read(object_id: int, address: int) -> bytes:
    """A READ for one slave, which the master forwards to the slave with this net.id."""
    return make_frame(Command.PLANT_READ, object_id, address=address, frame_type=FrameType.PLANT)


_open: dict[str, int] = {}  # open connections per peer IP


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
        self.importer: asyncio.Task | None = None
        self._log_waiter: tuple[int, int, asyncio.Future] | None = None  # object id, timestamp, answer
        self._log_lock = asyncio.Lock()
        # object id -> (slave asked, deadline, slaves still to ask in this round)
        self._plant_waiters: dict[int, tuple[str, float, list[tuple[str, int]]]] = {}

    async def read_log(self, object_id: int, ts: int) -> dict[int, float]:
        """Asks one inverter log for its entries up to ts; one request at a time."""
        async with self._log_lock:
            future = asyncio.get_running_loop().create_future()
            self._log_waiter = (object_id, int(ts), future)
            try:
                self.writer.write(history.log_request(object_id, ts))
                await self.writer.drain()
                return await asyncio.wait_for(future, history.REQUEST_TIMEOUT_S)
            except asyncio.TimeoutError:
                log.warning(
                    "%s: no answer to %s within %d s",
                    self.name(), REGISTRY.get_by_id(object_id).name, history.REQUEST_TIMEOUT_S,
                )
                raise
            finally:
                self._log_waiter = None

    def name(self) -> str:
        return self.inverter.sn if self.inverter else self.peer

    def start_import(self) -> None:
        """Starts the history import when an admin asked for it, also on a long-open connection."""
        if self.inverter and (self.importer is None or self.importer.done()) and history.requested(self.hub, self.inverter.sn):
            self.importer = asyncio.create_task(history.run(self.read_log, self.hub, self.inverter))

    async def poll(self) -> None:
        try:
            while True:
                self.start_import()
                self.writer.write(POLL_REQUEST)
                await self.writer.drain()
                await asyncio.sleep(POLL_INTERVAL_S)
        except (ConnectionError, OSError):
            pass

    async def run(self) -> None:
        if _open.get(self.peer, 0) >= MAX_CONNECTIONS_PER_IP or sum(_open.values()) >= MAX_CONNECTIONS:
            self.writer.close()
            return
        _open[self.peer] = _open.get(self.peer, 0) + 1
        try:
            await self._serve()
        finally:
            _open[self.peer] -= 1
            if not _open[self.peer]:
                del _open[self.peer]

    async def _serve(self) -> None:
        frame = ReceiveFrame()
        poller = None
        started = time.monotonic()
        reason = "closed by the inverter"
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
                            if poller is None:  # a real inverter, not a scanner
                                poller = asyncio.create_task(self.poll())
                            self.on_frame(frame)
                            frame = ReceiveFrame()
                        elif not used:
                            break
                    buf = buf[used:]
        except asyncio.TimeoutError:
            reason = "no data received"
        except (ConnectionError, OSError) as exc:
            reason = type(exc).__name__
        finally:
            if poller:
                poller.cancel()
            if self.importer:
                self.importer.cancel()
            self.writer.close()
            if self.inverter:
                log.info(
                    "%s: connection ended after %d s, %d frames (%s)",
                    self.name(), time.monotonic() - started, self.valid_frames, reason,
                )

    def on_frame(self, frame: ReceiveFrame) -> None:
        if self.inverter:
            self.inverter.touch()
        if frame.command not in (Command.RESPONSE, Command.LONG_RESPONSE):
            return
        if frame.id in history.ALLOWED_IDS:
            waiter, data = self._log_waiter, bytes(frame.data)
            # only the answer to our own request: the inverter also sends us answers to other clients
            if waiter and waiter[0] == frame.id and waiter[1] == history.log_header(data) and not waiter[2].done():
                waiter[2].set_result(history.decode_log(data))
            return
        try:
            info = REGISTRY.get_by_id(frame.id)
        except KeyError:
            return
        if is_excluded(info.name):
            return
        if info.name == SLAVE_DATA:
            value = bytes(frame.data)  # no data type in the registry; parsed in live.py
        else:
            try:
                value = decode_value(info.response_data_type, frame.data)
            except Exception:
                return
        if frame.id in SLAVE_PV_IDS and self.slave_answer(frame.id, value):
            return
        if info.name == "inverter_sn":
            self.identify(value)
        elif self.inverter:
            self.inverter.update(info.name, value)
            if frame.id in SLAVE_PV_IDS:
                self.ask_slaves(frame.id)
        elif len(self.pending) < MAX_PENDING:
            self.pending[info.name] = value

    # The master forwards plant READs to its slaves, and their answers come back as
    # plain RESPONSE frames without an address, like the master's own values of the
    # same id. So the slaves are asked right after the master pushed that id: its
    # next push of it follows about 30 s later, and a RESPONSE for the id until the
    # deadline is the slave's answer. Slaves are asked one after another.

    def ask_slaves(self, object_id: int) -> None:
        if object_id in self._plant_waiters or not self.inverter:
            return
        targets = [(s["sn"], s["address"]) for s in self.inverter.fresh_slaves() if s.get("address")]
        self._ask_next(object_id, targets)

    def _ask_next(self, object_id: int, targets: list[tuple[str, int]]) -> None:
        if not targets:
            return
        (sn, address), rest = targets[0], targets[1:]
        self._plant_waiters[object_id] = (sn, time.monotonic() + PLANT_ANSWER_S, rest)
        self.writer.write(plant_read(object_id, address))

    def slave_answer(self, object_id: int, value) -> bool:
        """True if the frame is a slave's answer; then it is taken, not given to the master."""
        waiter = self._plant_waiters.pop(object_id, None)
        if not waiter:
            return False
        sn, deadline, rest = waiter
        if time.monotonic() > deadline:
            return False  # no answer in time: this is the master's next value
        if self.inverter:
            self.inverter.update_slave_pv(sn, SLAVE_PV_IDS[object_id], value)
        self._ask_next(object_id, rest)
        return True

    def identify(self, value) -> None:
        sn = clean(value) if isinstance(value, str) else ""
        if self.inverter or not sn or not SN_RE.match(sn):
            return
        self.inverter = self.hub.attach(sn, self.peer)
        for name, pending_value in self.pending.items():
            self.inverter.update(name, pending_value)
        self.pending.clear()
        self.start_import()
