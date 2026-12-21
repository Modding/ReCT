"""Screenshots for the documentation, from a demo instance with invented data.

Starts ReCT in this process with a temporary database, feeds a fake inverter
(master + slave, battery) over TCP, writes a synthetic month of history, then
drives the web app with Playwright and saves the pictures to docs/images/<lang>/.
Nothing here touches a real inverter, and no real serial numbers or values appear.

    pip install -r server/requirements.txt -r docs/requirements.txt
    python -m playwright install chromium     # or use an installed Chrome: --chrome
    python docs/screenshots.py [--chrome]
"""

import argparse
import asyncio
import math
import os
import random
import sys
import tempfile
import time
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
os.environ.update(
    DATA_DIR=tempfile.mkdtemp(prefix="rect-docs-"),
    ADMIN_USERNAME="admin",
    ADMIN_PASSWORD="demo-admin-1",
    COOKIE_SECURE="false",
    TZ="Europe/Berlin",
)
sys.path.insert(0, str(ROOT / "server"))

from aiohttp import web  # noqa: E402
from playwright.async_api import async_playwright  # noqa: E402
from rctclient.frame import make_frame  # noqa: E402
from rctclient.registry import REGISTRY  # noqa: E402
from rctclient.types import Command  # noqa: E402
from rctclient.utils import encode_value  # noqa: E402

from rect import apikeys, auth, brand, config, economics, plant  # noqa: E402
from rect.__main__ import bootstrap_admin  # noqa: E402
from rect.db import Database  # noqa: E402
from rect.ingest import Connection  # noqa: E402
from rect.live import BUCKET_S, SAMPLE_FIELDS, Hub, day_bounds  # noqa: E402
from rect.web import make_app  # noqa: E402

MASTER_SN = "0000A000000001"
SLAVE_SN = "0000A000000002"
BMS_SN = "0000B000000001"
USER, USER_PASSWORD = "demo", "demo-user-1"
FAMILY = "family"
OUT = ROOT / "docs" / "images"
LANGS = ("en", "de")
MOBILE = {"viewport": {"width": 390, "height": 844}, "device_scale_factor": 2, "is_mobile": True, "has_touch": True}
DESKTOP = {"viewport": {"width": 1200, "height": 900}, "device_scale_factor": 1}

# Live values of the demo plant: sunny afternoon, battery charging, export to the grid.
LIVE = {
    "inverter_sn": MASTER_SN,
    "android_description": "Demo",
    "battery.bms_sn": BMS_SN,
    "battery.soc": 0.66,
    "dc_conv.dc_conv_struct[0].p_dc_lp": 2410.0,
    "dc_conv.dc_conv_struct[1].p_dc_lp": 880.0,
    "g_sync.p_acc_lp": -1150.0,
    "g_sync.p_ac_load_sum_lp": 310.0,
    "io_board.s0_external_power": 1140.0,
    "g_sync.p_ac_grid_sum_lp": -1530.0,
    "energy.e_ext_total": 1000.0,
    "net.n_slaves": 1,
    "net.soc_av": 0.64,
    "fault[0].flt": 0,
    "fault[1].flt": 0,
    "fault[2].flt": 0,
    "fault[3].flt": 0,
    "battery.temperature": 21.4,
    "battery.voltage": 391.2,
    "grid_pll[0].f": 50.01,
    "g_sync.u_l_rms[0]": 231.2,
    "g_sync.u_l_rms[1]": 230.6,
    "g_sync.u_l_rms[2]": 232.0,
    "svnversion": "demo",
}


def slave_record() -> bytes:
    import struct

    rec = bytearray(108)
    struct.pack_into("<I", rec, 0, 0x0000D001)
    rec[4:4 + 10] = b"Demo Slave"
    struct.pack_into("<fff", rec, 28, 1720.0, -560.0, 0.62)
    rec[48:52] = b"demo"
    rec[64:64 + len(SLAVE_SN)] = SLAVE_SN.encode()
    return bytes(rec)


def live_frames() -> bytes:
    out = b""
    for name, value in LIVE.items():
        info = REGISTRY.get_by_name(name)
        out += make_frame(Command.RESPONSE, info.object_id, encode_value(info.response_data_type, value))
    info = REGISTRY.get_by_name("net.slave_data")
    return out + make_frame(Command.RESPONSE, info.object_id, slave_record())


