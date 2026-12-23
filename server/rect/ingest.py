"""TCP 8899: accepts the portal connection of the inverters.

The inverter pushes RESPONSE frames on its own. Sent back are READ requests for
the master/slave values in POLL_NAMES, which the master does not push, plant
READ requests for the PV power of the slaves (see on_frame), and the requests
of the history import (history.py): WRITE frames carrying a timestamp, only to
the inverter's log ids. No setting of the inverter is ever written.
Values that arrive before inverter_sn (sent every ~30 s) are held per
connection until the serial number identifies the inverter.

The protocol has no authentication: anyone can connect and claim a serial
number. So each inverter takes values from one connection at a time (a second
one from another address is refused), new serial numbers per address are
limited, and connections that send garbage, too much data or nothing useful
are dropped.
"""

import asyncio
import logging
import time

from rctclient.frame import ReceiveFrame, make_frame
from rctclient.registry import REGISTRY
from rctclient.types import Command, FrameType
from rctclient.utils import decode_value

from . import auth, history
from .live import CLOCK, CLOCK_DST, SLAVE_DATA, SLAVE_PV_NAMES, SN_RE, Hub, clean, is_excluded

log = logging.getLogger("rect.ingest")

FIRST_FRAME_TIMEOUT_S = 30  # scanners send no valid frame; drop them
IDENTIFY_TIMEOUT_S = 120  # a real inverter sends its serial number every ~30 s
IDLE_TIMEOUT_S = 300  # a real inverter sends every few seconds
MAX_BYTES_PER_MIN = 256 * 1024  # a real inverter sends a few kB per minute
MAX_FRAME_BYTES = 8 * 1024  # the largest real frames (log answers) have ~2.3 kB
MAX_WRITE_BUFFER = 64 * 1024  # a peer that does not read is dropped
MAX_ERRORS = 50  # broken frames beyond the valid ones
NEW_INVERTERS_PER_IP = 3  # new serial numbers per address and day
MAX_PENDING = 500
MAX_CONNECTIONS_PER_IP = 10
MAX_CONNECTIONS = 1000
POLL_INTERVAL_S = 20
POLL_NAMES = ("net.n_slaves", SLAVE_DATA, "net.slave_p_total", "net.soc_av")
# Built once from READ frames only.
POLL_REQUEST = b"".join(make_frame(Command.READ, REGISTRY.get_by_name(n).object_id) for n in POLL_NAMES)
# The clock last: its answer starts what waits for it.
CLOCK_REQUEST = b"".join(make_frame(Command.READ, REGISTRY.get_by_name(n).object_id) for n in (CLOCK_DST, CLOCK))
CLOCK_EVERY = 15  # polls: every 5 minutes, and at the start of each connection
SLAVE_PV_IDS = {REGISTRY.get_by_name(n).object_id: index for index, n in enumerate(SLAVE_PV_NAMES)}
PLANT_ANSWER_S = 2.0  # a slave answers within a second


def plant_read(object_id: int, address: int) -> bytes:
    """A READ for one slave, which the master forwards to the slave with this net.id."""
    return make_frame(Command.PLANT_READ, object_id, address=address, frame_type=FrameType.PLANT)


