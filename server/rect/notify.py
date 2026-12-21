"""Notifications per user: Web Push to the installed app and, optionally, ntfy.

Each user picks the rules (table notify_prefs): system offline for N minutes, new
faults, battery below N %, warnings of the monitoring (insulation, strings) and the
monthly and yearly report. Once a minute the notifier checks the systems of every
user with notifications enabled and sends a message when a condition starts and
when it ends. Monitoring warnings and reports look at finished days, so they are
worked out once a day. Active conditions are kept in notify_state, so a restart does not
repeat them. Texts come from the language files of the web app (notify.*).

No e-mail. Web Push needs a VAPID key pair; it is created on the first start and
kept in the settings table. Push endpoints and the ntfy server are checked before
any request leaves the server (see PUSH_HOSTS and ntfy_server()).
"""

import asyncio
import json
import logging
import re
import time
from pathlib import Path
from urllib.parse import urlparse

import aiohttp
import requests
from cryptography.hazmat.primitives import serialization
from py_vapid import Vapid, _check_sub, b64urlencode
from pywebpush import WebPushException, webpush

from datetime import date, datetime, timedelta

from . import access, config, insights
from .db import Database
from .live import Hub

log = logging.getLogger("rect.notify")

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"
CHECK_S = 60
SEND_TIMEOUT_S = 10
MAX_SUBSCRIPTIONS = 10  # per user
OFFLINE_CHOICES = (0, 15, 30, 60, 120, 360)  # minutes, 0 = off
SOC_CHOICES = (0, 5, 10, 15, 20, 30)  # percent, 0 = off
SOC_HYSTERESIS = 5  # the battery warning ends at threshold + 5 %
REPORT_HOUR = 8  # reports go out on the first day of a month from 8:00 local time
# Switches beyond the three basic rules, each with the feature it needs.
SWITCHES = {"warn_iso": "monitoring", "warn_string": "monitoring", "report_month": "reports", "report_year": "reports"}
# Topics on a public ntfy server can be read by anyone who guesses them: at least 16 characters.
TOPIC_RE = re.compile(r"^[A-Za-z0-9_-]{16,64}$")
# Push services of the browsers. Subscriptions pointing anywhere else are refused,
# so nobody can make the server send requests into other networks.
PUSH_HOSTS = (
    "fcm.googleapis.com",
    "push.services.mozilla.com",
    "push.apple.com",
    "notify.windows.com",
)


# Checked on the raw text: URL parsers differ on "\\", "@" and ports, and the one that
# sends (urllib3) must not reach another host than the one checked here.
PUSH_ENDPOINT_RE = re.compile(
    r"^https://(?:[a-z0-9-]+\.)*(?:" + "|".join(re.escape(h) for h in PUSH_HOSTS) + r")/[A-Za-z0-9._~%:/+=?&-]*$"
)


def push_endpoint_ok(endpoint: str) -> bool:
    if not isinstance(endpoint, str) or len(endpoint) > 1000 or not PUSH_ENDPOINT_RE.match(endpoint):
        return False
    host = (urlparse(endpoint).hostname or "").lower()
    return any(host == h or host.endswith("." + h) for h in PUSH_HOSTS)


def _post_push(info: dict, payload: str, key: str, claims: dict) -> None:
    """Sends one push; redirects are never followed, they could lead into other networks."""
    with requests.Session() as session:
        session.max_redirects = 0
        webpush(
            info, payload, vapid_private_key=key, vapid_claims=claims, ttl=86400,
            timeout=SEND_TIMEOUT_S, requests_session=session,
        )


def push_contact() -> str:
    """VAPID "sub": PUSH_CONTACT when the push services accept it, else a neutral https address."""
    if config.PUSH_CONTACT and _check_sub(config.PUSH_CONTACT):
        return config.PUSH_CONTACT
    if config.PUSH_CONTACT:
        log.warning("PUSH_CONTACT must be mailto:address or https://host without a path; ignored")
    return "https://github.com"


def ntfy_server(db: Database) -> str:
    """The ntfy server the admin allows (https only), or "" when ntfy is off."""
    url = db.setting("notify.ntfy_url").rstrip("/")
    return url if url.startswith("https://") else ""


# -- texts ----------------------------------------------------------------------