async def fake_inverter(port: int) -> None:
    """Keeps a portal connection open and sends fresh values, like the real master."""
    reader, writer = await asyncio.open_connection("127.0.0.1", port)

    async def drain_requests():  # ReCT asks the master for slave data; ignore it
        while await reader.read(4096):
            pass

    asyncio.create_task(drain_requests())
    while True:
        writer.write(live_frames())
        await writer.drain()
        await asyncio.sleep(15)


def synthetic_day(day: date, sunshine: float, rng: random.Random) -> list[tuple]:
    """5-minute rows of one day: PV bell curve, base load with peaks, battery, grid."""
    start, end = day_bounds(day)
    soc, rows = 35.0, []
    for ts in range(start, end, BUCKET_S):
        hour = (ts - start) / 3600
        sun = max(0.0, math.sin(math.pi * (hour - 8.2) / 8.6)) if 8.2 < hour < 16.8 else 0.0
        clouds = 1 - (1 - sunshine) * rng.random()
        pv1 = 4300 * sun * sunshine * clouds
        pv2 = 1500 * sun * sunshine * clouds
        pv_slave = 3200 * sun * sunshine * clouds
        house = 350 + 120 * rng.random()
        if 6.5 < hour < 8 or 11.5 < hour < 13 or 17.5 < hour < 21.5:
            house += 900 + 900 * rng.random()
        surplus = pv1 + pv2 + pv_slave - house
        battery = 0.0  # + charging into the battery
        if surplus > 0 and soc < 95:
            battery = min(surplus, 3000)
        elif surplus < 0 and soc > 7:
            battery = max(surplus, -3000)
        soc = min(100.0, max(5.0, soc + battery * BUCKET_S / 3600 / 9600 * 100))
        grid = house + battery - (pv1 + pv2 + pv_slave)  # + import
        rows.append(
            (ts, pv1, pv2, pv_slave, None, house, max(grid, 0), max(-grid, 0), max(battery, 0), max(-battery, 0), soc)
        )
    return rows


def fill_history(db: Database, hub: Hub) -> None:
    rng = random.Random(4)
    today = datetime.now(config.TZ).date()
    columns = ", ".join(SAMPLE_FIELDS)
    marks = ", ".join("?" * (len(SAMPLE_FIELDS) + 2))
    first = (today.replace(day=1) - timedelta(days=1)).replace(day=1)  # previous month too, for the report
    day = first
    while day <= today:
        sunshine = 0.95 if day == today else 0.25 + 0.7 * rng.random()
        for row in synthetic_day(day, sunshine, rng):
            db.run(f"INSERT OR REPLACE INTO samples (sn, ts, {columns}) VALUES ({marks})", MASTER_SN, *row)
        hub.update_daily(MASTER_SN, day)
        day += timedelta(days=1)


def fill_insights(db: Database) -> None:
    """Invented location, arrays, forecast, expected yield and daily battery and grid figures."""
    rng = random.Random(7)
    today = datetime.now(config.TZ).date()
    plant.save_setup(db, MASTER_SN, plant.check_setup(
        {"lat": 50.0, "lon": 8.0, "loss": 14, "arrays": [{"kwp": 6.0, "tilt": 35, "azimuth": 180}, {"kwp": 3.5, "tilt": 35, "azimuth": 270}]}))
    for month, kwh in enumerate((220, 340, 620, 860, 1010, 1040, 1060, 930, 700, 470, 260, 190), start=1):
        db.run("INSERT OR REPLACE INTO pvgis (sn, month, kwh) VALUES (?, ?, ?)", MASTER_SN, month, kwh)
    for offset in (0, 1):
        start, _ = day_bounds(today + timedelta(days=offset))
        for h in range(24):
            sun = max(0.0, math.sin(math.pi * (h + 0.5 - 8.2) / 8.6)) if 8.2 < h + 0.5 < 16.8 else 0.0
            db.run("INSERT OR REPLACE INTO forecast (sn, ts, watts) VALUES (?, ?, ?)", MASTER_SN, start + h * 3600,
                   8200 * sun * (0.9 if offset == 0 else 0.6))
    for back in range(90, -1, -1):
        day = today - timedelta(days=back)
        db.run(
            """INSERT OR REPLACE INTO daily_stats (sn, day, soh, cycles, capacity_ah, charged_ah, discharged_ah,
                 bat_temp_min, bat_temp_max, calib_ts, riso_min, r_min, u_max, u_high_s, limit_w, limit_s)
               VALUES (?, ?, ?, ?, 50, ?, ?, ?, ?, ?, ?, 400000, ?, ?, 6000, ?)""",
            MASTER_SN, day.isoformat(), 0.962 - (90 - back) * 0.00004, 410 + (90 - back) * 0.8, 9000 + back, 8800 + back,
            14 + 3 * rng.random(), 22 + 5 * rng.random(), int(time.time()) + 40 * 86400,
            (2.4 + 0.8 * rng.random()) * 1e6, 241 + 9 * rng.random() + (4 if back % 17 == 3 else 0),
            600 if back % 17 == 3 else 0, 1800 if back % 11 == 2 else 0,
        )


