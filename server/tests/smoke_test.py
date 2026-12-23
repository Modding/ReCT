"""Smoke test for the ReCT server: feed synthetic frames, then exercise the API."""

import asyncio
import json
import os
import sys
import struct
import tempfile
import threading
import time
from datetime import date, datetime
from pathlib import Path

tmp = tempfile.mkdtemp()
os.environ.update(DATA_DIR=tmp, ADMIN_PASSWORD="adminpass1", COOKIE_SECURE="false", ALLOW_REGISTRATION="true")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from aiohttp.test_utils import TestClient, TestServer  # noqa: E402
from rctclient.frame import make_frame  # noqa: E402
from rctclient.registry import REGISTRY  # noqa: E402
from rctclient.types import Command  # noqa: E402
from rctclient.utils import encode_value  # noqa: E402

from rect import apikeys, backup, config, live, plant  # noqa: E402
from rect.__main__ import adopt_old_data, bootstrap_admin, watchdog  # noqa: E402
from rect.db import Database  # noqa: E402
from rect.ingest import Connection  # noqa: E402
from rect.web import export_limiter, login_limiter, make_app  # noqa: E402

VALUES = {
    "battery.soc": 0.65,
    "g_sync.p_ac_load_sum_lp": -261.0,
    "g_sync.p_ac_grid_sum_lp": -68.0,
    "g_sync.p_acc_lp": -840.0,
    "io_board.s0_external_power": 961.0,
    "energy.e_ext_total": 6304241.0,
    "dc_conv.dc_conv_struct[0].p_dc_lp": 710.0,
    "dc_conv.dc_conv_struct[1].p_dc_lp": 5.6e-45,
    "energy.e_grid_feed_total": -5.2e20,
    "fault[0].flt": 0,
    "fault[2].flt": 0b1001,
    "battery.bms_sn": "0000B000000001",
    "battery.module_sn[0]": "0000C000000001",
    "android_description": "TEST MASTER",
    "wifi.password": "secret",
    "net.n_slaves": 1,
    "net.soc_av": 0.19,
    "inverter_sn": "0000A000000001",
}


def slave_record(net_id: int, name: str, ac: float, battery: float, soc: float, firmware: str, serial: str) -> bytes:
    """One 108-byte entry of net.slave_data (little-endian), as the master reports it."""
    rec = bytearray(108)
    struct.pack_into("<I", rec, 0, net_id)
    rec[4:4 + len(name)] = name.encode()
    struct.pack_into("<fff", rec, 28, ac, battery, soc)
    rec[48:48 + len(firmware)] = firmware.encode()
    rec[64:64 + len(serial)] = serial.encode()
    return bytes(rec)


SLAVE_RAW = slave_record(0x12345678, "TEST SLAVE", 924.25, 60.5, 0.1875, "2.3.5689", "0000A000000002")
# The master lists itself in net.slave_data too, alternating with the slaves.
MASTER_RAW = slave_record(0x87654321, "TEST MASTER", 1500.0, -840.0, 0.19, "2.3.5689", "0000A000000001")
SLAVE_PV = 924.25 - 60.5  # AC power minus battery discharge


def frames() -> bytes:
    out = b""
    for name, value in VALUES.items():
        info = REGISTRY.get_by_name(name)
        out += make_frame(Command.RESPONSE, info.object_id, encode_value(info.response_data_type, value))
    info = REGISTRY.get_by_name("net.slave_data")
    out += make_frame(Command.RESPONSE, info.object_id, SLAVE_RAW)
    out += b"GET / HTTP/1.1\r\n\r\n"  # garbage must be skipped
    return out


def check(cond, msg):
    print(("OK   " if cond else "FAIL ") + msg)
    if not cond:
        check.failed = True


check.failed = False


