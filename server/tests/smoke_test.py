"""Smoke test for the ReCT server: feed synthetic frames, then exercise the API."""

import asyncio
import json
import os
import sys
import struct
import tempfile
from pathlib import Path

tmp = tempfile.mkdtemp()
os.environ.update(DATA_DIR=tmp, ADMIN_PASSWORD="adminpass1", COOKIE_SECURE="false", ALLOW_REGISTRATION="true")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from aiohttp.test_utils import TestClient, TestServer  # noqa: E402
from rctclient.frame import make_frame  # noqa: E402
from rctclient.registry import REGISTRY  # noqa: E402
from rctclient.types import Command  # noqa: E402
from rctclient.utils import encode_value  # noqa: E402

from rect import config, live  # noqa: E402
from rect.__main__ import bootstrap_admin  # noqa: E402
from rect.db import Database  # noqa: E402
from rect.ingest import Connection  # noqa: E402
from rect.web import make_app  # noqa: E402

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


def slave_record(net_id: int, name: str, pv: float, battery: float, soc: float, firmware: str, serial: str) -> bytes:
    """One 108-byte entry of net.slave_data (little-endian), as the master reports it."""
    rec = bytearray(108)
    struct.pack_into("<I", rec, 0, net_id)
    rec[4:4 + len(name)] = name.encode()
    struct.pack_into("<fff", rec, 28, pv, battery, soc)
    rec[48:48 + len(firmware)] = firmware.encode()
    rec[64:64 + len(serial)] = serial.encode()
    return bytes(rec)


SLAVE_RAW = slave_record(0x12345678, "TEST SLAVE", 924.25, 60.5, 0.1875, "2.3.5689", "0000A000000002")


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
    check(abs(m["pv_slave"] - 924.25) < 0.01 and abs(m["pv"] - (710 + 924.25)) < 0.01, f"pv incl. slave {m['pv']}")
    check(abs(m["battery"] - (-840 + 60.54)) < 0.1, f"battery incl. slave {m['battery']}")
    check(abs(m["soc"] - 19) < 1e-6, f"soc from net.soc_av {m['soc']}")
    d = inv.devices()
    check([x["sn"] for x in d] == ["0000A000000001", "0000A000000002"] and d[1]["name"] == "TEST SLAVE", f"devices {d}")
    check(inv.faults() == [{"field": 2, "bit": 0, "code": 64}, {"field": 2, "bit": 3, "code": 67}], f"faults {inv.faults()}")

    # history: two ticks in one bucket, then flush
    now = 1_765_900_000.0
    inv.last_seen = now
    inv.accumulate(now)
    inv.accumulate(now + 10)
    hub.flush(inv)
    row = db.one("SELECT * FROM samples WHERE sn = ?", inv.sn)
    check(row is not None and abs(row["bat_in"] - (840 - 60.5)) < 1e-3 and abs(row["pv_slave"] - 924.25) < 0.01 and abs(row["grid_out"] - 68) < 1e-6, "sample row written")
    daily = db.one("SELECT * FROM daily WHERE sn = ?", inv.sn)
    check(daily is not None and abs(daily["pv_wh"] - (710 + 924.25) / 12) < 0.01, f"daily pv_wh {daily['pv_wh'] if daily else None}")
    check(daily is not None and abs(daily["house_wh"] - 700 / 12) < 1e-6, f"daily house_wh {daily['house_wh'] if daily else None}")
    inv.touch()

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
        check(invs[0]["users"] == ["admin", "papa"], f"inverter users {invs[0]['users']}")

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

    # language files: same keys everywhere, every API error code translated
    import re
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
    missing = sorted(c for c in codes if f"errors.{c}" not in en)
    check(codes and not missing, f"API error codes translated (missing {missing})")

    writer.close()
    server.close()
    print("FAILED" if check.failed else "ALL OK")


asyncio.run(main())
sys.exit(1 if check.failed else 0)