class Texts:
    """notify.* and faults.* from /static/assets/i18n, English as fallback."""

    def __init__(self):
        self._cache: dict[str, dict] = {}

    def _table(self, lang: str) -> dict:
        if lang not in self._cache:
            path = STATIC_DIR / "assets" / "i18n" / f"{lang}.json"
            try:
                self._cache[lang] = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                self._cache[lang] = {}
        return self._cache[lang]

    def get(self, lang: str, key: str, **values) -> str:
        for table in (self._table(lang), self._table("en")):
            node = table
            for part in key.split("."):
                node = node.get(part) if isinstance(node, dict) else None
            if isinstance(node, str):
                return re.sub(r"\{(\w+)\}", lambda m: str(values.get(m.group(1), m.group(0))), node)
        return key

    def fault(self, lang: str, code: int) -> str:
        text = self.get(lang, f"faults.{code}")
        if text == f"faults.{code}":
            text = self.get(lang, "faults.unknown")
        return self.get(lang, "faults.label", code=code, text=text)


TEXTS = Texts()


# -- keys -----------------------------------------------------------------------


def vapid(db: Database) -> Vapid:
    """The VAPID key of this instance; created once and stored in the settings."""
    pem = db.setting("notify.vapid_pem")
    if not pem:
        key = Vapid()
        key.generate_keys()
        pem = key.private_pem().decode()
        db.set_setting("notify.vapid_pem", pem)
    return Vapid.from_pem(pem.encode())


def vapid_public(db: Database) -> str:
    """The public key in the form the browser expects (applicationServerKey)."""
    raw = vapid(db).public_key.public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    return b64urlencode(raw)


# -- settings of a user ---------------------------------------------------------


def prefs(db: Database, user_id: int) -> dict:
    row = db.one(
        f"SELECT offline_min, faults, soc_below, {', '.join(SWITCHES)}, ntfy_topic, lang FROM notify_prefs WHERE user_id = ?",
        user_id,
    )
    if row is None:
        return {"offline_min": 0, "faults": False, "soc_below": 0, **dict.fromkeys(SWITCHES, False), "ntfy_topic": "", "lang": "en"}
    return {**dict(row), "faults": bool(row["faults"]), **{k: bool(row[k]) for k in SWITCHES}}


def save_prefs(db: Database, user_id: int, values: dict) -> None:
    db.run(
        f"""INSERT INTO notify_prefs (user_id, offline_min, faults, soc_below, {', '.join(SWITCHES)}, ntfy_topic, lang)
           VALUES (?, ?, ?, ?, {', '.join('?' * len(SWITCHES))}, ?, ?)
           ON CONFLICT(user_id) DO UPDATE SET offline_min = excluded.offline_min, faults = excluded.faults,
             soc_below = excluded.soc_below, {', '.join(f'{k} = excluded.{k}' for k in SWITCHES)},
             ntfy_topic = excluded.ntfy_topic, lang = excluded.lang""",
        user_id, values["offline_min"], int(values["faults"]), values["soc_below"],
        *(int(values.get(k, False)) for k in SWITCHES), values["ntfy_topic"], values["lang"],
    )


def subscribe(db: Database, user_id: int, endpoint: str, p256dh: str, auth: str) -> None:
    # An endpoint belongs to one browser; whoever registers it last receives its messages.
    db.run(
        """INSERT INTO push_subscriptions (user_id, endpoint, p256dh, auth, created_at) VALUES (?, ?, ?, ?, ?)
           ON CONFLICT(endpoint) DO UPDATE SET user_id = excluded.user_id, p256dh = excluded.p256dh, auth = excluded.auth""",
        user_id, endpoint, p256dh, auth, int(time.time()),
    )


def unsubscribe(db: Database, user_id: int, endpoint: str) -> None:
    db.run("DELETE FROM push_subscriptions WHERE user_id = ? AND endpoint = ?", user_id, endpoint)


def device_count(db: Database, user_id: int) -> int:
    return db.one("SELECT COUNT(*) AS n FROM push_subscriptions WHERE user_id = ?", user_id)["n"]


# -- sending --------------------------------------------------------------------