DB: Database


async def start_server() -> tuple[str, int]:
    global DB
    db = DB = Database(config.DATA_DIR / "rect.db")
    bootstrap_admin(db)
    hub = Hub(db)
    ingest = await asyncio.start_server(lambda r, w: Connection(hub, r, w).run(), "127.0.0.1", 0)
    ingest_port = ingest.sockets[0].getsockname()[1]
    runner = web.AppRunner(make_app(db, hub), access_log=None)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    web_port = site._server.sockets[0].getsockname()[1]

    asyncio.create_task(fake_inverter(ingest_port))
    for _ in range(50):
        if hub.get(MASTER_SN):
            break
        await asyncio.sleep(0.1)
    hub.register(MASTER_SN)  # as when the admin assigns it
    fill_history(db, hub)
    fill_insights(db)

    now = int(time.time())
    for name, password in ((USER, USER_PASSWORD), (FAMILY, "demo-family-1")):
        db.run(
            "INSERT INTO users (username, password_hash, is_admin, created_at) VALUES (?, ?, 0, ?)",
            name, auth.hash_password(password), now,
        )
    for name in (USER, FAMILY):
        db.run("INSERT INTO user_inverters (user_id, sn) SELECT id, ? FROM users WHERE username = ?", MASTER_SN, name)
    db.run("UPDATE inverters SET name = 'Demo' WHERE sn = ?", MASTER_SN)
    hub.get(MASTER_SN).name = "Demo"
    db.set_setting("api.mode", "all")
    db.set_setting("export.mode", "all")
    db.set_setting("notify.mode", "all")
    db.set_setting("economics.mode", "all")
    for feature in ("forecast", "battery", "monitoring", "reports"):
        db.set_setting(f"{feature}.mode", "all")
    db.set_setting("notify.ntfy_url", "https://ntfy.example.org")
    year_start = date(datetime.now(config.TZ).year, 1, 1)
    economics.save_tariff(db, MASTER_SN, economics.check_tariff(
        {"direction": "import", "valid_from": year_start.isoformat(), "kind": "tou", "price": 34.9,
         "windows": [{"from": "22:00", "to": "06:00", "price": 27.5}]}))
    economics.save_tariff(db, MASTER_SN, economics.check_tariff(
        {"direction": "export", "valid_from": year_start.isoformat(), "kind": "fixed", "price": 8.1}))
    user_id = db.one("SELECT id FROM users WHERE username = ?", USER)["id"]
    apikeys.create(db, user_id, "Home Assistant", None, True, False)
    return f"http://127.0.0.1:{web_port}", ingest_port


async def shoot(page, path: Path, full_page: bool = True) -> None:
    await page.wait_for_timeout(600)
    path.parent.mkdir(parents=True, exist_ok=True)
    await page.screenshot(path=str(path), full_page=full_page)
    print("saved", path.relative_to(ROOT))


async def new_page(browser, base: str, lang: str, device: dict):
    context = await browser.new_context(**device, service_workers="block", locale=lang)
    await context.add_init_script(f"localStorage.setItem('rect.lang', '{lang}')")
    page = await context.new_page()
    await page.goto(base + "/")
    return context, page


async def login(page, username: str, password: str) -> None:
    await page.fill('form[data-form="login"] input[name="username"]', username)
    await page.fill('form[data-form="login"] input[name="password"]', password)
    await page.click('form[data-form="login"] button[type="submit"]')
    await page.wait_for_selector("header.bar")