_open: dict[str, int] = {}  # open connections per peer IP
new_inverter_limiter = auth.Limiter(NEW_INVERTERS_PER_IP, 86400)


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
        self._clock_logged = False
        self.closed = ""  # set to a reason to end the connection

    def send(self, data: bytes) -> None:
        """Writes to the inverter; a peer that does not read is dropped instead of filling memory."""
        transport = self.writer.transport
        if transport.get_write_buffer_size() > MAX_WRITE_BUFFER:
            self.closed = "peer does not read"
            transport.abort()
            return
        self.writer.write(data)

    async def read_log(self, object_id: int, ts: int) -> dict[int, float]:
        """Asks one inverter log for its entries up to ts; one request at a time."""
        async with self._log_lock:
            future = asyncio.get_running_loop().create_future()
            self._log_waiter = (object_id, int(ts), future)
            try:
                self.send(history.log_request(object_id, ts))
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
        """Starts the history import when an admin asked for it, also on a long-open connection,
        and otherwise fills gaps of the last days (e.g. after the server was down)."""
        inv = self.inverter
        if inv is None or (self.importer is not None and not self.importer.done()):
            return
        clock = inv.log_clock()  # needed to read the log times
        if clock is None:
            return
        if not self._clock_logged:
            self._clock_logged = True
            log.info("%s: inverter clock is %+.2f h from UTC, %s daylight saving time%s", inv.sn, clock.offset / 3600,
                     "with" if clock.dst else "without",
                     "" if clock.plausible else "; not set, history import and gap filling paused")
        if not clock.plausible or not inv.registered:
            return
        if not history.times_correct(self.hub, inv.sn):
            if history.may_retry(inv.sn):
                self.importer = asyncio.create_task(history.correct_times(self.hub, inv.sn, clock))
        elif history.requested(self.hub, inv.sn):
            self.importer = asyncio.create_task(history.run(self.read_log, self.hub, inv, clock))
        elif history.gaps_due(self.hub, inv):
            self.importer = asyncio.create_task(history.fill_gaps(history.in_utc(self.read_log, clock), self.hub, inv))

    async def poll(self) -> None:
        polls = 0
        try:
            while True:
                self.start_import()
                self.send(POLL_REQUEST if polls % CLOCK_EVERY else POLL_REQUEST + CLOCK_REQUEST)
                polls += 1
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

    def _deadline(self, started: float, last_valid: float) -> float:
        """Absolute time by which the next useful thing must arrive (not reset by garbage)."""
        if not self.valid_frames:
            return started + FIRST_FRAME_TIMEOUT_S
        if not self.inverter:
            return min(started + IDENTIFY_TIMEOUT_S, last_valid + IDLE_TIMEOUT_S)
        return last_valid + IDLE_TIMEOUT_S

    async def _serve(self) -> None:
        frame = ReceiveFrame()
        poller = None
        started = last_valid = time.monotonic()
        window, window_bytes, errors = started, 0, 0
        reason = "closed by the inverter"
        try:
            while True:
                timeout = self._deadline(started, last_valid) - time.monotonic()
                if timeout <= 0:
                    raise asyncio.TimeoutError
                data = await asyncio.wait_for(self.reader.read(4096), timeout)
                if not data:
                    break
                now = time.monotonic()
                if now - window > 60:
                    window, window_bytes = now, 0
                window_bytes += len(data)
                if window_bytes > MAX_BYTES_PER_MIN:
                    reason = "too much data"
                    break
                buf = memoryview(data)
                while buf:
                    try:
                        used = frame.consume(buf)
                    except Exception as exc:  # CRC mismatch, unknown command, ...
                        used = getattr(exc, "consumed_bytes", 0) or 1
                        frame = ReceiveFrame()
                        errors += 1
                    else:
                        if frame.complete():
                            if len(frame.data) <= MAX_FRAME_BYTES:
                                self.valid_frames += 1
                                last_valid = time.monotonic()
                                if poller is None:  # a real inverter, not a scanner
                                    poller = asyncio.create_task(self.poll())
                                self.on_frame(frame)
                            frame = ReceiveFrame()
                        elif not used:
                            break
                    buf = buf[used:]
                if errors > self.valid_frames + MAX_ERRORS:
                    reason = "too many broken frames"
                    break
                if self.closed:
                    reason = self.closed
                    break
        except asyncio.TimeoutError:
            reason = "no data received"
        except (ConnectionError, OSError) as exc:
            reason = type(exc).__name__
        finally:
            if poller:
                poller.cancel()
            if self.importer and not self.importer.done():
                self.importer.cancel()
                history.next_gap_check.pop(self.inverter.sn, None)  # the next connection checks right away
            self.writer.close()
            if self.inverter and self.inverter.connection is self:
                self.inverter.connection = None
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
            elif info.name == CLOCK:
                self.start_import()  # may have waited for the clock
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
        self.send(plant_read(object_id, address))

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
        known = self.hub.get(sn)
        if known is None:
            if new_inverter_limiter.blocked(self.peer):
                log.warning("%s: too many new serial numbers from this address, %s refused", self.peer, sn)
                self.closed = "too many new serial numbers"
                return
            new_inverter_limiter.fail(self.peer)
        other = known.connection if known else None
        if other is not None and not other.closed:
            if other.peer != self.peer:
                # Values of one inverter come from one connection. A second one from another
                # address is refused: someone else may claim this serial number.
                log.warning("%s: second connection from %s refused (connected from %s)", sn, self.peer, other.peer)
                self.closed = "serial number already connected from another address"
                return
            other.closed = "replaced by a new connection"  # the inverter reconnected; the old socket is stale
            other.writer.transport.abort()
        inv = self.hub.attach(sn, self.peer)
        if inv is None:  # too many unknown inverters at once
            self.closed = "too many unregistered inverters"
            return
        self.inverter = inv
        inv.connection = self
        for name, pending_value in self.pending.items():
            self.inverter.update(name, pending_value)
        self.pending.clear()
        self.start_import()
