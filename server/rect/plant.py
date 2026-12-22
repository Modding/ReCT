"""Location and PV arrays of a system, and the weather data computed from them:
the PV forecast per hour (Open-Meteo) and the long-term expected yield per month (PVGIS).

Only the rounded coordinates (about 1 km) and the geometry of the arrays leave the
server, and only while the admin has the forecast feature switched on. No data of
the system itself is sent.

Expected power of an array: irradiance on its plane (W/m²) / 1000 × kWp × (1 - losses).
"""

import asyncio
import json
import logging
import time

import aiohttp

from . import access, config
from .db import Database

log = logging.getLogger("rect.plant")

MAX_ARRAYS = 6
MIN_GAP_S = 300  # between two updates, however often settings are saved
REFRESH_S = 3600
PAST_DAYS = 2  # recent hours are overwritten with the later, better runs
FORECAST_DAYS = 3
COORD_DIGITS = 2  # about 1 km
DEFAULT_LOSS = 14.0  # percent, the PVGIS default
FREE_URL = "https://api.open-meteo.com/v1/forecast"
CUSTOMER_URL = "https://customer-api.open-meteo.com/v1/forecast"  # the paid plans, with an API key
KEY_SETTING = "forecast.open_meteo_key"


def open_meteo(db: Database) -> tuple[str, str]:
    """URL and API key for Open-Meteo. A key in .env wins over one set in the administration;
    with a key the paid endpoint is used unless .env names another URL."""
    key = config.OPEN_METEO_KEY or db.setting(KEY_SETTING)
    url = config.OPEN_METEO_URL or FREE_URL
    if key and url == FREE_URL:
        url = CUSTOMER_URL
    return url, key