async def view(page, name: str, ready: str) -> None:
    await page.click('button[data-action="menu"]')
    await page.click(f'.menu button[data-view="{name}"]')
    await page.wait_for_selector(ready)


async def tab(page, name: str, ready: str) -> None:
    await page.click(f'.tabs button[data-view="{name}"]')
    await page.wait_for_selector(ready)


async def capture(browser, base: str, lang: str) -> None:
    out = OUT / lang

    # login page
    context, page = await new_page(browser, base, lang, MOBILE)
    await page.wait_for_selector('form[data-form="login"]')
    await shoot(page, out / "login.png", full_page=False)

    # user: live, history, details, menu
    await login(page, USER, USER_PASSWORD)
    await page.wait_for_selector("svg.flow")
    await shoot(page, out / "live.png")
    await tab(page, "history", "svg.chart")
    await shoot(page, out / "history.png")
    await tab(page, "details", "input.filter")
    await page.fill("input.filter", "battery")
    await shoot(page, out / "details.png", full_page=False)
    await tab(page, "live", "svg.flow")
    await page.click('button[data-action="menu"]')
    await page.wait_for_selector("nav.menu")
    await shoot(page, out / "menu.png", full_page=False)
    await page.click('button[data-action="menu"]')

    # pair, share, password, API keys
    await view(page, "pair", 'form[data-form="pair"]')
    await shoot(page, out / "pair.png", full_page=False)
    await view(page, "share", 'form[data-form="share"]')
    await shoot(page, out / "share.png", full_page=False)
    DB.run("DELETE FROM api_keys WHERE name = 'Grafana'")  # created by the previous language run
    await view(page, "keys", 'form[data-form="api-key"]')
    await shoot(page, out / "keys.png")
    await page.fill('form[data-form="api-key"] input[name="name"]', "Grafana")
    await page.check('form[data-form="api-key"] input[name="metrics"]')
    await page.click('form[data-form="api-key"] button[type="submit"]')
    await page.wait_for_selector("input.token")
    await shoot(page, out / "keys-created.png", full_page=False)
    await view(page, "export", 'form[data-form="export"]')
    await shoot(page, out / "export.png")
    await view(page, "notify", 'form[data-form="notify"]')
    await shoot(page, out / "notify.png")
    await view(page, "economics", 'form[data-form="tariff"]')
    await shoot(page, out / "economics.png")
    await view(page, "forecast", 'form[data-form="plant"]')
    await shoot(page, out / "forecast.png")
    await view(page, "battery", "svg.chart")
    await shoot(page, out / "battery.png")
    await view(page, "monitoring", "svg.chart")
    await shoot(page, out / "monitoring.png")
    await view(page, "report", ".report")
    await shoot(page, out / "report.png")
    await context.close()

    # desktop live view
    context, page = await new_page(browser, base, lang, DESKTOP)
    await login(page, USER, USER_PASSWORD)
    await page.wait_for_selector("svg.flow")
    await shoot(page, out / "live-desktop.png", full_page=False)
    await context.close()

    # admin
    context, page = await new_page(browser, base, lang, DESKTOP)
    await login(page, "admin", "demo-admin-1")
    await view(page, "admin", 'form[data-form="admin-access"]')
    await shoot(page, out / "admin.png")
    card = page.locator('section:has(form[data-form="admin-brand"])')
    await card.screenshot(path=str(out / "admin-brand.png"))
    print("saved", (out / "admin-brand.png").relative_to(ROOT))
    await context.close()

    # what a branded instance looks like (example name and colour, reset afterwards)
    brand.save(DB, "Sonnenhof Energie", "Support: 0800 000000", {"accent": "#b45309"})
    context, page = await new_page(browser, base, lang, MOBILE)
    await login(page, USER, USER_PASSWORD)
    await page.wait_for_selector("svg.flow")
    await shoot(page, out / "branded.png", full_page=False)
    await context.close()
    brand.save(DB, brand.DEFAULT_NAME, "", {})


async def main(chrome: bool) -> None:
    base, _ = await start_server()
    async with async_playwright() as p:
        browser = await p.chromium.launch(channel="chrome" if chrome else None)
        for lang in LANGS:
            await capture(browser, base, lang)
        await browser.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--chrome", action="store_true", help="use the installed Google Chrome instead of Playwright's Chromium")
    asyncio.run(main(parser.parse_args().chrome))
