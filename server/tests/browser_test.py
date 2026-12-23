"""Opens the web app in a real browser with made-up data: sign in, history from years to days.

    pip install -r server/tests/requirements.txt && playwright install chromium
    python server/tests/browser_test.py

BROWSER_CHANNEL=chrome uses an installed Chrome instead; SCREENSHOTS=<folder> keeps pictures.
"""

import asyncio
import os
import sys
import tempfile
from datetime import date, datetime, timedelta
from pathlib import Path

os.environ.update(DATA_DIR=tempfile.mkdtemp(), ADMIN_PASSWORD="adminpass1", COOKIE_SECURE="false", TZ="Europe/Berlin")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from aiohttp.test_utils import TestServer  # noqa: E402
from playwright.async_api import async_playwright, expect  # noqa: E402

from rect import config, live  # noqa: E402
from rect.__main__ import bootstrap_admin  # noqa: E402
from rect.db import Database  # noqa: E402
from rect.web import make_app  # noqa: E402

SN = "0000A000000001"
TODAY = datetime.now(config.TZ).date()
YEAR = TODAY.year - 1  # a complete year
failed = False


def check(cond, msg):
    global failed
    print(("OK   " if cond else "FAIL ") + msg)
    failed |= not cond


def fill(db: Database) -> None:
    db.run("INSERT INTO inverters (sn, name, first_seen, last_seen) VALUES (?, 'TEST', 1700000000, 1700000000)", SN)
    db.run("INSERT INTO user_inverters (user_id, sn) SELECT id, ? FROM users", SN)
    db.run("BEGIN")
    day = date(YEAR - 1, 1, 1)
    while day <= TODAY:
        pv = 1000 * (32 - 4.5 * abs(day.month - 6.5)) * (0.8 if day.year < YEAR else 1)
        db.run("INSERT INTO daily (sn, day, pv_wh, ext_wh, house_wh, import_wh, export_wh) VALUES (?, ?, ?, 0, 15000, 3000, 5000)",
               SN, day.isoformat(), pv)
        day += timedelta(days=1)
    for day in (clock_change(YEAR), date(YEAR, 6, 15)):
        start, end = live.day_bounds(day)
        for ts in range(start, end, 300):
            hour = datetime.fromtimestamp(ts, config.TZ).hour
            db.run("INSERT INTO samples (sn, ts, pv1, house, grid_in, grid_out) VALUES (?, ?, ?, 400, 100, 0)",
                   SN, ts, 4000 if 12 <= hour < 18 else 0)
    db.run("COMMIT")


def clock_change(year: int) -> date:
    """Last Sunday of October: a day with 25 hours."""
    day = date(year, 10, 31)
    return day - timedelta(days=(day.weekday() + 1) % 7)


async def scenario(page, base: str, shots: str) -> None:
    async def shot(name: str) -> None:
        if shots:
            await page.screenshot(path=str(Path(shots) / f"{name}.png"), full_page=True)

    async def loaded() -> None:
        await expect(page.locator(".stale")).to_have_count(0)

    async def bar(chart: str, value: str) -> None:
        await page.locator(f'#{chart} g[data-value="{value}"]').click()
        await loaded()

    await page.goto(base)
    await page.fill("input[name=username]", "admin")
    await page.fill("input[name=password]", "adminpass1")
    await page.click("button[type=submit]")
    await page.get_by_role("button", name="History", exact=True).click()

    years = page.locator("#years-chart g[data-action=open-year]")
    await expect(years).to_have_count(3)
    check(True, "one bar per year")
    await bar("years-chart", str(YEAR))
    months = page.locator("#year-chart g[data-action=open-month]")
    await expect(months).to_have_count(12)
    check(await page.locator("#year-chart .prev-line").count() == 12, "year with the year before")
    tile = await page.locator("#year-chart .tile-value").nth(1).inner_text()
    check(tile.startswith(f"{15 * (366 if YEAR % 4 == 0 else 365):,}"), f"total of the year ({tile})")
    await shot("year")

    await bar("year-chart", f"{YEAR}-06")
    days = page.locator("#month-chart g[data-action=open-day]")
    await expect(days).to_have_count(30)
    check(await page.locator(f"text=June {YEAR}").count() >= 1, "month opened from the year")
    await page.locator(f'#month-chart g[data-value="{YEAR}-06-15"]').focus()
    await page.keyboard.press("Enter")
    await expect(page.locator("input[type=date]")).to_have_value(f"{YEAR}-06-15")
    await loaded()
    await expect(page.locator("#day-chart path.s-pv")).to_have_count(1)
    check(True, "day opened from the month with the keyboard")

    change = clock_change(YEAR).isoformat()
    async with page.expect_response(lambda r: f"date={change}" in r.url):
        await page.fill("input[type=date]", change)
    await loaded()
    await expect(page.locator("#day-chart path.s-pv")).to_have_count(1)
    # generation starts at 12:00 local time: the curve must rise at the label 12:00, also on a day of 25 hours
    label, rise = await page.evaluate("""() => {
      const text = [...document.querySelectorAll("#day-chart text")].find((e) => e.textContent === "12:00");
      const points = document.querySelector("#day-chart path.s-pv").getAttribute("d").trim().split(/(?=[ML])/)
        .map((p) => p.slice(1).trim().split(" ").map(Number));
      const top = Math.min(...points.map((p) => p[1]));
      return [Number(text.getAttribute("x")), points.find((p) => p[1] === top)[0]];
    }""")
    check(abs(label - rise) < 1, f"hour labels fit on the day of the clock change ({label:.1f}, {rise:.1f})")
    await shot("day")

    await page.locator("[data-action=year-step][data-step='1']").click()
    await page.locator("[data-action=year-step][data-step='1']").click()
    await expect(page.locator("#year-chart")).to_contain_text("No data for this year.")
    check(True, "year without data")


async def main() -> int:
    db = Database(config.DATA_DIR / "rect.db")
    bootstrap_admin(db)
    fill(db)
    server = TestServer(make_app(db, live.Hub(db)))
    await server.start_server()
    errors = []
    async with async_playwright() as p:
        browser = await p.chromium.launch(channel=os.environ.get("BROWSER_CHANNEL") or None)
        context = await browser.new_context(locale="en-GB", timezone_id="Europe/Berlin", viewport={"width": 420, "height": 900})
        page = await context.new_page()
        page.set_default_timeout(15000)
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
        await scenario(page, str(server.make_url("/")), os.environ.get("SCREENSHOTS", ""))
        await browser.close()
    await server.close()
    db.close()
    # before the sign-in the app asks who is signed in and gets a 401, which the browser logs
    errors = [e for e in errors if "401" not in e]
    check(not errors, f"no errors in the browser {errors}")
    print("FAILED" if failed else "ALL OK")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
