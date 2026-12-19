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

from rect import apikeys, config, live  # noqa: E402
from rect.__main__ import bootstrap_admin  # noqa: E402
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

    # history: two ticks in one bucket, then flush
    now = 1_765_900_000.0
    inv.last_seen = now
    inv.accumulate(now)
    inv.accumulate(now + 10)
    hub.flush(inv)
    row = db.one("SELECT * FROM samples WHERE sn = ?", inv.sn)
    check(row is not None and abs(row["bat_in"] - (840 - 60.5)) < 1e-3 and abs(row["pv_slave"] - SLAVE_PV) < 0.01 and abs(row["grid_out"] - 68) < 1e-6, "sample row written")
    daily = db.one("SELECT * FROM daily WHERE sn = ?", inv.sn)
    check(daily is not None and abs(daily["pv_wh"] - (710 + SLAVE_PV) / 12) < 0.01, f"daily pv_wh {daily['pv_wh'] if daily else None}")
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

    # API keys: admin mode, per-user access, scope, formats, lock and delete
    async with TestClient(TestServer(make_app(db, hub))) as admin, TestClient(TestServer(make_app(db, hub))) as papa:
        await admin.post("/api/login", json={"username": "admin", "password": "adminpass1"})
        login_limiter.reset("papa")  # blocked by the limiter test above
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