class Notifier:
    def __init__(self, db: Database, hub: Hub):
        self.db = db
        self.hub = hub
        self.session: aiohttp.ClientSession | None = None
        self._daily: dict[str, tuple[date, dict]] = {}  # sn -> day, monitoring warnings of that day

    async def send(self, user_id: int, title: str, body: str, tag: str) -> int:
        """Sends one message to all devices and the ntfy topic of a user; returns the number delivered."""
        delivered = 0
        payload = json.dumps({"title": title, "body": body, "tag": tag, "url": "/"})
        rows = self.db.q("SELECT id, endpoint, p256dh, auth FROM push_subscriptions WHERE user_id = ?", user_id)
        for row in rows:
            if await self.send_push(dict(row), payload):
                delivered += 1
        topic, server = prefs(self.db, user_id)["ntfy_topic"], ntfy_server(self.db)
        if topic and server and await self.send_ntfy(server, topic, title, body):
            delivered += 1
        return delivered

    async def send_push(self, sub: dict, payload: str) -> bool:
        if not push_endpoint_ok(sub["endpoint"]):
            return False
        info = {"endpoint": sub["endpoint"], "keys": {"p256dh": sub["p256dh"], "auth": sub["auth"]}}
        claims = {"sub": push_contact()}
        key = vapid(self.db)  # read here: the database connection belongs to this thread
        loop = asyncio.get_running_loop()
        try:
            await loop.run_in_executor(
                None,
                lambda: _post_push(info, payload, key, claims),
            )
            return True
        except WebPushException as exc:
            status = exc.response.status_code if exc.response is not None else None
            if status in (404, 410):  # the browser dropped the subscription
                self.db.run("DELETE FROM push_subscriptions WHERE id = ?", sub["id"])
            else:
                log.warning("push failed: %s", status or exc)
        except Exception as exc:  # network errors must not stop the notifier
            log.warning("push failed: %s", exc)
        return False

    async def send_ntfy(self, server: str, topic: str, title: str, body: str) -> bool:
        if self.session is None:
            self.session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=SEND_TIMEOUT_S))
        try:
            # JSON publishing keeps umlauts intact; HTTP headers would not.
            async with self.session.post(
                server, json={"topic": topic, "title": title, "message": body}, allow_redirects=False
            ) as response:
                if response.status < 300:
                    return True
                log.warning("ntfy failed: %s", response.status)
        except Exception as exc:
            log.warning("ntfy failed: %s", exc)
        return False

    # -- rules --------------------------------------------------------------

    async def check(self, now: float | None = None) -> None:
        now = time.time() if now is None else now
        users = self.db.q(f"SELECT id, is_admin, {', '.join(f'{f}_enabled' for f in access.FEATURES)} FROM users")
        for user in users:
            if not access.allowed(self.db, "notify", user):
                continue
            p = prefs(self.db, user["id"])
            for switch, feature in SWITCHES.items():
                p[switch] = p[switch] and access.allowed(self.db, feature, user)
            if not (p["offline_min"] or p["faults"] or p["soc_below"] or any(p[k] for k in SWITCHES)):
                continue
            for row in self.db.q("SELECT sn FROM user_inverters WHERE user_id = ?", user["id"]):
                inv = self.hub.get(row["sn"])
                if inv is not None:
                    await self.check_inverter(user["id"], p, inv, now)
                    if p["warn_iso"] or p["warn_string"]:
                        await self.check_warnings(user["id"], p, inv, now)
                    if p["report_month"] or p["report_year"]:
                        await self.check_reports(user["id"], p, inv, now)

    def _warnings(self, sn: str, day: date) -> dict:
        """Monitoring warnings of a finished day, worked out once per system and day."""
        cached = self._daily.get(sn)
        if cached is None or cached[0] != day:
            found = {}
            iso = insights.iso_warning(self.db, sn, day)
            if iso:
                found["iso"] = iso
            string = insights.string_warning(self.db, sn, day)
            if string:
                found["string"] = string
            cached = self._daily[sn] = (day, found)
        return cached[1]

    async def check_warnings(self, user_id: int, p: dict, inv, now: float) -> None:
        yesterday = datetime.fromtimestamp(now, config.TZ).date() - timedelta(days=1)
        found = {k: w for k, w in self._warnings(inv.sn, yesterday).items() if p[f"warn_{k}"]}
        state = {r["kind"] for r in self.db.q("SELECT kind FROM notify_state WHERE user_id = ? AND sn = ?", user_id, inv.sn)}
        lang, name = p["lang"], inv.name or inv.sn
        for kind, warning in found.items():
            if kind in state:
                continue
            self.db.run("INSERT OR IGNORE INTO notify_state (user_id, sn, kind) VALUES (?, ?, ?)", user_id, inv.sn, kind)
            if kind == "iso":
                body = TEXTS.get(lang, "notify.iso_body", name=name, riso=round(warning["riso"] / 1000),
                                 usual=round((warning["usual"] or warning["riso"]) / 1000))
            else:
                body = TEXTS.get(lang, "notify.string_body", name=name, string=warning["string"],
                                 share=round(warning["share"] * 100), usual=round(warning["usual"] * 100))
            await self.send(user_id, TEXTS.get(lang, f"notify.{kind}_title", name=name), body, f"{inv.sn}:{kind}")
        for kind in ("iso", "string"):
            if kind in state and kind not in found:
                self.db.run("DELETE FROM notify_state WHERE user_id = ? AND sn = ? AND kind = ?", user_id, inv.sn, kind)

    async def check_reports(self, user_id: int, p: dict, inv, now: float) -> None:
        """On the first day of a month: the report of the month before; on 1 January also of the year."""
        local = datetime.fromtimestamp(now, config.TZ)
        if local.day != 1 or local.hour < REPORT_HOUR:
            return
        last = local.date() - timedelta(days=1)
        periods = ([last.strftime("%Y-%m")] if p["report_month"] else []) + ([str(last.year)] if local.month == 1 and p["report_year"] else [])
        lang, name = p["lang"], inv.name or inv.sn
        for period in periods:
            kind = f"report:{period}"
            if self.db.one("SELECT 1 FROM notify_state WHERE user_id = ? AND sn = ? AND kind = ?", user_id, inv.sn, kind):
                continue
            self.db.run("DELETE FROM notify_state WHERE user_id = ? AND sn = ? AND kind LIKE ? AND length(kind) = ?",
                        user_id, inv.sn, "report:%", len(kind))  # keep only the latest month and year
            self.db.run("INSERT INTO notify_state (user_id, sn, kind) VALUES (?, ?, ?)", user_id, inv.sn, kind)
            data = insights.report(self.db, inv.sn, period)
            totals = data["totals"]
            if totals is None:
                continue
            lines = [TEXTS.get(lang, "notify.report_body", generation=round(totals["pv_wh"] / 1000),
                               consumption=round(totals["house_wh"] / 1000),
                               autarky=round((totals["autarky"] or 0) * 100))]
            before = data["previous"]
            if before and before["pv_wh"] > 0:
                lines.append(TEXTS.get(lang, "notify.report_previous", change=f"{(totals['pv_wh'] / before['pv_wh'] - 1) * 100:+.0f}"))
            if data["expected_kwh"]:
                lines.append(TEXTS.get(lang, "notify.report_expected", share=round(totals["pv_wh"] / 1000 / data["expected_kwh"] * 100)))
            await self.send(user_id, TEXTS.get(lang, "notify.report_title", name=name, period=period), "\n".join(lines),
                            f"{inv.sn}:report")

    async def check_inverter(self, user_id: int, p: dict, inv, now: float) -> None:
        state = {r["kind"] for r in self.db.q("SELECT kind FROM notify_state WHERE user_id = ? AND sn = ?", user_id, inv.sn)}
        lang, name = p["lang"], inv.name or inv.sn
        tx = lambda key, **v: TEXTS.get(lang, f"notify.{key}", name=name, **v)  # noqa: E731

        def enter(kind: str) -> None:
            self.db.run("INSERT OR IGNORE INTO notify_state (user_id, sn, kind) VALUES (?, ?, ?)", user_id, inv.sn, kind)

        def leave(kind: str) -> None:
            self.db.run("DELETE FROM notify_state WHERE user_id = ? AND sn = ? AND kind = ?", user_id, inv.sn, kind)

        silent = now - inv.last_seen if inv.last_seen else None
        if p["offline_min"] and silent is not None and silent >= p["offline_min"] * 60:
            if "offline" not in state:
                enter("offline")
                await self.send(user_id, tx("offline_title"), tx("offline_body", minutes=round(silent / 60)), f"{inv.sn}:offline")
            return  # stale values: no fault or battery checks
        if "offline" in state:
            leave("offline")
            await self.send(user_id, tx("online_title"), tx("online_body"), f"{inv.sn}:offline")
        if not inv.online(now):
            return

        if p["faults"]:
            codes = {f["code"] for f in inv.faults()}
            known = {int(k.split(":")[1]) for k in state if k.startswith("fault:")}
            new = sorted(codes - known)
            for code in known - codes:
                leave(f"fault:{code}")
            for code in new:
                enter(f"fault:{code}")
            if new:
                body = "\n".join(TEXTS.fault(lang, code) for code in new)
                await self.send(user_id, tx("fault_title"), body, f"{inv.sn}:fault")
            elif known and not codes:
                await self.send(user_id, tx("fault_clear_title"), tx("fault_clear_body"), f"{inv.sn}:fault")

        soc = inv.metrics()["soc"] if p["soc_below"] and inv.has_battery else None
        if soc is not None:
            if soc < p["soc_below"] and "soc" not in state:
                enter("soc")
                await self.send(user_id, tx("soc_title"), tx("soc_body", soc=round(soc)), f"{inv.sn}:soc")
            elif soc >= p["soc_below"] + SOC_HYSTERESIS and "soc" in state:
                leave("soc")

    async def run(self) -> None:
        while True:
            await asyncio.sleep(CHECK_S)
            try:
                await self.check()
            except Exception:
                log.exception("notification check failed")

    async def close(self) -> None:
        if self.session is not None:
            await self.session.close()