class InvalidSetup(ValueError):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def _num(value, low: float, high: float, code: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not low <= value <= high:
        raise InvalidSetup(code)
    return float(value)


def check_setup(data: dict) -> dict:
    """A setup from the web form: location, arrays (kWp, tilt, azimuth with 180 = south), losses."""
    lat = _num(data.get("lat"), -90, 90, "invalid_location")
    lon = _num(data.get("lon"), -180, 180, "invalid_location")
    arrays = data.get("arrays")
    if not isinstance(arrays, list) or not 1 <= len(arrays) <= MAX_ARRAYS:
        raise InvalidSetup("invalid_arrays")
    checked = []
    for item in arrays:
        if not isinstance(item, dict):
            raise InvalidSetup("invalid_arrays")
        checked.append({
            "kwp": _num(item.get("kwp"), 0.1, 1000, "invalid_arrays"),
            "tilt": _num(item.get("tilt"), 0, 90, "invalid_arrays"),
            "azimuth": _num(item.get("azimuth"), 0, 360, "invalid_arrays"),
        })
    loss = _num(data.get("loss", DEFAULT_LOSS), 0, 50, "invalid_arrays")
    return {"lat": lat, "lon": lon, "arrays": checked, "loss": loss}


def get_setup(db: Database, sn: str) -> dict | None:
    row = db.one("SELECT lat, lon, arrays, loss FROM plant_setup WHERE sn = ?", sn)
    if row is None:
        return None
    return {"lat": row["lat"], "lon": row["lon"], "arrays": json.loads(row["arrays"]), "loss": row["loss"]}


def save_setup(db: Database, sn: str, setup: dict) -> None:
    """Stores a setup; forecast and expected yield are computed anew."""
    db.run("BEGIN")
    try:
        db.run(
            """INSERT INTO plant_setup (sn, lat, lon, arrays, loss, updated_at) VALUES (?, ?, ?, ?, ?, ?)
               ON CONFLICT(sn) DO UPDATE SET lat = excluded.lat, lon = excluded.lon, arrays = excluded.arrays,
                 loss = excluded.loss, updated_at = excluded.updated_at""",
            sn, setup["lat"], setup["lon"], json.dumps(setup["arrays"]), setup["loss"], int(time.time()),
        )
        db.run("DELETE FROM pvgis WHERE sn = ?", sn)
        db.run("DELETE FROM forecast WHERE sn = ? AND ts > ?", sn, int(time.time()) - PAST_DAYS * 86400)
        db.run("COMMIT")
    except BaseException:
        db.run("ROLLBACK")
        raise


def delete_setup(db: Database, sn: str) -> None:
    db.run("DELETE FROM plant_setup WHERE sn = ?", sn)
    db.run("DELETE FROM pvgis WHERE sn = ?", sn)


def describe(exc: Exception) -> str:
    """For the log: an HTTP error carries the URL, and with it the Open-Meteo key."""
    if isinstance(exc, aiohttp.ClientResponseError):
        return f"HTTP {exc.status}"
    return type(exc).__name__ if isinstance(exc, aiohttp.ClientError) else str(exc)


class Weather:
    """Fetches the forecast every hour and the expected yield once per setup."""

    def __init__(self, db: Database):
        self.db = db
        self.session: aiohttp.ClientSession | None = None
        self.wakeup = asyncio.Event()

    def poke(self) -> None:
        self.wakeup.set()

    async def _get(self, url: str, params: dict) -> dict:
        if self.session is None:
            self.session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30))
        async with self.session.get(url, params=params, allow_redirects=False) as response:
            response.raise_for_status()
            data = await response.json(content_type=None)
        if not isinstance(data, dict):
            raise ValueError("unexpected answer")
        return data

    async def fetch_forecast(self, setup: dict) -> dict[int, float]:
        """Expected W per hour, keyed by the start of the hour (UTC)."""
        watts: dict[int, float] = {}
        for array in setup["arrays"]:
            params = {
                "latitude": round(setup["lat"], COORD_DIGITS),
                "longitude": round(setup["lon"], COORD_DIGITS),
                "hourly": "global_tilted_irradiance",
                "tilt": round(array["tilt"]),
                "azimuth": round(array["azimuth"] - 180),  # Open-Meteo: 0 = south, -90 = east
                "past_days": PAST_DAYS,
                "forecast_days": FORECAST_DAYS,
                "timezone": "GMT",
                "timeformat": "unixtime",
            }
            url, key = open_meteo(self.db)
            if key:
                params["apikey"] = key
            hourly = (await self._get(url, params)).get("hourly") or {}
            # Radiation is the mean of the hour before the time stamp.
            for ts, gti in zip(hourly.get("time") or [], hourly.get("global_tilted_irradiance") or []):
                if isinstance(ts, int) and isinstance(gti, (int, float)) and 0 <= gti < 2000:
                    start = ts - 3600
                    watts[start] = watts.get(start, 0.0) + gti * array["kwp"] * (1 - setup["loss"] / 100)
        return watts

    async def fetch_pvgis(self, setup: dict) -> dict[int, float]:
        """Expected kWh per month of a typical year."""
        months: dict[int, float] = {}
        for array in setup["arrays"]:
            params = {
                "lat": round(setup["lat"], COORD_DIGITS),
                "lon": round(setup["lon"], COORD_DIGITS),
                "peakpower": array["kwp"],
                "loss": setup["loss"],
                "angle": round(array["tilt"]),
                "aspect": round(array["azimuth"] - 180),  # PVGIS: 0 = south, 90 = west
                "outputformat": "json",
            }
            data = await self._get(config.PVGIS_URL, params)
            for item in ((data.get("outputs") or {}).get("monthly") or {}).get("fixed") or []:
                month, kwh = item.get("month"), item.get("E_m")
                if isinstance(month, int) and 1 <= month <= 12 and isinstance(kwh, (int, float)) and kwh >= 0:
                    months[month] = months.get(month, 0.0) + kwh
        return months

    async def update(self) -> None:
        if access.mode(self.db, "forecast") == "off":
            return  # nothing leaves the server while the feature is off
        for row in self.db.q("SELECT sn FROM plant_setup"):
            sn, setup = row["sn"], get_setup(self.db, row["sn"])
            try:
                watts = await self.fetch_forecast(setup)
                for ts, value in watts.items():
                    self.db.run("INSERT OR REPLACE INTO forecast (sn, ts, watts) VALUES (?, ?, ?)", sn, ts, value)
            except Exception as exc:
                log.warning("forecast for %s: %s", sn, describe(exc))
            if self.db.one("SELECT 1 FROM pvgis WHERE sn = ?", sn) is None:
                try:
                    months = await self.fetch_pvgis(setup)
                    if len(months) == 12:
                        for month, kwh in months.items():
                            self.db.run("INSERT OR REPLACE INTO pvgis (sn, month, kwh) VALUES (?, ?, ?)", sn, month, kwh)
                except Exception as exc:
                    log.warning("expected yield for %s: %s", sn, describe(exc))

    async def run(self) -> None:
        while True:
            started = time.monotonic()
            try:
                await self.update()
            except Exception:
                log.exception("weather update failed")
            self.wakeup.clear()
            try:
                await asyncio.wait_for(self.wakeup.wait(), REFRESH_S)
            except asyncio.TimeoutError:
                pass
            # Saving settings wakes this up; repeated saves must not flood the external service.
            await asyncio.sleep(max(0.0, started + MIN_GAP_S - time.monotonic()))

    async def close(self) -> None:
        if self.session is not None:
            await self.session.close()