async def main():
    db = Database(config.DATA_DIR / "rect.db")
    bootstrap_admin(db)
    hub = live.Hub(db)

    # ingest via a real TCP connection
    server = await asyncio.start_server(lambda r, w: Connection(hub, r, w).run(), "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    client_reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(frames())
    await writer.drain()
    await asyncio.sleep(0.3)

    sent = await asyncio.wait_for(client_reader.read(4096), 2)
    from rctclient.frame import ReceiveFrame
    got, buf, fr = [], memoryview(sent), ReceiveFrame()
    while buf:
        used = fr.consume(buf)
        if fr.complete():
            got.append((fr.command, REGISTRY.get_by_id(fr.id).name)); fr = ReceiveFrame()
        buf = buf[used:]
    check(got and all(c == Command.READ for c, _ in got), f"server sends only READ: {got}")
    inv = hub.inverters.get("0000A000000001")
    check(inv is not None, "inverter identified by inverter_sn")
    check("wifi.password" not in inv.values, "wifi.password dropped")
    check("energy.e_grid_feed_total" not in inv.values, "broken counter dropped")
    m = inv.metrics()
    check(m["pv2"] == 0.0, f"denormal pv2 -> 0 ({m['pv2']})")
    check(abs(m["house"] - 700) < 1e-6, f"house = load + ext ({m['house']})")
    check(inv.has_battery and not inv.has_ext, "battery detected, ext hidden with slaves")
    check(abs(m["pv_slave"] - SLAVE_PV) < 0.01 and abs(m["pv"] - (710 + SLAVE_PV)) < 0.01, f"pv incl. slave {m['pv']}")
    check(abs(m["battery"] - (-840 + 60.54)) < 0.1, f"battery incl. slave {m['battery']}")
    check(abs(m["soc"] - 19) < 1e-6, f"soc from net.soc_av {m['soc']}")
    d = inv.devices()
    check([x["sn"] for x in d] == ["0000A000000001", "0000A000000002"] and d[1]["name"] == "TEST SLAVE", f"devices {d}")
    inv.update("net.slave_data", MASTER_RAW)
    d = inv.devices()
    check([x["sn"] for x in d] == ["0000A000000001", "0000A000000002"] and d[1]["name"] == "TEST SLAVE", f"own record of the master ignored {d}")
    check(abs(inv.metrics()["pv_slave"] - SLAVE_PV) < 0.01, "slave kept after own record of the master")
    night = slave_record(0x12345678, "TEST SLAVE", 300.0, 310.0, 0.1875, "2.3.5689", "0000A000000002")
    inv.update("net.slave_data", night)
    check(inv.metrics()["pv_slave"] == 0.0, "slave pv 0 when AC comes from the battery")
    inv.update("net.slave_data", SLAVE_RAW)
    check(inv.faults() == [{"field": 2, "bit": 0, "code": 64}, {"field": 2, "bit": 3, "code": 67}], f"faults {inv.faults()}")

    # an unknown inverter lives in memory only: nothing is stored until it is registered
    now = 1_765_900_000.0
    inv.last_seen = now
    inv.accumulate(now)
    hub.flush(inv)
    stored = [db.one(f"SELECT COUNT(*) AS n FROM {t} WHERE sn = ?", inv.sn)["n"]
              for t in ("inverters", "battery_serials", "samples", "daily", "daily_stats")]
    check(not inv.registered and stored == [0] * 5, f"unregistered inverter not stored {stored}")
    hub.register(inv.sn)
    check(db.one("SELECT COUNT(*) AS n FROM battery_serials WHERE sn = ?", inv.sn)["n"] > 0, "register stores the battery serials")

    # history: two ticks in one bucket, then flush
    inv.accumulate(now)
    inv.accumulate(now + 10)
    hub.flush(inv)
    row = db.one("SELECT * FROM samples WHERE sn = ?", inv.sn)
    check(row is not None and abs(row["bat_in"] - (840 - 60.5)) < 1e-3 and abs(row["pv_slave"] - SLAVE_PV) < 0.01 and abs(row["grid_out"] - 68) < 1e-6, "sample row written")
    daily = db.one("SELECT * FROM daily WHERE sn = ?", inv.sn)
    check(daily is not None and abs(daily["pv_wh"] - (710 + SLAVE_PV) / 12) < 0.01, f"daily pv_wh {daily['pv_wh'] if daily else None}")
    check(daily is not None and abs(daily["house_wh"] - 700 / 12) < 1e-6, f"daily house_wh {daily['house_wh'] if daily else None}")
    inv.touch()

    # real slave PV: after each push of a PV id by the master, ReCT asks the slave for the same id
    from rect import ingest as ingest_mod
    from rctclient.types import FrameType

    async def plant_reads(seconds: float) -> list:
        out, fr = [], ReceiveFrame()
        try:
            data = await asyncio.wait_for(client_reader.read(4096), seconds)
        except asyncio.TimeoutError:
            return out
        buf = memoryview(data)
        while buf:
            used = fr.consume(buf)
            if fr.complete():
                if fr.command == Command.PLANT_READ:
                    out.append((fr.id, fr.address))
                fr = ReceiveFrame()
            buf = buf[used:]
        return out

    slave_answers = {"dc_conv.dc_conv_struct[0].p_dc_lp": 500.0, "dc_conv.dc_conv_struct[1].p_dc_lp": 300.0}
    asked = []
    for name, slave_value in slave_answers.items():
        info = REGISTRY.get_by_name(name)
        writer.write(make_frame(Command.RESPONSE, info.object_id, encode_value(info.response_data_type, VALUES[name])))
        await writer.drain()
        reads = await plant_reads(2)
        asked += reads
        if reads:
            writer.write(make_frame(Command.RESPONSE, info.object_id, encode_value(info.response_data_type, slave_value)))
            await writer.drain()
            await asyncio.sleep(0.2)
    pv_ids = [REGISTRY.get_by_name(n).object_id for n in slave_answers]
    check(asked == [(i, 0x12345678) for i in pv_ids], f"slave asked for its PV through the master {asked}")
    m = inv.metrics()
    check(abs(m["pv_slave"] - 800) < 0.01 and m["pv1"] == 710.0, f"real slave pv, master pv kept {m['pv_slave']} {m['pv1']}")
    check(inv.devices()[1]["pv"] == 800 and "address" not in inv.devices()[1], "slave device with real pv")
    # an answer that comes too late is the master's own next value
    info = REGISTRY.get_by_name("dc_conv.dc_conv_struct[0].p_dc_lp")
    saved, ingest_mod.PLANT_ANSWER_S = ingest_mod.PLANT_ANSWER_S, 0.1
    try:
        writer.write(make_frame(Command.RESPONSE, info.object_id, encode_value(info.response_data_type, 710.0)))
        await writer.drain()
        await plant_reads(2)
        await asyncio.sleep(0.3)  # the slave does not answer
        writer.write(make_frame(Command.RESPONSE, info.object_id, encode_value(info.response_data_type, 650.0)))
        await writer.drain()
        await asyncio.sleep(0.3)
    finally:
        ingest_mod.PLANT_ANSWER_S = saved
    check(inv.metrics()["pv1"] == 650.0, "late answer goes to the master")
    await plant_reads(1)  # the master's value triggered the next question
    inv.slave_pv.clear()
    inv.update("dc_conv.dc_conv_struct[0].p_dc_lp", 710.0)

    async with TestClient(TestServer(make_app(db, hub))) as client:
        r = await client.get("/")
        check(r.status == 200 and "Content-Security-Policy" in r.headers, "index served with CSP")
        html = await r.text()
        from rect.web import VERSION
        check(len(VERSION) == 10 and f'/assets/app.js?v={VERSION}' in html and "__VERSION__" not in html, f"index versioned {VERSION}")
        r = await client.get("/sw.js")
        sw = await r.text()
        check(r.status == 200 and f'const VERSION = "{VERSION}"' in sw and "javascript" in r.headers["Content-Type"], "sw.js versioned")
        r = await client.get(f"/assets/app.js?v={VERSION}")
        check(r.status == 200, "versioned asset served")
        r = await client.get("/manifest.webmanifest")
        check(r.status == 200 and r.content_type == "application/manifest+json", f"manifest {r.content_type}")
        r = await client.get("/assets/app.js")
        check(r.status == 200, "app.js served")

        r = await client.get("/api/me")
        check(r.status == 401, "me without login -> 401")
        r = await client.post("/api/login", data="x", headers={"Content-Type": "text/plain"})
        check(r.status == 415, "non-JSON POST rejected")
        r = await client.post("/api/login", json={"username": "admin", "password": "wrong"})
        check(r.status == 401, "wrong password -> 401")
        r = await client.post("/api/login", json={"username": "admin", "password": "adminpass1"})
        check(r.status == 200, "admin login")

        r = await client.post("/api/pair", json={"inverter_sn": "0000A000000001", "battery_sn": "nope"})
        check(r.status == 400, "pair with wrong battery sn rejected")
        r = await client.post("/api/pair", json={"inverter_sn": "0000a000000001", "battery_sn": "0000c000000001"})
        check(r.status == 200, f"pair with module serial ok {await r.text()}")
        me = await (await client.get("/api/me")).json()
        check([i["sn"] for i in me["inverters"]] == ["0000A000000001"], "me lists paired inverter")

        snap = await (await client.get("/api/inverters/0000A000000001/live")).json()
        check(snap["online"] and snap["power"]["grid"] == -68.0, "live snapshot")
        details = await (await client.get("/api/inverters/0000A000000001/details")).json()
        check(not any(d["name"].startswith("wifi.") for d in details), "details without wifi.*")

        day = await (await client.get("/api/inverters/0000A000000001/day?date=2025-12-16")).json()
        check(len(day["rows"]) == 1, f"day history rows {len(day['rows'])}")
        month = await (await client.get("/api/inverters/0000A000000001/month?month=2025-12")).json()
        check(len(month["rows"]) == 1, "month history rows")

        # SSE: initial snapshot, then a pushed update
        resp = await client.get("/api/inverters/0000A000000001/stream")
        first = await resp.content.readuntil(b"\n\n")
        check(first.startswith(b"data: "), "SSE initial event")
        info = REGISTRY.get_by_name("net.soc_av")
        writer.write(make_frame(Command.RESPONSE, info.object_id, encode_value(info.response_data_type, 0.5)))
        await writer.drain()
        second = await asyncio.wait_for(resp.content.readuntil(b"\n\n"), 5)
        check(json.loads(second[6:])["power"]["soc"] == 50.0, "SSE pushed update")
        resp.close()

        # admin: second user, link, unlink
        r = await client.post("/api/admin/users", json={"username": "papa", "password": "papapass1", "is_admin": False})
        check(r.status == 200, "admin creates user")
        async with TestClient(TestServer(make_app(db, hub))) as papa_client:
            await papa_client.post("/api/login", json={"username": "papa", "password": "papapass1"})
            r = await papa_client.post("/api/pair", json={"inverter_sn": "0000A000000001", "battery_sn": "0000B000000001"})
            check(r.status == 409 and (await r.json())["error"] == "inverter_owned", f"owned inverter cannot be self-paired ({r.status})")
            # a user only asks for an unowned inverter; an admin approves
            inv7 = hub.attach("0000A000000007", "127.0.0.7")
            hub.remember_battery_serial(inv7, "0000B000000007")
            r = await papa_client.post("/api/pair", json={"inverter_sn": "0000A000000007", "battery_sn": "0000B000000007"})
            check(r.status == 200 and (await r.json())["pending"], "user pairing makes a request")
            me = await (await papa_client.get("/api/me")).json()
            check(me["inverters"] == [] and me["pair_requests"] == ["0000A000000007"], "request listed, no access yet")
            check((await papa_client.get("/api/inverters/0000A000000007/live")).status in (403, 404), "no data before approval")
            check((await papa_client.get("/api/admin/pair-requests")).status == 403, "pair requests need admin")
            check((await (await client.get("/api/me")).json())["open_pair_requests"] == 1, "admin sees open requests")
            reqs = await (await client.get("/api/admin/pair-requests")).json()
            check([(q["username"], q["sn"]) for q in reqs] == [("papa", "0000A000000007")], f"admin lists requests {reqs}")
            uid = reqs[0]["user_id"]
            lst = await (await client.get("/api/admin/inverters")).json()
            check(next(i for i in lst if i["sn"] == "0000A000000007")["registered"] is False and
                  db.one("SELECT 1 FROM inverters WHERE sn = '0000A000000007'") is None, "requested system not stored yet")
            r = await client.post(f"/api/admin/pair-requests/{uid}/0000A000000007", json={})
            check(r.status == 200, "admin approves")
            check(hub.get("0000A000000007").registered and db.one("SELECT 1 FROM inverters WHERE sn = '0000A000000007'"),
                  "approval stores the system")
            me = await (await papa_client.get("/api/me")).json()
            check([i["sn"] for i in me["inverters"]] == ["0000A000000007"] and me["pair_requests"] == [], "approved: linked")
            r = await client.post(f"/api/admin/pair-requests/{uid}/0000A000000007", json={})
            check(r.status == 404 and (await r.json())["error"] == "request_not_found", "approved request is gone")
            await papa_client.delete("/api/pair/0000A000000007")
            await papa_client.post("/api/pair", json={"inverter_sn": "0000A000000007", "battery_sn": "0000B000000007"})
            r = await client.delete(f"/api/admin/pair-requests/{uid}/0000A000000007")
            me = await (await papa_client.get("/api/me")).json()
            check(r.status == 200 and me["inverters"] == [] and me["pair_requests"] == [], "admin rejects")
            for i in range(6):
                inv_x = hub.attach(f"0000A00000007{i}", "127.0.0.7")
                hub.remember_battery_serial(inv_x, "0000B000000007")
                r = await papa_client.post("/api/pair", json={"inverter_sn": f"0000A00000007{i}", "battery_sn": "0000B000000007"})
            check(r.status == 429, "open requests per user limited")
        r = await client.post("/api/inverters/0000A000000001/share", json={"username": "nobody"})
        check(r.status == 404 and (await r.json())["error"] == "user_not_found", "share with unknown user -> 404 user_not_found")
        for code in ("en", "de"):
            r = await client.get(f"/assets/i18n/{code}.json")
            check(r.status == 200 and (await r.json())["faults"]["67"], f"language file {code} served")
        r = await client.post("/api/inverters/0000A000000001/share", json={"username": "papa"})
        check(r.status == 200, "owner shares inverter")
        shared = await (await client.get("/api/inverters/0000A000000001/users")).json()
        check(shared == ["admin", "papa"], f"shared users {shared}")
        invs = await (await client.get("/api/admin/inverters")).json()
        inv1 = next(i for i in invs if i["sn"] == "0000A000000001")
        check(inv1["users"] == ["admin", "papa"], f"inverter users {inv1['users']}")

    async with TestClient(TestServer(make_app(db, hub))) as client:
        await client.post("/api/login", json={"username": "papa", "password": "papapass1"})
        r = await client.get("/api/inverters/0000A000000001/live")
        check(r.status == 200, "linked user sees inverter")
        r = await client.get("/api/admin/users")
        check(r.status == 403, "non-admin blocked from admin API")
        for _ in range(5):
            await client.post("/api/login", json={"username": "papa", "password": "bad"})
        r = await client.post("/api/login", json={"username": "papa", "password": "papapass1"})
        check(r.status == 429, "login limiter blocks after 5 failures")
        # with a proxy header, a name is only locked for the failing address
        from rect import web as web_mod
        saved_header, config.CLIENT_IP_HEADER = config.CLIENT_IP_HEADER, "X-Forwarded-For"
        try:
            async with TestClient(TestServer(make_app(db, hub))) as other:
                attacker = {"X-Forwarded-For": "9.9.9.9"}
                for _ in range(5):
                    await other.post("/api/login", json={"username": "admin", "password": "bad"}, headers=attacker)
                r = await other.post("/api/login", json={"username": "admin", "password": "adminpass1"}, headers=attacker)
                check(r.status == 429, "locked for the failing address")
                r = await other.post("/api/login", json={"username": "admin", "password": "adminpass1"},
                                     headers={"X-Forwarded-For": "9.9.9.9, 1.1.1.1"})
                check(r.status == 200, "admin still logs in from another address (last proxy entry counts)")
                for i in range(20):
                    await other.post("/api/login", json={"username": f"x{i}", "password": "bad"}, headers={"X-Forwarded-For": "8.8.4.4"})
                r = await other.post("/api/login", json={"username": "papa", "password": "papapass1"}, headers={"X-Forwarded-For": "8.8.4.4"})
                check(r.status == 429, "address blocked after many failures over all names")
                r = await other.post("/api/login", json={"username": "admin", "password": "x" * 300})
                check(r.status == 401, "overlong password refused without hashing")
                big = {"username": "admin", "password": "x" * (web_mod.MAX_JSON + 10)}
                r = await other.post("/api/login", json=big)
                check(r.status == 413, "large body refused")
        finally:
            config.CLIENT_IP_HEADER = saved_header

    # rehash: an account with an old 2^14 hash gets the current parameters on login
    import hashlib, secrets, time as _t
    salt = secrets.token_bytes(16)
    old = f"scrypt${2**14}$8$1${salt.hex()}${hashlib.scrypt(b'oldpass12', salt=salt, n=2**14, r=8, p=1, dklen=32).hex()}"
    db.run("INSERT INTO users (username, password_hash, is_admin, created_at) VALUES ('old', ?, 0, ?)", old, int(_t.time()))
    async with TestClient(TestServer(make_app(db, hub))) as client:
        r = await client.post("/api/login", json={"username": "old", "password": "oldpass12"})
        stored = db.one("SELECT password_hash FROM users WHERE username = 'old'")["password_hash"]
        check(r.status == 200 and stored.startswith(f"scrypt${2**17}$"), "old hash rehashed on login")
        r = await client.post("/api/logout", json={})
        r = await client.post("/api/login", json={"username": "old", "password": "oldpass12"})
        check(r.status == 200, "login with new hash")

    # connection limit: 10 per IP, the 11th is closed at once
    conns = [await asyncio.open_connection("127.0.0.1", port) for _ in range(11)]
    await asyncio.sleep(0.2)
    data = await asyncio.wait_for(conns[-1][0].read(10), 2)
    check(data == b"", "11th connection from one IP closed")
    for _, w in conns:
        w.close()

    # text from an inverter: short printable ASCII only
    check(live.clean("x" * 65) is None and live.clean("PS 6.0") == "PS 6.0" and live.clean("a\x07b") is None and live.clean("ä") is None,
          "long or odd text dropped")

    def sn_frame(sn):
        info = REGISTRY.get_by_name("inverter_sn")
        return make_frame(Command.RESPONSE, info.object_id, encode_value(info.response_data_type, sn))

    async def closed(reader):
        """True if the server ends the connection; requests it sent before are skipped."""
        try:
            async with asyncio.timeout(2):
                while await reader.read(4096):
                    pass
            return True
        except ConnectionError:  # aborted: a reset instead of a clean close
            return True
        except TimeoutError:
            return False

    async def connect_as(sn, ip):
        r, w = await asyncio.open_connection("127.0.0.1", port, local_addr=(ip, 0))
        w.write(sn_frame(sn))
        await w.drain()
        await asyncio.sleep(0.2)
        return r, w

    # one connection per inverter: a second one from another address is refused
    r_other, w_other = await connect_as("0000A000000001", "127.0.0.2")
    check(await closed(r_other), "second connection for a serial from another IP refused")
    check(hub.get("0000A000000001").connection.peer == "127.0.0.1", "first connection keeps the inverter")
    w_other.close()
    # the same address reconnecting replaces its old connection
    r_a, w_a = await connect_as("0000A000000081", "127.0.0.3")
    r_b, w_b = await connect_as("0000A000000081", "127.0.0.3")
    check(await closed(r_a), "reconnect from the same IP replaces the old connection")
    check(hub.get("0000A000000081").connection is not None, "new connection holds the inverter")
    # new serial numbers per address are limited
    conns = [await connect_as(f"0000A00000008{i}", "127.0.0.3") for i in (2, 3, 4)]
    check(hub.get("0000A000000083") is not None and hub.get("0000A000000084") is None, "new serials per IP limited")
    for _, w in [(r_a, w_a), (r_b, w_b), *conns]:
        w.close()
    # garbage without a valid frame: dropped at the absolute deadline, not kept alive by single bytes
    saved, ingest_mod.FIRST_FRAME_TIMEOUT_S = ingest_mod.FIRST_FRAME_TIMEOUT_S, 0.5
    try:
        r_g, w_g = await asyncio.open_connection("127.0.0.1", port, local_addr=("127.0.0.4", 0))
        for _ in range(4):
            w_g.write(b"x")
            await w_g.drain()
            await asyncio.sleep(0.2)
        check(await closed(r_g), "slow garbage dropped at the deadline")
        w_g.close()
    finally:
        ingest_mod.FIRST_FRAME_TIMEOUT_S = saved
    # log answers from the future or beyond int32 are dropped
    from rect import history as history_mod
    future = struct.pack(">I", 1) + struct.pack(">If", 4_000_000_000, 1.0) + struct.pack(">If", 1_700_000_000, 2.0)
    check(history_mod.decode_log(future) == {1_700_000_000: 2.0}, "log timestamps from the future dropped")

    # at most MAX_UNREGISTERED unknown inverters in memory
    saved, live.MAX_UNREGISTERED = live.MAX_UNREGISTERED, len(hub.unregistered())
    try:
        check(hub.attach("0000A000000099", "127.0.0.9") is None and hub.get("0000A000000099") is None,
              "unknown inverters beyond the limit refused")
    finally:
        live.MAX_UNREGISTERED = saved

    # pair_requests of the first version referenced inverters; the migration drops that
    import sqlite3 as _sq
    fk_path = os.path.join(tmp, "fk.db")
    c = _sq.connect(fk_path)
    c.execute("CREATE TABLE inverters (sn TEXT PRIMARY KEY, name TEXT NOT NULL DEFAULT '', bms_sn TEXT NOT NULL DEFAULT '', first_seen INTEGER NOT NULL, last_seen INTEGER NOT NULL)")
    c.execute("CREATE TABLE users (id INTEGER PRIMARY KEY)")
    c.execute("CREATE TABLE pair_requests (user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, sn TEXT NOT NULL REFERENCES inverters(sn) ON DELETE CASCADE, created_at INTEGER NOT NULL, PRIMARY KEY (user_id, sn)) WITHOUT ROWID")
    c.commit(); c.close()
    fk_db = Database(fk_path)
    check(not [r for r in fk_db.q("PRAGMA foreign_key_list(pair_requests)") if r["table"] == "inverters"],
          "pair_requests no longer references inverters")

    # migration seeds battery_serials from bms_sn of an old database
    import sqlite3
    old_path = os.path.join(tmp, "old.db")
    c = sqlite3.connect(old_path)
    c.execute("CREATE TABLE inverters (sn TEXT PRIMARY KEY, name TEXT NOT NULL DEFAULT '', bms_sn TEXT NOT NULL DEFAULT '', first_seen INTEGER NOT NULL, last_seen INTEGER NOT NULL)")
    c.execute("INSERT INTO inverters VALUES ('INV000001', '', 'bat000001', 1, 1)"); c.commit(); c.close()
    seeded = [r["serial"] for r in Database(old_path).q("SELECT serial FROM battery_serials")]
    check(seeded == ["BAT000001"], f"battery_serials seeded {seeded}")

    # legal pages: external link or HTML, public, scripts blocked by the CSP
    async with TestClient(TestServer(make_app(db, hub))) as client:
        await client.post("/api/login", json={"username": "admin", "password": "adminpass1"})
        r = await client.post("/api/admin/legal", json={"imprint_url": "javascript:alert(1)"})
        check(r.status == 400 and (await r.json())["error"] == "invalid_url", "legal: bad url rejected")
        r = await client.post("/api/admin/legal", json={
            "imprint_url": "https://example.org/imprint",
            "privacy_html": "<h1>Datenschutz</h1><script>alert(1)</script>",
        })
        check(r.status == 200, "legal settings saved")
    async with TestClient(TestServer(make_app(db, hub))) as anon:
        cfg = await (await anon.get("/api/config")).json()
        check(cfg["legal"] == {"imprint": "https://example.org/imprint", "privacy": "/legal/privacy"}, f"legal links {cfg['legal']}")
        r = await anon.get("/legal/privacy")
        body = await r.text()
        check(r.status == 200 and "<h1>Datenschutz</h1>" in body and "script-src 'self'" in r.headers["Content-Security-Policy"],
              "legal page public, CSP blocks inline scripts")
        r = await anon.get("/legal/imprint")
        check(r.status == 404, "legal page without HTML -> 404")
        r = await anon.get("/api/admin/legal")
        check(r.status == 401, "legal settings need login")

    # API keys: admin mode, per-user access, scope, formats, lock and delete
    async with TestClient(TestServer(make_app(db, hub))) as admin, TestClient(TestServer(make_app(db, hub))) as papa:
        await admin.post("/api/login", json={"username": "admin", "password": "adminpass1"})
        login_limiter.reset("papa|")  # blocked by the limiter test above
        await papa.post("/api/login", json={"username": "papa", "password": "papapass1"})
        papa_id = db.one("SELECT id FROM users WHERE username = 'papa'")["id"]
        me = await (await papa.get("/api/me")).json()
        check(me["api"] is False and me["api_keys"] == 0, "API off by default")
        r = await papa.post("/api/keys", json={"name": "x", "inverters": "all", "json": True})
        check(r.status == 403 and (await r.json())["error"] == "api_disabled", "no keys while API is off")
        r = await papa.post("/api/admin/api", json={"mode": "all"})
        check(r.status == 403, "only the admin sets the API mode")
        await admin.post("/api/admin/api", json={"mode": "selected"})
        r = await papa.post("/api/keys", json={"name": "x", "inverters": "all", "json": True})
        check(r.status == 403, "mode selected: user without access gets no key")
        await admin.post(f"/api/admin/users/{papa_id}/api", json={"enabled": True})
        check((await (await papa.get("/api/me")).json())["api"] is True, "admin grants API access")

        r = await papa.post("/api/keys", json={"name": "x", "inverters": "all", "json": False, "metrics": False})
        check((await r.json())["error"] == "api_key_no_format", "key needs a format")
        r = await papa.post("/api/keys", json={"name": "x", "inverters": [], "json": True})
        check((await r.json())["error"] == "api_key_no_inverter", "key needs inverters")
        r = await papa.post("/api/keys", json={"name": "x", "inverters": ["0000A000000099"], "json": True})
        check(r.status == 404, "key cannot select a foreign inverter")
        r = await papa.post("/api/keys", json={"name": "Grafana", "inverters": ["0000A000000001"], "json": True})
        json_key = (await r.json())["token"]
        check(json_key.startswith("rect_") and len(json_key) > 40, "JSON key created")
        stored = db.one("SELECT token_hash, prefix FROM api_keys WHERE name = 'Grafana'")
        check(json_key not in stored["token_hash"] and json_key.startswith(stored["prefix"]), "key stored only as hash")
        r = await papa.post("/api/keys", json={"name": "Prometheus", "inverters": "all", "metrics": True})
        metrics_key = (await r.json())["token"]

        async with TestClient(TestServer(make_app(db, hub))) as anon:
            def bearer(token):
                return {"Authorization": f"Bearer {token}"}
            r = await anon.get("/api/v1/inverters")
            check(r.status == 401 and (await r.json())["error"] == "api_key_invalid", "v1 without key -> 401")
            r = await anon.get("/api/v1/inverters", headers=bearer("rect_wrong"))
            check(r.status == 401, "v1 with unknown key -> 401")
            r = await papa.get("/api/v1/inverters")
            check(r.status == 401, "v1 ignores the session cookie")
            invs = await (await anon.get("/api/v1/inverters", headers=bearer(json_key))).json()
            check([i["sn"] for i in invs] == ["0000A000000001"], f"v1 inverters {invs}")
            snap = await (await anon.get("/api/v1/inverters/0000A000000001/live", headers=bearer(json_key))).json()
            check(snap["power"]["grid"] == -68.0, "v1 live")
            day = await (await anon.get("/api/v1/inverters/0000A000000001/day?date=2025-12-16", headers=bearer(json_key))).json()
            check(len(day["rows"]) == 1, "v1 day")
            month = await (await anon.get("/api/v1/inverters/0000A000000001/month?month=2025-12", headers=bearer(json_key))).json()
            check(len(month["rows"]) == 1, "v1 month")
            r = await anon.get("/api/v1/metrics", headers=bearer(json_key))
            check(r.status == 403 and (await r.json())["error"] == "api_scope", "JSON key cannot read metrics")
            r = await anon.get("/api/v1/inverters", headers=bearer(metrics_key))
            check(r.status == 403, "metrics key cannot read JSON")
            r = await anon.get("/api/v1/metrics", headers=bearer(metrics_key))
            body = await r.text()
            check(r.status == 200 and r.headers["Content-Type"].startswith("text/plain; version=0.0.4"), "metrics content type")
            check('rect_power_watts{inverter="0000A000000001",source="grid"} -68.0' in body, "metrics grid power")
            check('rect_fault_active{inverter="0000A000000001",code="67"} 1.0' in body, "metrics fault")
            check('rect_device_pv_watts{inverter="0000A000000001",device="0000A000000002",role="slave"}' in body, "metrics slave device")
            check("# TYPE rect_power_watts gauge" in body and body.count("# TYPE rect_power_watts") == 1, "metrics families")

            keys = (await (await papa.get("/api/keys")).json())["keys"]
            grafana = next(k for k in keys if k["name"] == "Grafana")
            check(grafana["inverters"] == ["0000A000000001"] and grafana["last_used_at"], f"key listed {grafana}")
            # user locks and unlocks a key
            await papa.post(f"/api/keys/{grafana['id']}", json={"disabled": True})
            r = await anon.get("/api/v1/inverters", headers=bearer(json_key))
            check(r.status == 401 and (await r.json())["error"] == "api_key_disabled", "locked key -> 401")
            await papa.post(f"/api/keys/{grafana['id']}", json={"disabled": False})
            r = await anon.get("/api/v1/inverters", headers=bearer(json_key))
            check(r.status == 200, "unlocked key works")
            # admin locks a user's key; the user cannot touch keys of others
            await admin.post(f"/api/admin/keys/{grafana['id']}", json={"disabled": True})
            r = await anon.get("/api/v1/inverters", headers=bearer(json_key))
            check(r.status == 401, "admin locks a user's key")
            await admin.post("/api/admin/users/1/api", json={"enabled": True})
            await admin.post("/api/keys", json={"name": "own", "inverters": "all", "json": True})
            own_id = db.one("SELECT id FROM api_keys WHERE name = 'own'")["id"]
            r = await papa.delete(f"/api/keys/{own_id}")
            check(r.status == 404, "user cannot delete another user's key")
            users = await (await admin.get("/api/admin/users")).json()
            papa_row = next(u for u in users if u["username"] == "papa")
            check(papa_row["api_enabled"] and len(papa_row["api_keys"]) == 2, "admin sees users' keys")
            # revoking access blocks existing keys without deleting them
            await admin.post(f"/api/admin/users/{papa_id}/api", json={"enabled": False})
            r = await anon.get("/api/v1/metrics", headers=bearer(metrics_key))
            check(r.status == 403 and (await r.json())["error"] == "api_disabled", "revoked access blocks keys")
            await admin.post("/api/admin/api", json={"mode": "all"})
            r = await anon.get("/api/v1/metrics", headers=bearer(metrics_key))
            check(r.status == 200, "mode all: every user's keys work")
            # unlinking the inverter removes it from every key of that user
            await admin.delete(f"/api/admin/links/{papa_id}/0000A000000001")
            body = await (await anon.get("/api/v1/metrics", headers=bearer(metrics_key))).text()
            check("0000A000000001" not in body, "unlinked inverter drops out of the key")
            # rate limit per key
            statuses = [(await anon.get("/api/v1/metrics", headers=bearer(metrics_key))).status for _ in range(60)]
            check(statuses[-1] == 429, f"rate limit per key ({statuses[-3:]})")
            # deleting: user and admin
            await papa.delete(f"/api/keys/{grafana['id']}")
            metrics_id = db.one("SELECT id FROM api_keys WHERE name = 'Prometheus'")["id"]
            r = await admin.delete(f"/api/admin/keys/{metrics_id}")
            check(r.status == 200 and apikeys.count(db, papa_id) == 0, "user and admin delete keys")
            r = await anon.get("/api/v1/metrics", headers=bearer(metrics_key))
            check(r.status == 401, "deleted key -> 401")
            await admin.post("/api/admin/api", json={"mode": "off"})
            r = await admin.get("/api/admin/api")
            check((await r.json())["mode"] == "off", "API mode stored")

    # data export: admin mode, per-user access, formats, ZIP, validation, rate limit
    import io
    import zipfile
    import xml.etree.ElementTree as ET
    async with TestClient(TestServer(make_app(db, hub))) as admin, TestClient(TestServer(make_app(db, hub))) as papa:
        await admin.post("/api/login", json={"username": "admin", "password": "adminpass1"})
        await papa.post("/api/login", json={"username": "papa", "password": "papapass1"})
        me = await (await admin.get("/api/me")).json()
        check(me["export"] is False and me["retention_days"] == config.RETENTION_DAYS, "export off by default")
        r = await admin.get("/api/export")
        check(r.status == 403 and (await r.json())["error"] == "export_disabled", "no export while it is off")
        r = await papa.post("/api/admin/export", json={"mode": "all"})
        check(r.status == 403, "only the admin sets the export mode")
        await admin.post("/api/admin/export", json={"mode": "selected"})
        r = await papa.get("/api/export")
        check(r.status == 403, "mode selected: user without access cannot export")
        await admin.post(f"/api/admin/users/{papa_id}/export", json={"enabled": True})
        check((await (await papa.get("/api/me")).json())["export"] is True, "admin grants export")
        r = await papa.get("/api/export")
        check(r.status == 400 and (await r.json())["error"] == "export_no_inverter", "export needs a system")
        r = await papa.get("/api/export?inverters=0000A000000001")
        check(r.status == 404, "export cannot select a foreign system")
        users = await (await admin.get("/api/admin/users")).json()
        check(next(u for u in users if u["username"] == "papa")["export_enabled"], "admin sees export access")
        await admin.post("/api/admin/export", json={"mode": "all"})

        async def get(query):
            export_limiter.reset("export:1")
            r = await admin.get(f"/api/export?inverters=0000A000000001&from=2025-12-01&to=2025-12-31&{query}")
            return r, await r.read()

        r, body = await get("resolution=day&format=csv&sep=semicolon")
        text = body.decode("utf-8")
        check(r.status == 200 and r.headers["Content-Type"].startswith("text/csv") and text.startswith("\ufeffdate;inverter;pv_wh;"),
              f"CSV header ({text[:40]!r})")
        check("2025-12-16;0000A000000001;131,1;" in text, "CSV day row with decimal comma")
        check(r.headers["Content-Disposition"] == 'attachment; filename="rect-2025-12-01_2025-12-31-day.csv"', r.headers["Content-Disposition"])
        r, body = await get("resolution=5min&format=csv&sep=comma")
        text = body.decode("utf-8-sig")
        check(text.splitlines()[0].startswith("time,inverter,pv1_w,") and ",0000A000000001,710.0," in text, "CSV 5-minute row")
        r, body = await get("resolution=month&format=csv")
        check("\n2025-12,0000A000000001,131.1," in body.decode("utf-8-sig"), "CSV month row")
        r, body = await get("resolution=5min&format=json")
        data = json.loads(body)
        check(data["columns"][0] == "time" and len(data["inverters"][0]["rows"]) == 1 and data["inverters"][0]["rows"][0][1] == 710.0,
              "JSON 5-minute export")
        r, body = await get("resolution=day&format=influx")
        line = body.decode().strip()
        check(line.startswith("rect,inverter=0000A000000001,resolution=day pv_wh=131.1,") and line.rsplit(" ", 1)[1].isdigit(),
              f"InfluxDB line ({line[:70]})")

        def well_formed(zf):
            for name in zf.namelist():
                if name.endswith((".xml", ".rels")):
                    ET.fromstring(zf.read(name))

        r, body = await get("resolution=5min&format=xlsx")
        with zipfile.ZipFile(io.BytesIO(body)) as zf:
            well_formed(zf)
            sheet = zf.read("xl/worksheets/sheet1.xml").decode()
            check('name="0000A000000001"' in zf.read("xl/workbook.xml").decode() and "<v>710.0</v>" in sheet and 's="1"' in sheet,
                  "XLSX sheet per system with date cells")
        r, body = await get("resolution=day&format=ods")
        with zipfile.ZipFile(io.BytesIO(body)) as zf:
            well_formed(zf)
            first = zf.infolist()[0]
            content = zf.read("content.xml").decode()
            check(first.filename == "mimetype" and first.compress_type == zipfile.ZIP_STORED
                  and 'office:date-value="2025-12-16"' in content and 'office:value="131.1"' in content, "ODS export")
        r, body = await get("resolution=all&format=xlsx")
        with zipfile.ZipFile(io.BytesIO(body)) as zf:
            names = sorted(zf.namelist())
            info = json.loads(zf.read("info.json"))
            for name in names:
                if name.endswith(".xlsx"):
                    well_formed(zipfile.ZipFile(io.BytesIO(zf.read(name))))
        check(r.headers["Content-Type"] == "application/zip"
              and names == ["info.json", "rect-5min.xlsx", "rect-day.xlsx", "rect-month.xlsx"], f"ZIP export {names}")
        check(info["inverters"][0]["battery_sn"] == "0000B000000001" and "wifi" not in json.dumps(info).lower(), "info.json without secrets")

        r = await admin.get("/api/export?from=2025-12-31&to=2025-12-01")
        check(r.status == 400 and (await r.json())["error"] == "export_range", "export range from > to rejected")
        r, _ = await get("format=pdf")
        check(r.status == 400, "unknown export format rejected")
        export_limiter.reset("export:1")
        statuses = [(await admin.get("/api/export?resolution=day")).status for _ in range(11)]
        check(statuses[:10] == [200] * 10 and statuses[10] == 429, f"export rate limit ({statuses[-2:]})")
        await admin.post("/api/admin/export", json={"mode": "off"})
        check((await (await admin.get("/api/admin/export")).json())["mode"] == "off", "export mode stored")

    # notifications: off by default, checked input, every condition sent once
    from rect import notify as notify_mod
    import time as _time
    sent = []

    async def fake_push(sub, payload):
        sent.append(("push", json.loads(payload)["title"], json.loads(payload)["body"]))
        return True

    async def fake_ntfy(server, topic, title, body):
        sent.append(("ntfy", title, body, server, topic))
        return True

    notifier = notify_mod.Notifier(db, hub)
    notifier.send_push, notifier.send_ntfy = fake_push, fake_ntfy
    check(notify_mod.push_endpoint_ok("https://fcm.googleapis.com/fcm/send/x")
          and notify_mod.push_endpoint_ok("https://web.push.apple.com/abc")
          and not notify_mod.push_endpoint_ok("https://fcm.googleapis.com.evil.example/x")
          and not notify_mod.push_endpoint_ok("http://fcm.googleapis.com/x")
          and not notify_mod.push_endpoint_ok("https://127.0.0.1/x"), "push endpoints limited to the browser push services")
    async with TestClient(TestServer(make_app(db, hub, notifier))) as admin:
        await admin.post("/api/login", json={"username": "admin", "password": "adminpass1"})
        rules = {"offline_min": 15, "faults": True, "soc_below": 20, "ntfy_topic": "rect-test-0123456789", "lang": "de"}
        r = await admin.post("/api/notify", json=rules)
        check(r.status == 403 and (await r.json())["error"] == "notify_disabled", "notify off by default")
        await admin.post("/api/admin/notify", json={"mode": "all"})
        me = await (await admin.get("/api/me")).json()
        n = await (await admin.get("/api/notify")).json()
        check(me["notify"] and len(n["vapid_public"]) == 87 and n["ntfy_server"] == "", "notify on, VAPID key created, ntfy off")
        r = await admin.post("/api/notify", json={**rules, "offline_min": 7})
        check(r.status == 400, "unknown offline choice rejected")
        r = await admin.post("/api/notify", json={**rules, "ntfy_topic": "bad topic!"})
        check(r.status == 400 and (await r.json())["error"] == "ntfy_topic_invalid", "bad ntfy topic rejected")
        r = await admin.post("/api/notify", json=rules)
        check(r.status == 200 and (await (await admin.get("/api/notify")).json())["prefs"]["soc_below"] == 20, "notify rules saved")
        keys = {"p256dh": "B" + "x" * 86, "auth": "y" * 22}
        r = await admin.post("/api/notify/subscribe", json={"endpoint": "https://push.example.org/x", "keys": keys})
        check(r.status == 400 and (await r.json())["error"] == "push_endpoint_invalid", "foreign push endpoint rejected")
        r = await admin.post("/api/notify/subscribe", json={"endpoint": "https://fcm.googleapis.com/fcm/send/t1", "keys": keys})
        check(r.status == 200 and (await r.json())["devices"] == 1, "push subscription stored")
        # Open-Meteo key: set in the administration, never shown again, switches to the paid endpoint
        om = await (await admin.get("/api/admin/open-meteo")).json()
        check(om == {"key_set": False, "source": ""} and plant.open_meteo(db) == (plant.FREE_URL, ""), f"no Open-Meteo key {om}")
        r = await admin.post("/api/admin/open-meteo", json={"key": "bad key!"})
        check(r.status == 400, "invalid Open-Meteo key rejected")
        r = await admin.post("/api/admin/open-meteo", json={"key": "TestKey_0123456789"})
        body = await r.text()
        check(r.status == 200 and "TestKey" not in body and "TestKey" not in await (await admin.get("/api/admin/open-meteo")).text()
              and plant.open_meteo(db) == (plant.CUSTOMER_URL, "TestKey_0123456789"), "Open-Meteo key stored, not shown")
        saved_key, config.OPEN_METEO_KEY = config.OPEN_METEO_KEY, "EnvKey_0123456789"
        try:
            om = await (await admin.get("/api/admin/open-meteo")).json()
            check(om["source"] == "env" and plant.open_meteo(db)[1] == "EnvKey_0123456789", ".env key wins")
        finally:
            config.OPEN_METEO_KEY = saved_key
        r = await admin.post("/api/admin/open-meteo", json={"key": ""})
        check(r.status == 200 and plant.open_meteo(db) == (plant.FREE_URL, ""), "Open-Meteo key removed")
        r = await admin.post("/api/admin/ntfy", json={"url": "http://ntfy.example.org"})
        check(r.status == 400, "ntfy server without https rejected")
        r = await admin.post("/api/admin/ntfy", json={"url": "https://ntfy.example.org/"})
        check(r.status == 200 and notify_mod.ntfy_server(db) == "https://ntfy.example.org", "ntfy server stored")
        r = await admin.post("/api/notify/test", json={"lang": "en"})
        check(r.status == 200 and (await r.json())["sent"] == 2 and sent[-1][1] == "Test message", f"test message to push and ntfy {sent[-2:]}")
        sent.clear()

        inv = hub.get("0000A000000001")
        inv.touch()
        await notifier.check()
        faults = [m for m in sent if m[0] == "push"]
        check(len(sent) == 2 and "Fehler" in faults[0][1] and "64" in faults[0][2] and "67" in faults[0][2], f"faults notified once per channel {sent}")
        check(sent[1][3:] == ("https://ntfy.example.org", "rect-test-0123456789"), "ntfy gets the same message")
        sent.clear()
        await notifier.check()
        check(sent == [], "active faults not repeated")
        inv.values["net.soc_av"] = (0.1, _time.time())
        inv.slaves = {k: (record, _time.time()) for k, (record, _) in inv.slaves.items()}  # still fresh on a slow computer
        await notifier.check()
        check(len(sent) == 2 and "10 %" in sent[0][2], f"battery low notified {sent[:1]}")
        sent.clear()
        await notifier.check(_time.time() + 16 * 60)
        check(len(sent) == 2 and "offline" in sent[0][1], f"offline notified {sent[:1]}")
        sent.clear()
        await notifier.check(_time.time() + 17 * 60)
        check(sent == [], "offline not repeated")
        await notifier.check()
        check(len(sent) == 2 and "wieder online" in sent[0][1], f"back online notified {sent[:1]}")
        sent.clear()
        inv.values["net.soc_av"] = (0.5, _time.time())
        await admin.post("/api/admin/notify", json={"mode": "selected"})
        inv.values.pop("fault[2].flt")
        await notifier.check()
        check(sent == [], "no messages without access")
        await admin.post("/api/admin/users/1/notify", json={"enabled": True})
        await notifier.check()
        check(len(sent) == 2 and "behoben" in sent[0][1], f"faults cleared notified {sent[:1]}")
        r = await admin.post("/api/notify/unsubscribe", json={"endpoint": "https://fcm.googleapis.com/fcm/send/t1"})
        check((await r.json())["devices"] == 0, "push subscription removed")

    # economics: tariffs, prices, calculation
    from rect import economics as eco
    sample_day = "2025-12-16"
    async with TestClient(TestServer(make_app(db, hub))) as admin:
        await admin.post("/api/login", json={"username": "admin", "password": "adminpass1"})
        base = "/api/inverters/0000A000000001"
        r = await admin.get(f"{base}/economics?period=2025-12")
        check(r.status == 403 and (await r.json())["error"] == "economics_disabled", "economics off by default")
        await admin.post("/api/admin/economics", json={"mode": "all"})
        rep = await (await admin.get(f"{base}/economics?period=2025-12")).json()
        check(rep["total"] and rep["total"]["benefit"] is None and rep["tariffs"] == {"import": False, "export": False},
              "report without tariffs: energy only")
        r = await admin.post(f"{base}/tariffs", json={"direction": "import", "valid_from": "2025-01-01", "kind": "fixed", "price": 1500})
        check(r.status == 400 and (await r.json())["error"] == "tariff_price_invalid", "price out of range rejected")
        r = await admin.post(f"{base}/tariffs", json={"direction": "import", "valid_from": "2025-01-01", "kind": "tou", "price": 30,
                                                      "windows": [{"from": "22:00", "to": "22:00", "price": 20}]})
        check(r.status == 400 and (await r.json())["error"] == "tariff_window_invalid", "empty time window rejected")
        r = await admin.post(f"{base}/tariffs", json={"direction": "import", "valid_from": "2025-01-01", "kind": "fixed", "price": 30})
        r2 = await admin.post(f"{base}/tariffs", json={"direction": "export", "valid_from": "2025-01-01", "kind": "fixed", "price": 8})
        check(r.status == 200 and r2.status == 200, "fixed tariffs saved")
        rep = await (await admin.get(f"{base}/economics?period=2025-12")).json()
        row = db.one("SELECT * FROM samples WHERE sn = '0000A000000001' ORDER BY ts LIMIT 1")
        h = live.BUCKET_S / 3600
        grid_in, grid_out, house = row["grid_in"] * h, row["grid_out"] * h, row["house"] * h
        expect_rev = grid_out / 1000 * 8 / 100
        expect_sav = max(house - grid_in, 0) / 1000 * 30 / 100
        day = next(x for x in rep["rows"] if x["key"] == sample_day)
        check(abs(day["revenue"] - expect_rev) < 1e-9 and abs(day["savings"] - expect_sav) < 1e-9
              and abs(day["benefit"] - expect_rev - expect_sav) < 1e-9, f"fixed prices applied {day['benefit']}")
        check(rep["total"]["autarky"] is not None and 0 <= rep["total"]["autarky"] <= 1, "autarky in 0..1")
        year = await (await admin.get(f"{base}/economics?period=2025")).json()
        check([x["key"] for x in year["rows"]] == ["2025-12"], "year report by month")

        # time-of-use: the sample lies inside the 22:00-06:00 window or not; check against the pricer
        await admin.post(f"{base}/tariffs", json={"direction": "import", "valid_from": "2025-06-01", "kind": "tou", "price": 40,
                                                  "windows": [{"from": "22:00", "to": "06:00", "price": 20}]})
        import sqlite3 as _sq
        conn = _sq.connect(db.path); conn.row_factory = _sq.Row
        pricer = eco.Pricer(conn, "0000A000000001", date.fromisoformat(sample_day), date.fromisoformat(sample_day))
        night = int(datetime(2025, 12, 16, 23, 30, tzinfo=config.TZ).timestamp())
        noon = int(datetime(2025, 12, 16, 12, 0, tzinfo=config.TZ).timestamp())
        check(pricer.at("import", night) == 20 and pricer.at("import", noon) == 40 and pricer.at("export", noon) == 8,
              "time-of-use window across midnight")
        check(abs(pricer.day_mean("import", date.fromisoformat(sample_day)) - (8 * 20 + 16 * 40) / 24) < 1e-9, "time-of-use day mean")

        # dynamic prices from CSV
        csv_text = "time;price\n2025-12-16T00:00;10,0\n2025-12-16T01:00;20,0\n2025-12-16T02:00;30\n"
        r = await admin.post(f"{base}/prices", json={"csv": "nonsense\nmore nonsense"})
        check(r.status == 400 and (await r.json())["error"] == "prices_csv_invalid", "bad CSV rejected")
        r = await admin.post(f"{base}/prices", json={"csv": csv_text})
        res = await r.json()
        check(r.status == 200 and res["rows"] == 3 and res["csv"]["count"] == 3, f"CSV prices stored {res}")
        await admin.post(f"{base}/tariffs", json={"direction": "import", "valid_from": "2025-12-01", "kind": "dynamic",
                                                  "source": "csv", "surcharge": 10, "vat": 19})
        pricer = eco.Pricer(conn, "0000A000000001", date.fromisoformat(sample_day), date.fromisoformat(sample_day))
        t1 = int(datetime(2025, 12, 16, 1, 30, tzinfo=config.TZ).timestamp())
        check(abs(pricer.at("import", t1) - (20 + 10) * 1.19) < 1e-9 and pricer.at("import", noon) is None, "dynamic price with surcharge and VAT")
        rep = await (await admin.get(f"{base}/economics?period=2025-12")).json()
        day = next(x for x in rep["rows"] if x["key"] == sample_day)
        check(day["cost"] is None and rep["total"]["benefit"] is None, "missing dynamic prices give no amount")
        conn.close()
        tariffs = (await (await admin.get(f"{base}/tariffs")).json())["tariffs"]
        check(len(tariffs) == 4 and tariffs[0]["direction"] == "export", "tariffs listed")
        for tr in tariffs:
            if tr["kind"] == "dynamic":
                r = await admin.delete(f"{base}/tariffs/{tr['id']}")
                check(r.status == 200, "tariff deleted")
        r = await admin.delete(f"{base}/tariffs/99999")
        check(r.status == 404, "unknown tariff 404")
        r = await admin.delete(f"{base}/prices")
        check(r.status == 200 and db.one("SELECT COUNT(*) AS n FROM prices")["n"] == 0, "uploaded prices deleted")
        market = eco.MarketPrices(db)
        calls = []

        async def fake_fetch(source, start, end):
            calls.append((source, start, end))
            return [(start, start + 3600, 12.5)] if start < _time.time() else []

        market.fetch = fake_fetch
        await admin.post(f"{base}/tariffs", json={"direction": "export", "valid_from": "2025-12-10", "kind": "dynamic",
                                                  "source": "awattar-de", "surcharge": 0, "vat": 0})
        await market.update()
        stored = db.one("SELECT COUNT(*) AS n FROM prices WHERE source = 'awattar-de'")["n"]
        check(calls and all(c[0] == "awattar-de" for c in calls) and len(calls) <= eco.MARKET_MAX_CHUNKS and stored == len(calls) - (1 if calls[-1][1] > _time.time() else 0),
              f"market prices fetched in chunks ({len(calls)} calls, {stored} rows)")
        calls.clear()
        await market.update()
        check(len(calls) <= 2, f"market prices continue where they stopped ({len(calls)} calls)")
        db.run("DELETE FROM tariffs WHERE source = 'awattar-de'")
        db.run("DELETE FROM prices")
        rows = eco.parse_csv("2025-12-16 00:00,10.5\n2025-12-16 00:15,11\n2025-12-16 00:30,12")
        check([r[1] - r[0] for r in rows] == [900, 900, 900], "CSV with comma separator and 15-minute steps")
        async with TestClient(TestServer(make_app(db, hub))) as anon:
            r = await anon.get(f"{base}/tariffs")
            check(r.status == 401, "tariffs need login")

    # branding: name, colours with contrast check, logo with icons, source link stays
    from rect import brand as brand_mod
    import base64 as _b64, io as _io
    from PIL import Image as _Image
    async with TestClient(TestServer(make_app(db, hub))) as admin:
        await admin.post("/api/login", json={"username": "admin", "password": "adminpass1"})
        page = await (await admin.get("/")).text()
        check("<title>ReCT</title>" in page and "/brand.css?v=" in page and "__BRAND" not in page, "index without branding")
        cfg = await (await admin.get("/api/config")).json()
        check(cfg["brand"]["name"] == "ReCT" and cfg["brand"]["custom"] is False, "config brand default")
        check((await (await admin.get("/brand.css")).text()) == "", "no brand CSS by default")
        r = await admin.get("/brand/icon-192.png")
        check(r.status == 200 and (await r.read())[:4] == b"\x89PNG", "default icon served as fallback")
        check((await admin.get("/brand/../rect.db")).status == 404 and (await admin.get("/brand/whatever")).status == 404,
              "only known brand files")
        r = await admin.post("/api/admin/brand", json={"name": "Solar Werk", "footer": "", "colors": {"accent": "#ffff00"}})
        check(r.status == 400 and (await r.json())["error"] == "brand_contrast_accent", "unreadable accent rejected")
        r = await admin.post("/api/admin/brand", json={"name": "Solar Werk", "footer": "",
                                                       "colors": {"light": {"text": "#eeeeee"}}})
        check(r.status == 400 and (await r.json())["error"] == "brand_contrast_text", "unreadable text colour rejected")
        r = await admin.post("/api/admin/brand", json={"name": "x" * 41, "footer": "", "colors": {}})
        check(r.status == 400 and (await r.json())["error"] == "brand_name_invalid", "long name rejected")
        r = await admin.post("/api/admin/brand", json={"name": "Solar <Werk>", "footer": "Hilfe: 0800 123",
                                                       "colors": {"accent": "#1d4ed8", "dark": {"bg": "#000000"}}})
        check(r.status == 200 and (await r.json())["brand"]["custom"], "branding saved")
        page = await (await admin.get("/")).text()
        check("<title>Solar &lt;Werk&gt;</title>" in page and 'content="#1d4ed8"' in page, "index uses name (escaped) and colour")
        css_text = await (await admin.get("/brand.css")).text()
        check("--accent: #1d4ed8" in css_text and "prefers-color-scheme: dark" in css_text and "--bg: #000000" in css_text,
              "brand CSS overrides variables")
        man = await (await admin.get("/manifest.webmanifest")).json()
        check(man["name"] == "Solar <Werk>" and man["theme_color"] == "#1d4ed8" and all(i["src"].startswith("/brand/") for i in man["icons"]),
              "manifest uses branding")
        r = await admin.post("/api/admin/brand/logo", json={"image": "data:image/svg+xml;base64," + _b64.b64encode(b"<svg onload='x'/>").decode()})
        check(r.status == 400 and (await r.json())["error"] == "brand_logo_invalid", "SVG logo rejected")
        small = _io.BytesIO(); _Image.new("RGB", (64, 64), "red").save(small, "PNG")
        r = await admin.post("/api/admin/brand/logo", json={"image": _b64.b64encode(small.getvalue()).decode()})
        check(r.status == 400 and (await r.json())["error"] == "brand_logo_size", "tiny logo rejected")
        rev_before = db.setting("brand.rev")
        logo = _io.BytesIO(); _Image.new("RGBA", (600, 300), (200, 30, 30, 255)).save(logo, "WEBP")
        r = await admin.post("/api/admin/brand/logo", json={"image": "data:image/webp;base64," + _b64.b64encode(logo.getvalue()).decode()})
        check(r.status == 200 and db.setting("brand.rev") != rev_before, "WebP logo accepted")
        sizes = {}
        for name in ("logo", "icon-192.png", "icon-512.png", "icon-maskable-512.png", "apple-touch-icon.png", "favicon"):
            data = await (await admin.get(f"/brand/{name}")).read()
            sizes[name] = _Image.open(_io.BytesIO(data)).size
        check(sizes == {"logo": (512, 512), "icon-192.png": (192, 192), "icon-512.png": (512, 512),
                        "icon-maskable-512.png": (512, 512), "apple-touch-icon.png": (180, 180), "favicon": (32, 32)},
              f"icons made from logo {sizes}")
        corner = _Image.open(config.DATA_DIR / "brand" / "icon-maskable-512.png").getpixel((0, 0))
        check(corner[:3] == (0x1d, 0x4e, 0xd8), "maskable icon on accent colour")
        async with TestClient(TestServer(make_app(db, hub))) as anon:
            r = await anon.post("/api/admin/brand", json={"name": "Evil", "footer": "", "colors": {}})
            check(r.status in (401, 403), "branding needs admin")
            check((await anon.get("/brand/logo")).status == 200, "logo public (login page)")
        r = await admin.delete("/api/admin/brand/logo")
        check(r.status == 200 and not (config.DATA_DIR / "brand" / "logo.png").exists(), "logo removed")
        await admin.post("/api/admin/brand", json={"name": "", "footer": "", "colors": {}})
        cfg = await (await admin.get("/api/config")).json()
        check(cfg["brand"] == {**cfg["brand"], "name": "ReCT", "custom": False}, "branding reset")

    # history import: a fake inverter answers the log requests over its portal connection
    import time as _time
    from datetime import timedelta as _td
    from rctclient.frame import ReceiveFrame as _RF
    from rect import history, ingest
    history.START_DELAY_S = 0
    history.REQUEST_PAUSE_S = 0
    history.REQUEST_TIMEOUT_S = 0.3
    ingest.POLL_INTERVAL_S = 0.2
    real_gaps_due, history.gaps_due = history.gaps_due, lambda hub, inv: False  # tested on its own below
    try:
        history.log_request(REGISTRY.get_by_name("wifi.server_ip").object_id, 0)
        check(False, "log requests only to log ids")
    except ValueError:
        check(True, "log requests only to log ids")
    sn9 = "0000A000000009"
    today = datetime.now(config.TZ).date()
    d1, d2, d3 = (today - _td(days=k) for k in (1, 2, 3))
    d1_start, d1_end = live.day_bounds(d1)
    d2_start, d2_end = live.day_bounds(d2)
    d3_start, d3_end = live.day_bounds(d3)
    t_now = int(_time.time())
    log_first = d3_start + 12 * 3600  # the 5-minute log begins at noon three days ago
    log_last = t_now // 300 * 300
    minute_values = {"ea": 600.0, "eb": 0.0, "eext": 0.0, "eload": 400.0, "egrid_load": 100.0,
                     "egrid_feed": -50.0, "ebat": 200.0, "soc": 0.5}
    log_ahead = 2 * 3600  # the logs carry times of the inverter's clock, two hours ahead of UTC here

    def pv2_at(t: int) -> float:  # tells the 5-minute values of a day apart
        return (t // 300 % 288) / 1000

    utc_midnight = t_now // 86400 * 86400
    day_ends = [utc_midnight - k * 86400 - 1 for k in range(1, 101)]  # 23:59:59 of the last 100 days
    day_values = {"ea": 5000.0, "eb": 0.0, "eext": 0.0, "eload": 20000.0, "egrid_load": 15000.0, "egrid_feed": -100.0}
    # yesterday was recorded by ReCT, but only in part: it must stay as it is
    db.run("INSERT INTO samples (sn, ts, pv1) VALUES (?, ?, 111.0)", sn9, d1_start + 3600)
    hub.update_daily(sn9, d1)
    seen = []
    dropped = []  # the first answer of one log is lost, like on the real inverter now and then

    def log_answer(name: str, until: int) -> bytes | None:
        """None: no answer, like the real inverter for times before the oldest entry of a log."""
        kind, key = name.split(".")[1].split("_", 1)
        key = key[: -len("_log_ts")]
        if kind == "minutes":  # like the real inverter: back to the start of the day, at most 287 entries
            day0 = until // 86400 * 86400
            points = [(t + log_ahead, pv2_at(t) if key == "eb" else minute_values[key])
                      for t in range(log_first, log_last + 1, 300) if day0 <= t + log_ahead <= until][-287:]
            if until < log_first + log_ahead:
                return None
        else:
            points = [(t, day_values[key]) for t in day_ends if t <= until][:288]
            if not points:
                return None
            if points and len(points) < 288:
                points.append((946857599, 1.0))  # unset entry from the year 2000
        return struct.pack(">I", until) + b"".join(struct.pack(">If", t, v) for t, v in points)

    clock_id = REGISTRY.get_by_name(live.CLOCK).object_id
    clock_dst_id = REGISTRY.get_by_name(live.CLOCK_DST).object_id
    clock_ahead = [-10 * 365 * 86400]  # not set

    def clock_frame() -> bytes:
        return make_frame(Command.RESPONSE, clock_id, struct.pack(">I", int(time.time()) + clock_ahead[0]))

    async def fake_inverter(reader, w):
        fr = _RF()
        while True:
            data = await reader.read(4096)
            if not data:
                return
            buf = memoryview(data)
            while buf:
                used = fr.consume(buf)
                if fr.complete():
                    seen.append((fr.command, fr.id))
                    if fr.command == Command.READ and fr.id == clock_id:
                        w.write(clock_frame())
                    if fr.command == Command.READ and fr.id == clock_dst_id:  # off: the test may run on any day
                        w.write(make_frame(Command.RESPONSE, clock_dst_id, b"\0"))
                    if fr.command == Command.WRITE and fr.id in history.ALLOWED_IDS:
                        until = struct.unpack(">i", bytes(fr.data))[0]
                        name = REGISTRY.get_by_id(fr.id).name
                        if name == "logger.minutes_eext_log_ts" and not dropped:
                            dropped.append(until)
                            fr = _RF()
                            buf = buf[used:]
                            continue
                        # an answer to another client first, as the real inverter sends to all connections
                        for answer in (log_answer(name, until - 86400), log_answer(name, until)):
                            if answer is not None:
                                w.write(make_frame(Command.LONG_RESPONSE, fr.id, answer))
                    fr = _RF()
                buf = buf[used:]

    async def connect_fake():
        r, w = await asyncio.open_connection("127.0.0.1", port)
        for name, value in (("battery.bms_sn", "0000B000000009"), ("inverter_sn", sn9)):
            info = REGISTRY.get_by_name(name)
            w.write(make_frame(Command.RESPONSE, info.object_id, encode_value(info.response_data_type, value)))
        await w.drain()
        return w, asyncio.create_task(fake_inverter(r, w))

    w9, responder = await connect_fake()
    await asyncio.sleep(0.2)
    hub.register(sn9)  # as when an admin assigns it
    await asyncio.sleep(0.5)
    # ReCT records since yesterday; the day before yesterday holds one value of an earlier, incomplete import
    db.run("UPDATE inverters SET first_seen = ? WHERE sn = ?", d1_start, sn9)
    db.run("INSERT INTO samples (sn, ts, pv1, house) VALUES (?, ?, 600.0, 400.0)", sn9, d2_start + 7200)
    check(not any(c == Command.WRITE for c, _ in seen) and not history.state(hub, sn9)["last_done"],
          "no import without an admin request")
    async with TestClient(TestServer(make_app(db, hub))) as admin:
        await admin.post("/api/login", json={"username": "admin", "password": "adminpass1"})
        r = await admin.post(f"/api/admin/inverters/{sn9}/history", json={})
        check(r.status == 200 and (await r.json())["requested"], "admin requests an import")
        lst = await (await admin.get("/api/admin/inverters")).json()
        check(next(i for i in lst if i["sn"] == sn9)["history"]["requested"], "import state in the admin list")
        check((await admin.post("/api/admin/inverters/0000X/history", json={})).status == 404, "import of unknown inverter refused")
        async with TestClient(TestServer(make_app(db, hub))) as anon:
            check((await anon.post(f"/api/admin/inverters/{sn9}/history", json={})).status in (401, 403), "import needs admin")
    await asyncio.sleep(0.5)
    check(not hub.get(sn9).log_clock().plausible and not any(c == Command.WRITE for c, _ in seen),
          "no import while the inverter's clock is not set")
    clock_ahead[0] = log_ahead + 40  # and some drift
    w9.write(clock_frame())
    await asyncio.sleep(0.1)
    clock = hub.get(sn9).log_clock()
    check(clock.offset == log_ahead and not clock.dst, f"clock of the inverter read ({clock.offset} s ahead)")
    for _ in range(400):  # same connection: the inverter keeps it open while ReCT polls
        await asyncio.sleep(0.1)
        if history.state(hub, sn9)["last_done"]:
            break
    st = history.state(hub, sn9)
    check(st["last_done"] and not st["running"] and not st["requested"] and st["days"] >= 95, f"history import complete {st}")
    writes = [i for c, i in seen if c == Command.WRITE]
    check(writes and all(i in history.ALLOWED_IDS for i in writes) and all(c in (Command.READ, Command.WRITE) for c, _ in seen),
          "only READ and log requests sent")
    eext = REGISTRY.get_by_name("logger.minutes_eext_log_ts").object_id
    check(dropped and sum(1 for c, i in seen if i == eext) > 1 and not history.retry_at.get(sn9),
          "import started on the open connection, lost answer asked again")

    def count(start, end):
        return db.one("SELECT COUNT(*) AS n FROM samples WHERE sn = ? AND ts >= ? AND ts < ?", sn9, start, end)["n"]

    check(count(d1_start, d1_end) == 1 and db.one("SELECT pv1 FROM samples WHERE sn = ? AND ts = ?", sn9, d1_start + 3600)["pv1"] == 111.0,
          "recorded day untouched, not even its gaps")
    check(count(d2_start, d2_end) == (d2_end - d2_start) // 300, f"imported day completed ({count(d2_start, d2_end)})")
    check(db.one("SELECT 1 FROM history_days WHERE sn = ? AND day = ?", sn9, d2.isoformat())
          and not db.one("SELECT 1 FROM history_days WHERE sn = ? AND day = ?", sn9, d1.isoformat()), "imported days marked")
    check(count(d3_start, d3_end) == (d3_end - log_first) // 300 + 1, f"day only partly in the log: what the log has ({count(d3_start, d3_end)})")
    check(count(live.day_bounds(today)[0], t_now + 86400) == 0, "running day never imported")
    check(count(0, d3_start) == 0, "nothing before the log")
    row = db.one("SELECT * FROM samples WHERE sn = ? AND ts = ?", sn9, d2_start + 3600)
    check(row is not None and row["pv1"] == 600 and row["house"] == 400 and row["grid_out"] == 50 and row["bat_out"] == 200
          and row["bat_in"] == 0 and row["soc"] == 50 and row["pv_slave"] is None and row["ext"] is None,
          f"imported 5-minute row mapped {dict(row) if row else None}")
    pv2 = db.q("SELECT ts, pv2 FROM samples WHERE sn = ? AND pv2 IS NOT NULL AND ts >= ?", sn9, d3_start)
    check(len(pv2) > 300 and all(abs(r["pv2"] - pv2_at(r["ts"] + 300)) < 1e-6 for r in pv2), "log times converted to UTC")
    check(abs(db.one("SELECT pv_wh FROM daily WHERE sn = ? AND day = ?", sn9, d1.isoformat())["pv_wh"] - 111 * 300 / 3600) < 1e-6,
          "day total of the recorded day unchanged")
    check(abs(db.one("SELECT pv_wh FROM daily WHERE sn = ? AND day = ?", sn9, d2.isoformat())["pv_wh"] - 600 * 24) < 30,
          "day total of an imported day from its 5-minute values")
    old_day = _time.strftime("%Y-%m-%d", _time.gmtime(day_ends[20]))
    d = db.one("SELECT * FROM daily WHERE sn = ? AND day = ?", sn9, old_day)
    check(d is not None and d["pv_wh"] == 5000 and d["house_wh"] == 20000 and d["import_wh"] == 15000 and d["export_wh"] == 100
          and d["charge_wh"] is None, f"day total from the day log {dict(d) if d else None}")
    check(db.one("SELECT 1 FROM daily WHERE sn = ? AND day < '2001-01-01'", sn9) is None, "unset year-2000 entries skipped")
    before = len(seen)
    await history.run(lambda oid, ts: asyncio.sleep(0, {}), hub, hub.get(sn9), clock)
    check(len(seen) == before and not history.state(hub, sn9)["requested"], "no further run without a new request")
    responder.cancel()
    w9.close()

    # gaps: missing 5-minute values of recorded days are filled on their own when the inverter connects
    history.gaps_due = real_gaps_due
    check(not real_gaps_due(hub, live.Inverter(hub, "0000A000000098")), "no gap filling for unregistered inverters")
    d1_pv = db.one("SELECT pv_wh FROM daily WHERE sn = ? AND day = ?", sn9, d1.isoformat())["pv_wh"]
    seen.clear()
    w9, responder = await connect_fake()
    full_d1 = (d1_end - d1_start) // 300
    for _ in range(300):
        await asyncio.sleep(0.1)
        if not history.missing_buckets(hub, hub.get(sn9)):
            break
    check(count(d1_start, d1_end) == full_d1, f"gaps of a recorded day filled ({count(d1_start, d1_end)} of {full_d1})")
    check(db.one("SELECT pv1 FROM samples WHERE sn = ? AND ts = ?", sn9, d1_start + 3600)["pv1"] == 111.0,
          "recorded value kept when filling gaps")
    check(not db.one("SELECT 1 FROM history_days WHERE sn = ? AND day = ?", sn9, d1.isoformat()),
          "a filled day stays a recorded day")
    check(db.one("SELECT pv_wh FROM daily WHERE sn = ? AND day = ?", sn9, d1.isoformat())["pv_wh"] > d1_pv + 1000,
          "day total includes the filled values")
    pv2 = db.q("SELECT ts, pv2 FROM samples WHERE sn = ? AND pv2 IS NOT NULL AND ts >= ?", sn9, d1_start)
    check(pv2 and all(abs(r["pv2"] - pv2_at(r["ts"] + 300)) < 1e-6 for r in pv2), "filled values at their true time")
    today_start = live.day_bounds(today)[0]
    check(count(today_start, t_now // 300 * 300 - 300) == (t_now // 300 * 300 - 300 - today_start) // 300,
          "gaps of today filled up to the open buckets")
    writes = [i for c, i in seen if c == Command.WRITE]
    check(writes and all(i in history.ALLOWED_IDS for i in writes), "gap filling sends only log requests")
    check(history.missing_buckets(hub, hub.get(sn9)) == [], "nothing left to fill")
    history.next_gap_check.pop(sn9, None)
    before = len(seen)
    await asyncio.sleep(1)
    check(len([1 for c, _ in seen[before:] if c == Command.WRITE]) == 0, "filled or tried gaps not asked for again")
    responder.cancel()
    w9.close()

    # gaps the log does not have are given up after some tries, also across restarts (stored in the database)
    sn7 = "0000A000000097"
    db.run("INSERT INTO inverters (sn, first_seen, last_seen) VALUES (?, ?, ?)", sn7, t_now - 40 * 86400, t_now)
    inv7, left = live.Inverter(hub, sn7), []
    left.append(len(history.missing_buckets(hub, inv7)))
    check(28 * 288 - 3 <= left[0] <= 28 * 288, f"gaps of 28 days found ({left[0]})")
    db.run("UPDATE inverters SET first_seen = ? WHERE sn = ?", t_now - 7200, sn7)
    async def broken_log(oid, ts):
        raise ConnectionResetError
    history.next_gap_check[sn7] = _time.monotonic() + 600
    await history.fill_gaps(broken_log, hub, inv7)
    check(sn7 not in history.next_gap_check, "interrupted gap filling continues with the next connection")
    for _ in range(3):
        left.append(len(history.missing_buckets(hub, inv7)))
        await history.fill_gaps(lambda oid, ts: asyncio.sleep(0, {}), hub, inv7)
    check(left[1] == left[2] == left[3] > 0 and history.missing_buckets(hub, inv7) == [], f"unfillable gaps given up after three tries {left}")

    # the clock of an inverter: local time, set one hour wrong
    from datetime import timezone
    def utc(*a):
        return int(datetime(*a, tzinfo=timezone.utc).timestamp())
    lc = live.LogClock(7200, utc(2026, 12, 23, 14))
    check(lc.to_log(utc(2026, 9, 25, 10)) - utc(2026, 9, 25, 10) == 10800
          and lc.to_log(utc(2026, 12, 1, 10)) - utc(2026, 12, 1, 10) == 7200, "clock follows daylight saving time")
    hours = range(utc(2026, 3, 1), utc(2026, 12, 1), 900)
    off = [t for t in hours if lc.to_utc(lc.to_log(t)) != t]
    check(len(off) == 4 and all(utc(2026, 10, 25, 0) <= t < utc(2026, 10, 25, 2) for t in off),
          f"log times converted back, except one of the two equal hours in autumn ({len(off)})")
    fixed = live.LogClock(7200, utc(2026, 12, 23, 14), dst=False)
    check(fixed.to_utc(fixed.to_log(utc(2026, 7, 1))) == utc(2026, 7, 1) and fixed.to_log(0) == 7200, "clock without daylight saving time")
    iv, now = hub.get(sn9), time.time()
    saved = iv.values[live.CLOCK]
    offsets = []
    for drift in (128, 285, 500):  # a clock that gained this many seconds since it was set
        iv.values[live.CLOCK] = (int(now) + 3600 + drift, now)
        offsets.append(iv.log_clock().offset - 3600)
    iv.values[live.CLOCK] = saved
    check(offsets == [0, 300, 600], f"drift of the clock corrected to whole 5 minutes ({offsets})")

    # values stored before ReCT knew about that clock move to their true time, once
    sn8 = "0000A000000008"
    first8 = utc(2026, 12, 17, 9, 30)
    db.run("INSERT INTO inverters (sn, first_seen, last_seen) VALUES (?, ?, ?)", sn8, first8, first8)
    db.run("INSERT INTO history_import (sn, last_done) VALUES (?, 1)", sn8)

    def put(ts, pv1, u_max=None):
        db.run("INSERT INTO samples (sn, ts, pv1, pv2, house, grid_in, grid_out, u_max) VALUES (?, ?, ?, 0, 400, 100, 0, ?)",
               sn8, ts, pv1, u_max)

    def pv_at(ts):
        r8 = db.one("SELECT pv1 FROM samples WHERE sn = ? AND ts = ?", sn8, ts)
        return r8 and r8["pv1"]
    for day in ("2026-09-26", "2026-12-16"):
        db.run("INSERT INTO history_days (sn, day) VALUES (?, ?)", sn8, day)
    db.run("INSERT INTO daily (sn, day, pv_wh) VALUES (?, '2026-09-25', 7777)", sn8)
    put(utc(2026, 9, 26, 13), 500.0)  # truly 10:00 UTC
    put(utc(2026, 9, 25, 22), 5.0)  # truly on the day before, which has a day total only
    put(utc(2026, 12, 16, 13), 300.0)  # truly 11:00 UTC
    put(utc(2026, 12, 18, 10), 111.1, 230.5)  # recorded
    put(utc(2026, 12, 18, 11), 111.3)  # recorded without a voltage
    put(utc(2026, 12, 18, 12), 200.0)  # filled, truly 10:00 UTC, where a recorded value exists
    put(utc(2026, 12, 18, 14, 5), 250.0)  # filled, truly 12:05 UTC
    await history.correct_times(hub, sn8, lc)
    got = [r["ts"] for r in db.q("SELECT ts FROM samples WHERE sn = ? ORDER BY ts", sn8)]
    check(got == [utc(2026, 9, 26, 10), utc(2026, 12, 16, 11), utc(2026, 12, 18, 10), utc(2026, 12, 18, 11), utc(2026, 12, 18, 12, 5)]
          and pv_at(got[0]) == 500 and pv_at(got[1]) == 300 and pv_at(got[2]) == 111.1 and pv_at(got[4]) == 250,
          f"values from the log moved, recorded ones kept {[(datetime.fromtimestamp(t, timezone.utc).isoformat(), pv_at(t)) for t in got]}")
    check(db.one("SELECT pv_wh FROM daily WHERE sn = ? AND day = '2026-09-25'", sn8)["pv_wh"] == 7777
          and abs(db.one("SELECT pv_wh FROM daily WHERE sn = ? AND day = '2026-12-16'", sn8)["pv_wh"] - 25) < 1e-6,
          "day totals after the correction")
    check(history.times_correct(hub, sn8) and history.requested(hub, sn8), "corrected once, import continues")
    check((config.DATA_DIR / "backup" / "before-log-times.db").exists(), "copy of the database kept before the correction")

    # slave history: the file of tools/slave_history.py, uploaded by an admin, completes imported days only
    inv9 = hub.get(sn9)
    inv9.update("net.slave_data", slave_record(0x11111111, "TEST SLAVE 9", 0.0, 0.0, 0.5, "2.3.5689", "0000A000000010"))
    stamps = list(range(d3_start + 300, d1_end + 1, 300))
    slave_file = {
        "format": "rect-slave-history", "version": 2, "sn": "0000A000000010", "name": "TEST SLAVE 9",
        "clock": {"time": t_now + log_ahead, "at": t_now, "dst": False},
        "minutes": {"step": 300, "start": stamps[0] + log_ahead, "pv1": [300.0] * len(stamps), "pv2": [0.0] * len(stamps),
                    "battery": [-100.0] * len(stamps), "soc": [0.3] * len(stamps)},
        "days": {"pv1": {old_day: 4000.0}, "pv2": {old_day: 0.0}},
    }
    url = f"/api/admin/inverters/{sn9}/slave-history"
    async with TestClient(TestServer(make_app(db, hub))) as admin:
        await admin.post("/api/login", json={"username": "admin", "password": "adminpass1"})
        lst = await (await admin.get("/api/admin/inverters")).json()
        check(next(i for i in lst if i["sn"] == sn9)["has_slaves"], "admin list shows slaves")
        r = await admin.post(url, json=slave_file)
        res = await r.json()
        check(r.status == 200 and res["slave"] == "0000A000000010" and res["days"] == 2 and res["day_totals"] == 1
              and res["samples"] == count(d2_start, d2_end) + count(d3_start, d3_end), f"slave history added {res}")
        row = db.one("SELECT * FROM samples WHERE sn = ? AND ts = ?", sn9, d2_start + 3600)
        check(row["pv_slave"] == 300 and row["bat_in"] == 100 and row["bat_out"] == 200 and abs(row["soc"] - 40) < 1e-9,
              f"slave values added to an imported day {dict(row)}")
        check(db.one("SELECT pv_slave FROM samples WHERE sn = ? AND ts = ?", sn9, d1_start + 3600)["pv_slave"] is None,
              "recorded day untouched by the slave history")
        check(abs(db.one("SELECT pv_wh FROM daily WHERE sn = ? AND day = ?", sn9, d2.isoformat())["pv_wh"] - 900 * 24) < 50,
              "day total includes the slave")
        check(db.one("SELECT pv_wh FROM daily WHERE sn = ? AND day = ?", sn9, old_day)["pv_wh"] == 9000,
              "slave day total added to a day-only day")
        res = await (await admin.post(url, json=slave_file)).json()
        check(res["samples"] == 0 and res["days"] == 0 and res["day_totals"] == 0
              and db.one("SELECT pv_slave FROM samples WHERE sn = ? AND ts = ?", sn9, d2_start + 3600)["pv_slave"] == 300,
              f"second upload changes nothing {res}")
        r = await admin.post(url, json={**slave_file, "sn": "0000A000000011"})
        check(r.status == 400 and (await r.json())["error"] == "not_a_slave", "file of another inverter refused")
        r = await admin.post(url, json={**slave_file, "minutes": {**slave_file["minutes"], "pv1": ["x"]}})
        check(r.status == 400 and (await r.json())["error"] == "invalid_file", "invalid file refused")
        r = await admin.post(url, json={**slave_file, "version": 1})
        check(r.status == 400 and (await r.json())["error"] == "outdated_file", "file without the slave's clock refused")
        r = await admin.post(url, json={**slave_file, "clock": {"time": 5, "at": t_now, "dst": False}})
        check(r.status == 400 and (await r.json())["error"] == "invalid_file", "file with an unset clock refused")
        async with TestClient(TestServer(make_app(db, hub))) as anon:
            check((await anon.post(url, json=slave_file)).status in (401, 403), "slave history needs admin")

    # language files: same keys everywhere, every API error code translated
    import re
    # forecast, battery health, monitoring, reports
    from rect import insights, plant as plant_mod
    from rect import notify as notify_mod2
    from datetime import timedelta as _td
    import time as _t
    inv5 = hub.attach("0000A000000005", "test")
    hub.register(inv5.sn)
    for name, value in {
        "power_mng.n_batteries": 1, "dc_conv.dc_conv_struct[0].p_dc_lp": 4000.0, "dc_conv.dc_conv_struct[1].p_dc_lp": 2000.0,
        "g_sync.p_ac_grid_sum_lp": -6000.0, "g_sync.p_ac_load_sum_lp": 500.0, "battery.soh": 0.95, "battery.cycles": 300.0,
        "battery.temperature": 21.0, "iso_struct.Riso": 800000.0, "iso_struct.r_min": 400000.0, "g_sync.u_l_rms[0]": 254.0,
        "g_sync.u_l_rms[1]": 231.0, "g_sync.u_l_rms[2]": 232.0, "buf_v_control.power_reduction_max_solar_grid": 6100.0,
        "power_mng.bat_next_calib_date": 1800000000,
    }.items():
        inv5.update(name, value)
    t5 = _t.time()
    inv5.accumulate(t5)
    inv5.accumulate(t5 + 10)
    hub.flush(inv5)
    today5 = datetime.fromtimestamp(t5, config.TZ).date().isoformat()
    st = db.one("SELECT * FROM daily_stats WHERE sn = ? AND day = ?", inv5.sn, today5)
    check(st is not None and abs(st["soh"] - 0.95) < 1e-6 and st["cycles"] == 300 and st["u_max"] == 254 and st["u_high_s"] == 20
          and st["limit_s"] == 20 and st["riso_min"] == 800000 and st["bat_temp_min"] == 21 and st["calib_ts"] == 1800000000,
          f"daily stats written {dict(st) if st else None}")
    s5 = db.one("SELECT u_max FROM samples WHERE sn = ? ORDER BY ts DESC LIMIT 1", inv5.sn)
    check(s5 and s5["u_max"] == 254, "highest voltage per sample")
    inv5.update("iso_struct.Riso", 700000.0)
    inv5.update("g_sync.u_l_rms[0]", 250.0)
    inv5.update("battery.temperature", 25.0)
    inv5.accumulate(t5 + 20)
    hub.flush(inv5)
    st = db.one("SELECT * FROM daily_stats WHERE sn = ? AND day = ?", inv5.sn, today5)
    check(st["riso_min"] == 700000 and st["u_max"] == 254 and st["u_high_s"] == 20 and st["limit_s"] == 30
          and st["bat_temp_min"] == 21 and st["bat_temp_max"] == 25, f"daily stats merged {dict(st)}")

    # warnings: insulation far below its usual value, one string far below its usual share
    for i in range(1, 12):
        d = date(2025, 11, i)
        db.run("INSERT INTO daily_stats (sn, day, riso_min, r_min) VALUES (?, ?, ?, ?)", inv5.sn, d.isoformat(),
               2e6 if i < 11 else 0.6e6, 4e5)
        noon = int(datetime(2025, 11, i, 10, tzinfo=config.TZ).timestamp())
        for k in range(24):
            db.run("INSERT INTO samples (sn, ts, pv1, pv2) VALUES (?, ?, ?, ?)", inv5.sn, noon + k * 300, 1000.0,
                   1000.0 if i < 11 else 200.0)
    iso = insights.iso_warning(db, inv5.sn, date(2025, 11, 11))
    check(iso and iso["usual"] == 2e6, f"insulation warning {iso}")
    check(insights.iso_warning(db, inv5.sn, date(2025, 11, 10)) is None, "no insulation warning on a normal day")
    sw = insights.string_warning(db, inv5.sn, date(2025, 11, 11))
    check(sw and sw["string"] == 2 and abs(sw["usual"] - 0.5) < 1e-6, f"string warning {sw}")
    check(insights.string_warning(db, inv5.sn, date(2025, 11, 10)) is None, "no string warning on a normal day")

    # weather services: answers parsed, nothing leaves the server while the feature is off
    calls = []

    async def fake_get(url, params):
        calls.append((url, params))
        if "lat" in params:
            return {"outputs": {"monthly": {"fixed": [{"month": m, "E_m": 100.0} for m in range(1, 13)]}}}
        start = int(datetime.fromisoformat(today5).replace(tzinfo=config.TZ).timestamp()) // 3600 * 3600
        return {"hourly": {"time": [start + h * 3600 for h in range(48)], "global_tilted_irradiance": [500.0] * 48}}

    try:
        plant_mod.check_setup({"lat": 99, "lon": 9, "arrays": [{"kwp": 5, "tilt": 30, "azimuth": 180}]})
        check(False, "bad latitude refused")
    except plant_mod.InvalidSetup as exc:
        check(exc.code == "invalid_location", "bad latitude refused")
    weather = plant_mod.Weather(db)
    weather._get = fake_get
    async with TestClient(TestServer(make_app(db, hub, weather=weather))) as admin:
        await admin.post("/api/login", json={"username": "admin", "password": "adminpass1"})
        b5 = f"/api/inverters/{inv5.sn}"
        r = await admin.get(f"{b5}/forecast")
        check(r.status == 403 and (await r.json())["error"] == "forecast_disabled", "forecast off by default")
        for f in ("battery", "monitoring", "reports"):
            r = await admin.get(f"{b5}/{'report' if f == 'reports' else f}")
            check(r.status == 403 and (await r.json())["error"] == f"{f}_disabled", f"{f} off by default")
        r = await admin.post(f"{b5}/plant", json={"lat": 48.1, "lon": 11.6, "arrays": [{"kwp": 5, "tilt": 30, "azimuth": 180}]})
        check(r.status == 403, "plant setup needs the feature")
        await admin.post(f"{b5}/plant", json={})  # refused
        await weather.update()
        check(calls == [], "no weather requests while the forecast is off")
        for f in ("forecast", "battery", "monitoring", "reports"):
            await admin.post(f"/api/admin/{f}", json={"mode": "all"})
        me = await (await admin.get("/api/me")).json()
        check(all(me[f] for f in ("forecast", "battery", "monitoring", "reports")), "features in /api/me")
        r = await admin.post(f"{b5}/plant", json={"lat": 48.1, "lon": 11.6, "arrays": [{"kwp": 5, "tilt": 30, "azimuth": 400}]})
        check(r.status == 400 and (await r.json())["error"] == "invalid_arrays", "bad azimuth refused")
        setup = {"lat": 48.13742, "lon": 11.57549, "loss": 10,
                 "arrays": [{"kwp": 5, "tilt": 30, "azimuth": 90}, {"kwp": 3, "tilt": 30, "azimuth": 270}]}
        r = await admin.post(f"{b5}/plant", json=setup)
        check(r.status == 200, "plant setup saved")
        await weather.update()
        fc_calls = [p for u, p in calls if "latitude" in p]
        check(len(fc_calls) == 2 and fc_calls[0]["latitude"] == 48.14 and fc_calls[0]["longitude"] == 11.58
              and fc_calls[0]["azimuth"] == -90 and fc_calls[1]["azimuth"] == 90, f"forecast request: rounded, south = 0 {fc_calls[:1]}")
        pv_calls = [p for u, p in calls if "lat" in p]
        check(len(pv_calls) == 2 and pv_calls[0]["aspect"] == -90 and pv_calls[0]["lat"] == 48.14, f"PVGIS request {pv_calls[:1]}")
        got = await (await admin.get(f"{b5}/plant")).json()
        check(got["setup"]["arrays"][1]["azimuth"] == 270, "plant setup read back")
        fc = await (await admin.get(f"{b5}/forecast")).json()
        hour = next(h for h in fc["days"][0]["hours"] if h["expected_w"] is not None)
        check(abs(hour["expected_w"] - 500 * 8 * 0.9) < 1e-6, f"expected power of both arrays {hour['expected_w']}")
        tg = await (await admin.get(f"{b5}/target?year=2025")).json()
        check(tg["expected_year_kwh"] == 2400 and tg["months"][10]["expected_kwh"] == 200, f"expected yield per month {tg['expected_year_kwh']}")
        calls.clear()
        await weather.update()
        check(len([p for u, p in calls if "lat" in p]) == 0, "PVGIS fetched once per setup")
        bat = await (await admin.get(f"{b5}/battery")).json()
        check(bat["current"]["soh"] == 0.95 and bat["days"] and bat["days"][-1]["cycles"] == 300, f"battery view {bat['current']}")
        mon = await (await admin.get(f"{b5}/monitoring")).json()
        check(mon["days"] and mon["days"][-1]["u_high_s"] == 20 and mon["u_high_v"] == 253, "monitoring view")
        db.run("INSERT INTO daily (sn, day, pv_wh, ext_wh, house_wh, import_wh, export_wh, charge_wh, discharge_wh) "
               "VALUES (?, '2025-11-05', 20000, 0, 10000, 2000, 12000, 3000, 2500), (?, '2024-11-05', 10000, 0, 9000, 3000, 4000, 0, 0)",
               inv5.sn, inv5.sn)
        rep = await (await admin.get(f"{b5}/report?period=2025-11")).json()
        check(rep["totals"]["days"] == 1 and abs(rep["totals"]["autarky"] - 0.8) < 1e-9 and rep["previous"]["pv_wh"] == 10000
              and rep["expected_kwh"] == 200 and rep["best_day"]["day"] == "2025-11-05", f"monthly report {rep['totals']}")
        yr = await (await admin.get(f"{b5}/report?period=2025")).json()
        check(yr["expected_kwh"] == 2400 and yr["totals"]["days"] >= 1, "yearly report")
        r = await admin.delete(f"{b5}/plant")
        check(r.status == 200 and (await (await admin.get(f"{b5}/plant")).json())["setup"] is None, "plant setup deleted")
        await admin.post(f"{b5}/plant", json=setup)
        all_on = dict.fromkeys(notify_mod2.SWITCHES, True)
        r = await admin.post("/api/notify", json={"offline_min": 0, "faults": False, "soc_below": 0, **all_on,
                                                  "ntfy_topic": "", "lang": "de"})
        p_all = notify_mod2.prefs(db, 1)
        check(r.status == 200 and all(p_all[k] for k in notify_mod2.SWITCHES), "warning and report switches stored")
        n_res = await (await admin.get("/api/notify")).json()
        check(n_res["switches"] == all_on, f"switches offered {n_res['switches']}")
        r = await admin.post("/api/notify", json={"offline_min": 0, "faults": False, "soc_below": 0, **all_on,
                                                  "warn_iso": "yes", "ntfy_topic": "", "lang": "de"})
        check(r.status == 400, "switch must be a bool")

    # notifications: warnings once per condition, reports once per period
    sent2 = []

    async def fake_send(user_id, title, body, tag):
        sent2.append((title, body, tag))
        return 1

    n2 = notify_mod2.Notifier(db, hub)
    n2.send = fake_send
    p2 = notify_mod2.prefs(db, 1)
    day_after = datetime(2025, 11, 12, 9, tzinfo=config.TZ).timestamp()
    await n2.check_warnings(1, p2, inv5, day_after)
    kinds = sorted(tag.split(":")[1] for _, _, tag in sent2)
    check(kinds == ["iso", "string"] and "600 kΩ" in sent2[0][1] + sent2[1][1], f"warnings sent {sent2}")
    sent2.clear()
    await n2.check_warnings(1, p2, inv5, day_after + 60)
    check(sent2 == [], "warnings sent once")
    db.run("DELETE FROM notify_state WHERE sn = ?", inv5.sn)
    await n2.check_warnings(1, {**p2, "warn_iso": False}, inv5, day_after)
    check([tag for _, _, tag in sent2] == [f"{inv5.sn}:string"], f"insulation warning switched off {sent2}")
    sent2.clear()
    await n2.check_reports(1, {**p2, "report_month": False}, inv5, datetime(2025, 12, 1, 9, tzinfo=config.TZ).timestamp())
    check(sent2 == [], "monthly report switched off")
    first = datetime(2025, 12, 1, 9, tzinfo=config.TZ).timestamp()
    await n2.check_reports(1, p2, inv5, first - 7200)
    check(sent2 == [], "no report before 8:00")
    await n2.check_reports(1, p2, inv5, first)
    check(len(sent2) == 1 and "2025-11" in sent2[0][0] and "Autarkie 80 %" in sent2[0][1] and "+100 %" in sent2[0][1],
          f"monthly report sent {sent2}")
    await n2.check_reports(1, p2, inv5, first + 60)
    check(len(sent2) == 1, "monthly report sent once")
    sent2.clear()
    await n2.check_reports(1, p2, inv5, datetime(2026, 1, 1, 9, tzinfo=config.TZ).timestamp())
    # December has no data: only the yearly report goes out
    check(len(sent2) == 1 and sent2[0][0].endswith(" 2025"), f"yearly report {sent2}")
    check(db.one("SELECT COUNT(*) AS n FROM notify_state WHERE sn = ? AND kind LIKE 'report:%'", inv5.sn)["n"] <= 2,
          "old report markers removed")

    # health check and watchdog
    async with TestClient(TestServer(make_app(db, hub))) as anon:
        hub.last_tick = time.monotonic()
        r = await anon.get("/health")
        check(r.status == 200 and await r.text() == "ok", "health ok without login")
        hub.last_tick = time.monotonic() - 61
        check((await anon.get("/health")).status == 503, "health 503 when the hub stands still")
    exits = []
    hub.last_tick = time.monotonic()
    dog = threading.Thread(target=watchdog, args=(hub, 0.5, 0.05, exits.append), daemon=True)
    dog.start()
    for _ in range(10):
        await asyncio.sleep(0.1)
        hub.last_tick = time.monotonic()
    check(exits == [] and dog.is_alive(), "watchdog leaves a running server alone")
    await asyncio.to_thread(dog.join, 5)
    check(exits == [1], f"watchdog ends a stalled server {exits}")

    # daily backup
    folder = config.DATA_DIR / "backup-test"
    at = datetime(2026, 1, 5, 1, 59, tzinfo=config.TZ)
    check(not backup.due(folder, at) and backup.due(folder, at.replace(hour=2)), "backup due from 2:00")
    folder.mkdir()
    (folder / "rect-2026-01-01.db.tmp").write_bytes(b"aborted")
    (folder / "notes.db").write_bytes(b"not ours")
    for d in range(1, 6):
        done = await asyncio.to_thread(backup.run, db.path, folder, date(2026, 1, d), 3)
    check(sorted(p.name for p in folder.iterdir()) == ["notes.db", "rect-2026-01-03.db", "rect-2026-01-04.db", "rect-2026-01-05.db"],
          "three newest backups kept, leftover removed, other files untouched")
    check(not backup.due(folder, at.replace(hour=23)), "one backup per day")
    copy = Database.reader(done)
    same = all(copy.one(f"SELECT COUNT(*) AS n FROM {tb}")["n"] == db.one(f"SELECT COUNT(*) AS n FROM {tb}")["n"] > 0
               for tb in ("users", "samples", "daily"))
    copy.close()
    check(same, "backup of the open database is complete")
    broken = config.DATA_DIR / "broken.db"
    broken.write_bytes(b"no database" * 1000)
    try:
        backup.run(broken, folder, date(2026, 1, 6), 3)
        failed = False
    except Exception:
        failed = True
    check(failed and len(backup.existing(folder)) == 3 and not list(folder.glob("*.tmp*")), "failed backup leaves nothing and deletes nothing")

    # data of the former Docker volume
    old, new = Path(tempfile.mkdtemp()), Path(tempfile.mkdtemp())
    check(not adopt_old_data(old, new) and not list(new.iterdir()), "empty old volume ignored")
    old_db = Database(old / "rect.db")
    old_db.set_setting("marker", "old")  # still in the -wal file: the connection stays open
    (old / "brand").mkdir()
    (old / "brand" / "logo.png").write_bytes(b"logo")
    check(adopt_old_data(old, new) and (new / "brand" / "logo.png").read_bytes() == b"logo", "old volume copied")
    new_db = Database(new / "rect.db")
    check(new_db.setting("marker") == "old", "copied database complete including its journal")
    new_db.set_setting("marker", "new")
    check(not adopt_old_data(old, new) and new_db.setting("marker") == "new" and old_db.setting("marker") == "old",
          "existing data never overwritten, old volume unchanged")
    new_db.close()
    old_db.close()

    i18n = Path(__file__).resolve().parent.parent / "static" / "assets" / "i18n"

    def keys(node, prefix=""):
        out = set()
        for k, v in node.items():
            out |= keys(v, f"{prefix}{k}.") if isinstance(v, dict) else {prefix + k}
        return out

    en = keys(json.loads((i18n / "en.json").read_text(encoding="utf-8")))
    for code in json.loads((i18n / "index.json").read_text(encoding="utf-8")):
        other = keys(json.loads((i18n / f"{code}.json").read_text(encoding="utf-8")))
        check(other == en, f"language {code}: same keys as en (missing {sorted(en - other)[:5]}, extra {sorted(other - en)[:5]})")
    web_src = (Path(__file__).resolve().parent.parent / "rect" / "web.py").read_text(encoding="utf-8")
    codes = set(re.findall(r'ApiError\(\d+, "([a-z_]+)"\)', web_src))
    eco_src = (Path(__file__).resolve().parent.parent / "rect" / "economics.py").read_text(encoding="utf-8")
    codes |= set(re.findall(r'Invalid\("([a-z_]+)"\)', eco_src))
    plant_src = (Path(__file__).resolve().parent.parent / "rect" / "plant.py").read_text(encoding="utf-8")
    codes |= set(re.findall(r'"(invalid_[a-z_]+)"', plant_src))
    codes |= {f"{f}_disabled" for f in ("forecast", "battery", "monitoring", "reports")}
    missing = sorted(c for c in codes if f"errors.{c}" not in en)
    check(codes and not missing, f"API error codes translated (missing {missing})")

    writer.close()
    server.close()
    print("FAILED" if check.failed else "ALL OK")


asyncio.run(main())
sys.exit(1 if check.failed else 0)
