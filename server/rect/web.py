"""Web interface and JSON API on WEB_PORT.

Login, live view (Server-Sent Events), history, pairing, data export and the admin
pages, plus the static web app and the read-only public API for API keys (/api/v1).
Meant to run behind a TLS-terminating reverse proxy.
"""

import asyncio
import hashlib
import html
import ipaddress
import json
import logging
import mimetypes
import re
import time
from datetime import date, datetime
from pathlib import Path

from aiohttp import web

from . import access, apikeys, auth, brand, config, economics, export, history, htmlclean, insights, notify, plant, slave_history
from .db import Database
from .live import BUCKET_S, DAILY_FIELDS, SAMPLE_FIELDS, SN_RE, Hub, Inverter, day_bounds

log = logging.getLogger("rect.web")

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"
# __Host-: the browser only accepts it over HTTPS, for the whole host and from this host alone.
COOKIE = "__Host-rect_session" if config.COOKIE_SECURE else "rect_session"
SESSION_TTL_S = 30 * 86400
KEEPALIVE_S = 20  # below the 100 s idle timeout of Cloudflare
USERNAME_RE = re.compile(r"^[A-Za-z0-9_.@-]{3,64}$")
MONTH_RE = re.compile(r"^20\d\d-(0[1-9]|1[0-2])$")  # years 2000-2099 only, as in DATE_RE and PERIOD_RE
LEGAL_KINDS = ("imprint", "privacy")
MAX_LEGAL_HTML = 50_000
URL_RE = re.compile(r"^https?://[^\s<>\"']{3,500}$")
MIN_PASSWORD_LEN = 8
MAX_PASSWORD_LEN = 256
MAX_PAIR_REQUESTS = 5  # open requests per user
CSP = (
    "default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; "
    "connect-src 'self'; manifest-src 'self'; worker-src 'self'; "
    "frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
)

DB = web.AppKey("db", Database)
HUB = web.AppKey("hub", Hub)
NOTIFIER = web.AppKey("notifier", notify.Notifier)
MARKET = web.AppKey("market", economics.MarketPrices)
WEATHER = web.AppKey("weather", plant.Weather)
USER_COLUMNS = "u.id, u.username, u.is_admin, " + ", ".join(f"u.{f}_enabled" for f in access.FEATURES)

login_limiter = auth.Limiter(max_failures=5, window_s=300)
# Failed logins per client address over all user names (only with a public address, see client_ip).
login_ip_limiter = auth.Limiter(max_failures=20, window_s=900)
register_limiter = auth.Limiter(max_failures=5, window_s=3600)  # new accounts per address and hour
password_limiter = auth.Limiter(max_failures=5, window_s=900)  # wrong current passwords per user
share_limiter = auth.Limiter(max_failures=20, window_s=600)  # share requests per user
pair_limiter = auth.Limiter(max_failures=5, window_s=900)
# Requests per API key and minute; the inverter sends new values every 20 s anyway.
api_limiter = auth.Limiter(max_failures=60, window_s=60)
# Exports per user and 10 minutes; at most two are built at the same time.
export_limiter = auth.Limiter(max_failures=10, window_s=600)
# Test notifications per user and 10 minutes.
notify_test_limiter = auth.Limiter(max_failures=5, window_s=600)
_export_slots = asyncio.Semaphore(2)
_report_slots = asyncio.Semaphore(2)  # reports over many 5-minute values, built in worker threads
report_limiter = auth.Limiter(max_failures=30, window_s=600)  # such reports per user and 10 minutes
edit_limiter = auth.Limiter(max_failures=30, window_s=600)  # saved tariffs, prices and setups per user
MAX_TARIFFS = 50  # per system


async def in_worker(request: web.Request, user, func, *args):
    """Runs a heavy read in a worker thread with a read-only connection, limited per user."""
    key = str(user["id"])
    if report_limiter.blocked(key):
        raise ApiError(429, "too_many_requests")
    report_limiter.fail(key)
    path = request.app[DB].path

    def work():
        db = Database.reader(path)
        try:
            return func(db, *args)
        finally:
            db.close()

    async with _report_slots:
        return await asyncio.get_running_loop().run_in_executor(None, work)


def count_edit(user) -> None:
    key = str(user["id"])
    if edit_limiter.blocked(key):
        raise ApiError(429, "too_many_requests")
    edit_limiter.fail(key)
PERIOD_RE = re.compile(r"^20\d\d(-(0[1-9]|1[0-2]))?$")
DATE_RE = re.compile(r"^20\d\d-\d{2}-\d{2}$")

mimetypes.add_type("application/manifest+json", ".webmanifest")


class ApiError(Exception):
    """An API error; `code` is translated by the web app (errors.<code> in the language files)."""

    def __init__(self, status: int, code: str):
        super().__init__(code)
        self.status = status
        self.code = code


@web.middleware
async def middleware(request: web.Request, handler):
    is_api = request.path.startswith("/api/")
    if is_api and request.method == "POST" and request.content_type != "application/json":
        raise web.HTTPUnsupportedMediaType()
    try:
        response = await handler(request)
    except ApiError as exc:
        response = web.json_response({"error": exc.code}, status=exc.status)
    except web.HTTPException as exc:  # not found, method not allowed, ...: with the same headers
        response = web.Response(status=exc.status, reason=exc.reason, text=exc.text, headers=exc.headers)
    if not response.prepared:
        secure_headers(response.headers, "no-store" if is_api else "no-cache")
    return response


def secure_headers(headers, cache: str) -> None:
    """Set on every response; streamed responses call it before they start."""
    headers.setdefault("X-Content-Type-Options", "nosniff")
    headers.setdefault("Referrer-Policy", "same-origin")
    headers.setdefault("X-Frame-Options", "DENY")
    headers.setdefault("Content-Security-Policy", CSP)
    headers.setdefault("Cache-Control", cache)
    if config.COOKIE_SECURE:  # served over HTTPS: browsers keep to it
        headers.setdefault("Strict-Transport-Security", "max-age=31536000")


# -- helpers ----------------------------------------------------------------


HEALTH_MAX_S = 60  # the hub ticks every 10 s
MAX_JSON = 256 * 1024  # request bodies; uploads (logo, prices, slave history) up to client_max_size
UPLOAD_JSON = 4 * 1024 * 1024


async def read_json(request: web.Request, max_bytes: int = MAX_JSON) -> dict:
    if request.content_length is not None and request.content_length > max_bytes:
        raise ApiError(413, "request_too_large")
    body = await request.content.read(max_bytes + 1)
    if len(body) > max_bytes:
        raise ApiError(413, "request_too_large")
    try:
        data = json.loads(body)
    except ValueError:
        raise ApiError(400, "invalid_request") from None
    if not isinstance(data, dict):
        raise ApiError(400, "invalid_request")
    return data


def text(data: dict, key: str) -> str:
    value = data.get(key, "")
    return value.strip() if isinstance(value, str) else ""


# Each scrypt run needs 128 MiB; never run more than two at once, and refuse when many wait.
_hash_slots = asyncio.Semaphore(2)
MAX_HASH_WAITING = 16
_hash_waiting = 0


async def _hashing(func, *args):
    global _hash_waiting
    if _hash_waiting >= MAX_HASH_WAITING:
        raise ApiError(503, "busy")
    _hash_waiting += 1
    try:
        async with _hash_slots:
            return await asyncio.get_running_loop().run_in_executor(None, func, *args)
    finally:
        _hash_waiting -= 1


async def hash_password(password: str) -> str:
    return await _hashing(auth.hash_password, password)


async def verify_password(password: str, stored: str) -> bool:
    return await _hashing(auth.verify_password, password, stored)


def client_ip(request: web.Request) -> str:
    """The client's address: from CLIENT_IP_HEADER (the last entry the proxy added), else the TCP peer."""
    if config.CLIENT_IP_HEADER:
        value = request.headers.get(config.CLIENT_IP_HEADER, "").split(",")[-1].strip()
        try:
            return str(ipaddress.ip_address(value))
        except ValueError:
            pass
    return request.remote or ""


def public_ip(request: web.Request) -> str:
    """The client's address if it tells clients apart; behind an unconfigured proxy all share one."""
    ip = client_ip(request)
    try:
        return ip if ipaddress.ip_address(ip).is_global else ""
    except ValueError:
        return ""


def check_new_password(password) -> str:
    if not isinstance(password, str) or not MIN_PASSWORD_LEN <= len(password) <= MAX_PASSWORD_LEN:
        raise ApiError(400, "password_too_short")
    return password


def check_username(username: str) -> str:
    if not USERNAME_RE.match(username):
        raise ApiError(400, "username_invalid")
    return username


def current_user(request: web.Request):
    token = request.cookies.get(COOKIE)
    if not token:
        return None
    return request.app[DB].one(
        f"""SELECT {USER_COLUMNS} FROM sessions s JOIN users u ON u.id = s.user_id
           WHERE s.token_hash = ? AND s.expires_at > ?""",
        auth.token_hash(token), int(time.time()),
    )


def require_user(request: web.Request):
    user = current_user(request)
    if user is None:
        raise ApiError(401, "not_logged_in")
    return user


def require_admin(request: web.Request):
    user = require_user(request)
    if not user["is_admin"]:
        raise ApiError(403, "admin_only")
    return user


def start_session(request: web.Request, response: web.Response, user_id: int) -> None:
    token = auth.new_token()
    request.app[DB].run(
        "INSERT INTO sessions (token_hash, user_id, expires_at) VALUES (?, ?, ?)",
        auth.token_hash(token), user_id, int(time.time()) + SESSION_TTL_S,
    )
    response.set_cookie(
        COOKIE, token, max_age=SESSION_TTL_S, path="/", httponly=True, secure=config.COOKIE_SECURE, samesite="Lax"
    )


def inverter_for(request: web.Request, user) -> Inverter:
    sn = request.match_info["sn"]
    db = request.app[DB]
    linked = db.one("SELECT 1 FROM user_inverters WHERE user_id = ? AND sn = ?", user["id"], sn)
    inv = request.app[HUB].get(sn) if (linked or user["is_admin"]) else None
    if inv is None:
        raise ApiError(404, "inverter_not_found")
    return inv


# -- static files -----------------------------------------------------------


def asset_version() -> str:
    """Hash over all static files. It changes with every release and is appended to the
    asset URLs (?v=...), so no browser, service worker or CDN keeps serving an old file."""
    digest = hashlib.sha256()
    for path in sorted(p for p in STATIC_DIR.rglob("*") if p.is_file()):
        digest.update(path.relative_to(STATIC_DIR).as_posix().encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()[:10]


VERSION = asset_version()


def versioned(name: str, content_type: str):
    body = (STATIC_DIR / name).read_text(encoding="utf-8").replace("__VERSION__", VERSION)

    async def handler(request: web.Request) -> web.Response:
        return web.Response(text=body, content_type=content_type)

    return handler


INDEX_HTML = (STATIC_DIR / "index.html").read_text(encoding="utf-8").replace("__VERSION__", VERSION)
BASE_MANIFEST = json.loads((STATIC_DIR / "manifest.webmanifest").read_text(encoding="utf-8"))


async def health(request: web.Request) -> web.Response:
    """For the Docker health check and external monitoring; no login, so it tells nothing else."""
    ok = time.monotonic() - request.app[HUB].last_tick < HEALTH_MAX_S
    return web.Response(text="ok" if ok else "stalled", status=200 if ok else 503)


async def index(request: web.Request) -> web.Response:
    """The app shell with the name, colour and icons of the instance's branding."""
    s = brand.settings(request.app[DB])
    page = (
        INDEX_HTML.replace("__BRAND_NAME__", html.escape(s["name"]))
        .replace("__THEME_COLOR__", s["colors"].get("accent", BASE_MANIFEST["theme_color"]))
        .replace("__BRAND_REV__", html.escape(s["rev"]))
    )
    return web.Response(text=page, content_type="text/html")


async def manifest(request: web.Request) -> web.Response:
    body = json.dumps(brand.manifest(BASE_MANIFEST, brand.settings(request.app[DB])), ensure_ascii=False)
    return web.Response(text=body, content_type="application/manifest+json")


async def brand_css(request: web.Request) -> web.Response:
    return web.Response(text=brand.css(brand.settings(request.app[DB])), content_type="text/css")


async def brand_file(request: web.Request) -> web.FileResponse:
    path = brand.file_for(request.match_info["name"], STATIC_DIR / "assets" / "icons")
    if path is None:
        raise web.HTTPNotFound()
    return web.FileResponse(path)


# -- account ----------------------------------------------------------------


def legal_links(db: Database) -> dict:
    """Where the footer links point: an external URL, the built-in page, or nowhere."""
    links = {}
    for kind in LEGAL_KINDS:
        url = db.setting(f"legal.{kind}.url")
        if url:
            links[kind] = url
        elif db.setting(f"legal.{kind}.html"):
            links[kind] = f"/legal/{kind}"
    return links


def brand_info(db: Database) -> dict:
    s = brand.settings(db)
    return {"name": s["name"], "footer": s["footer"], "rev": s["rev"], "custom": brand.is_custom(s)}


async def get_config(request: web.Request) -> web.Response:
    db = request.app[DB]
    return web.json_response(
        {"allow_registration": config.ALLOW_REGISTRATION, "legal": legal_links(db), "brand": brand_info(db)}
    )


async def legal_page(request: web.Request) -> web.Response:
    """Imprint or privacy policy as entered by the admin. Public: required without login.
    The HTML comes from the admin; it is filtered (htmlclean) and the CSP blocks scripts."""
    kind = request.match_info["kind"]
    db = request.app[DB]
    content = htmlclean.clean(db.setting(f"legal.{kind}.html")) if kind in LEGAL_KINDS else ""
    if not content:
        raise web.HTTPNotFound()
    s = brand.settings(db)
    page = (
        "<!DOCTYPE html>\n<html>\n<head>\n<meta charset=\"utf-8\">\n"
        "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">\n"
        f"<meta name=\"robots\" content=\"noindex\">\n<title>{html.escape(s['name'])}</title>\n"
        f"<link rel=\"stylesheet\" href=\"/assets/style.css?v={VERSION}\">\n"
        f"<link rel=\"stylesheet\" href=\"/brand.css?v={html.escape(s['rev'])}\">\n"
        f"</head>\n<body>\n<main class=\"content\"><article class=\"card legal\">\n{content}\n"
        "</article></main>\n</body>\n</html>\n"
    )
    return web.Response(text=page, content_type="text/html")


async def login(request: web.Request) -> web.Response:
    data = await read_json(request)
    username = text(data, "username")
    password = data.get("password") if isinstance(data.get("password"), str) else ""
    ip = public_ip(request)
    # With a known client address a user name is only locked for that address,
    # so nobody can lock out the admin from elsewhere.
    key = f"{username.lower()[:64]}|{ip}"
    if login_limiter.blocked(key) or (ip and login_ip_limiter.blocked(ip)):
        raise ApiError(429, "too_many_attempts")
    row = request.app[DB].one("SELECT id, password_hash FROM users WHERE username = ?", username)
    if len(password) > MAX_PASSWORD_LEN:
        valid = False
    else:
        valid = await verify_password(password, row["password_hash"] if row else auth.DUMMY_HASH)
    if row is None or not valid:
        login_limiter.fail(key)
        if ip:
            login_ip_limiter.fail(ip)
        raise ApiError(401, "login_failed")
    login_limiter.reset(key)
    if auth.needs_rehash(row["password_hash"]):
        request.app[DB].run(
            "UPDATE users SET password_hash = ? WHERE id = ?", await hash_password(password), row["id"]
        )
    response = web.json_response({"ok": True})
    start_session(request, response, row["id"])
    return response


async def register(request: web.Request) -> web.Response:
    if not config.ALLOW_REGISTRATION:
        raise ApiError(403, "registration_disabled")
    key = public_ip(request) or "all"  # without known addresses the limit is for everyone together
    if register_limiter.blocked(key):
        raise ApiError(429, "too_many_attempts")
    data = await read_json(request)
    username = check_username(text(data, "username"))
    password = check_new_password(data.get("password"))
    db = request.app[DB]
    if db.one("SELECT 1 FROM users WHERE username = ?", username):
        raise ApiError(409, "username_taken")
    register_limiter.fail(key)
    cursor = db.run(
        "INSERT INTO users (username, password_hash, is_admin, created_at) VALUES (?, ?, 0, ?)",
        username, await hash_password(password), int(time.time()),
    )
    response = web.json_response({"ok": True})
    start_session(request, response, cursor.lastrowid)
    return response


async def logout(request: web.Request) -> web.Response:
    token = request.cookies.get(COOKIE)
    if token:
        request.app[DB].run("DELETE FROM sessions WHERE token_hash = ?", auth.token_hash(token))
    response = web.json_response({"ok": True})
    response.del_cookie(COOKIE, path="/")
    return response


async def me(request: web.Request) -> web.Response:
    user = require_user(request)
    hub = request.app[HUB]
    rows = request.app[DB].q("SELECT sn FROM user_inverters WHERE user_id = ?", user["id"])
    inverters = [hub.summary(inv) for inv in (hub.get(r["sn"]) for r in rows) if inv]
    inverters.sort(key=lambda i: (i["name"] or i["sn"]).lower())
    db = request.app[DB]
    return web.json_response(
        {
            "id": user["id"],
            "username": user["username"],
            "is_admin": bool(user["is_admin"]),
            "inverters": inverters,
            "api": access.allowed(db, "api", user),
            "api_keys": apikeys.count(db, user["id"]),
            "export": access.allowed(db, "export", user),
            "notify": access.allowed(db, "notify", user),
            "economics": access.allowed(db, "economics", user),
            "forecast": access.allowed(db, "forecast", user),
            "battery": access.allowed(db, "battery", user),
            "monitoring": access.allowed(db, "monitoring", user),
            "reports": access.allowed(db, "reports", user),
            "retention_days": config.RETENTION_DAYS,
            "pair_requests": [
                r["sn"] for r in db.q("SELECT sn FROM pair_requests WHERE user_id = ? ORDER BY created_at", user["id"])
            ],
            "open_pair_requests": db.one("SELECT COUNT(*) AS n FROM pair_requests")["n"] if user["is_admin"] else 0,
        }
    )


async def change_password(request: web.Request) -> web.Response:
    user = require_user(request)
    data = await read_json(request)
    current = data.get("current") if isinstance(data.get("current"), str) else ""
    new = check_new_password(data.get("new"))
    db = request.app[DB]
    key = str(user["id"])
    if password_limiter.blocked(key):
        raise ApiError(429, "too_many_attempts")
    row = db.one("SELECT password_hash FROM users WHERE id = ?", user["id"])
    if len(current) > MAX_PASSWORD_LEN or not await verify_password(current, row["password_hash"]):
        password_limiter.fail(key)
        raise ApiError(400, "wrong_current_password")
    password_limiter.reset(key)
    db.run("UPDATE users SET password_hash = ? WHERE id = ?", await hash_password(new), user["id"])
    token = request.cookies.get(COOKIE, "")
    db.run("DELETE FROM sessions WHERE user_id = ? AND token_hash != ?", user["id"], auth.token_hash(token))
    return web.json_response({"ok": True})


async def pair(request: web.Request) -> web.Response:
    user = require_user(request)
    key = f"pair:{user['id']}"
    if pair_limiter.blocked(key):
        raise ApiError(429, "too_many_attempts")
    data = await read_json(request)
    sn = text(data, "inverter_sn").upper()
    battery_sn = text(data, "battery_sn").upper()
    inv = request.app[HUB].get(sn) if SN_RE.match(sn) else None
    # Any battery serial the inverter ever reported counts; the module order changes on restarts.
    if inv is None or battery_sn not in inv.battery_serials:
        pair_limiter.fail(key)
        raise ApiError(400, "pair_failed")
    pair_limiter.reset(key)
    db = request.app[DB]
    if db.one("SELECT 1 FROM user_inverters WHERE user_id = ? AND sn = ?", user["id"], inv.sn):
        return web.json_response({"ok": True, "sn": inv.sn, "pending": False})
    if db.one("SELECT 1 FROM user_inverters WHERE sn = ?", inv.sn):
        raise ApiError(409, "inverter_owned")
    if user["is_admin"]:
        request.app[HUB].register(inv.sn)
        db.run("INSERT OR IGNORE INTO user_inverters (user_id, sn) VALUES (?, ?)", user["id"], inv.sn)
        return web.json_response({"ok": True, "sn": inv.sn, "pending": False})
    # Serial numbers come from port 8899, where anyone can claim to be any inverter.
    # So they only make a request; an admin approves it.
    if db.one("SELECT COUNT(*) AS n FROM pair_requests WHERE user_id = ?", user["id"])["n"] >= MAX_PAIR_REQUESTS:
        raise ApiError(429, "too_many_requests")
    db.run(
        "INSERT OR IGNORE INTO pair_requests (user_id, sn, created_at) VALUES (?, ?, ?)",
        user["id"], inv.sn, int(time.time()),
    )
    return web.json_response({"ok": True, "sn": inv.sn, "pending": True})


async def unpair(request: web.Request) -> web.Response:
    user = require_user(request)
    db, sn = request.app[DB], request.match_info["sn"]
    db.run("DELETE FROM user_inverters WHERE user_id = ? AND sn = ?", user["id"], sn)
    db.run("DELETE FROM pair_requests WHERE user_id = ? AND sn = ?", user["id"], sn)
    return web.json_response({"ok": True})


async def shared_users(request: web.Request) -> web.Response:
    inv = inverter_for(request, require_user(request))
    rows = request.app[DB].q(
        "SELECT u.username FROM user_inverters ui JOIN users u ON u.id = ui.user_id WHERE ui.sn = ? ORDER BY u.username",
        inv.sn,
    )
    return web.json_response([r["username"] for r in rows])


async def share(request: web.Request) -> web.Response:
    """An owner (or admin) adds another account to the inverter, e.g. family members."""
    user = require_user(request)
    inv = inverter_for(request, user)
    if share_limiter.blocked(str(user["id"])):  # also slows down guessing user names
        raise ApiError(429, "too_many_requests")
    share_limiter.fail(str(user["id"]))
    username = text(await read_json(request), "username")
    db = request.app[DB]
    target = db.one("SELECT id FROM users WHERE username = ?", username)
    if target is None:
        raise ApiError(404, "user_not_found")
    db.run("INSERT OR IGNORE INTO user_inverters (user_id, sn) VALUES (?, ?)", target["id"], inv.sn)
    return web.json_response({"ok": True})


# -- inverter data ----------------------------------------------------------


async def live(request: web.Request) -> web.Response:
    inv = inverter_for(request, require_user(request))
    return web.json_response(request.app[HUB].snapshot(inv))


MAX_STREAMS_PER_USER = 8
_streams: dict[int, int] = {}  # open live streams per user


def still_allowed(request: web.Request, user_id: int) -> bool:
    """For long-lived responses: the session is still valid and still sees the inverter."""
    try:
        user = require_user(request)
        inverter_for(request, user)
    except ApiError:
        return False
    return user["id"] == user_id


async def stream(request: web.Request) -> web.StreamResponse:
    user = require_user(request)
    inv = inverter_for(request, user)
    hub = request.app[HUB]
    if _streams.get(user["id"], 0) >= MAX_STREAMS_PER_USER:
        raise ApiError(429, "too_many_requests")
    _streams[user["id"]] = _streams.get(user["id"], 0) + 1
    try:
        return await _stream(request, user["id"], inv, hub)
    finally:
        _streams[user["id"]] -= 1
        if not _streams[user["id"]]:
            del _streams[user["id"]]


async def _stream(request: web.Request, user_id: int, inv: Inverter, hub: Hub) -> web.StreamResponse:
    response = web.StreamResponse(headers={"Content-Type": "text/event-stream", "X-Accel-Buffering": "no"})
    secure_headers(response.headers, "no-store, no-transform")
    await response.prepare(request)
    queue = inv.subscribe()
    next_check = time.monotonic() + KEEPALIVE_S
    try:
        await response.write(f"data: {json.dumps(hub.snapshot(inv))}\n\n".encode())
        while True:
            try:
                snapshot = await asyncio.wait_for(queue.get(), KEEPALIVE_S)
                message = f"data: {json.dumps(snapshot)}\n\n".encode()
            except asyncio.TimeoutError:
                message = b": ping\n\n"
            if time.monotonic() >= next_check:
                # ends the stream after logout, a password change or when the inverter was taken away
                if not still_allowed(request, user_id):
                    break
                next_check = time.monotonic() + KEEPALIVE_S
            await response.write(message)
    except (ConnectionResetError, ConnectionError):
        pass
    finally:
        inv.unsubscribe(queue)
    return response


async def details(request: web.Request) -> web.Response:
    inv = inverter_for(request, require_user(request))
    return web.json_response(request.app[HUB].details(inv))


def day_data(db: Database, sn: str, requested: str) -> dict:
    """5-minute means of one day (?date=YYYY-MM-DD, default today)."""
    try:
        day = date.fromisoformat(requested) if DATE_RE.match(requested) else datetime.now(config.TZ).date()
    except ValueError:
        day = datetime.now(config.TZ).date()
    start, end = day_bounds(day)
    rows = db.q(
        f"SELECT ts, {', '.join(SAMPLE_FIELDS)} FROM samples WHERE sn = ? AND ts >= ? AND ts < ? ORDER BY ts",
        sn, start, end,
    )
    return {
        "date": day.isoformat(),
        "start": start,
        "end": end,
        "bucket_s": BUCKET_S,
        "fields": ["ts", *SAMPLE_FIELDS],
        "rows": [list(r) for r in rows],
    }


def month_data(db: Database, sn: str, month: str) -> dict:
    """Day totals of one month (?month=YYYY-MM, default this month)."""
    if not MONTH_RE.match(month):
        month = datetime.now(config.TZ).strftime("%Y-%m")
    rows = db.q(
        f"SELECT day, {', '.join(DAILY_FIELDS)} FROM daily WHERE sn = ? AND day LIKE ? ORDER BY day",
        sn, f"{month}-%",
    )
    return {"month": month, "fields": ["day", *DAILY_FIELDS], "rows": [list(r) for r in rows]}


def months_data(db: Database, sn: str) -> dict:
    """Totals of every month with data, for the year view."""
    sums = ", ".join(f"SUM({f})" for f in DAILY_FIELDS)
    rows = db.q(f"SELECT SUBSTR(day, 1, 7) AS month, {sums} FROM daily WHERE sn = ? GROUP BY month ORDER BY month", sn)
    return {"fields": ["month", *DAILY_FIELDS], "rows": [list(r) for r in rows]}


async def day_history(request: web.Request) -> web.Response:
    inv = inverter_for(request, require_user(request))
    return web.json_response(day_data(request.app[DB], inv.sn, request.query.get("date", "")))


async def month_history(request: web.Request) -> web.Response:
    inv = inverter_for(request, require_user(request))
    return web.json_response(month_data(request.app[DB], inv.sn, request.query.get("month", "")))


async def months_history(request: web.Request) -> web.Response:
    inv = inverter_for(request, require_user(request))
    return web.json_response(months_data(request.app[DB], inv.sn))


# -- data export --------------------------------------------------------------


def export_request(request: web.Request, user) -> export.Request:
    """Checks the query of /api/export: inverters (all or sn,sn), from, to (YYYY-MM-DD,
    optional), resolution (5min, day, month or all), format and, for CSV, sep."""
    query = request.query
    db = request.app[DB]
    linked = {r["sn"] for r in db.q("SELECT sn FROM user_inverters WHERE user_id = ?", user["id"])}
    selection = query.get("inverters", "all")
    sns = linked if selection == "all" else set(filter(None, selection.split(",")))
    if not sns:
        raise ApiError(400, "export_no_inverter")
    if not sns <= linked:
        raise ApiError(404, "inverter_not_found")
    marks = ", ".join("?" * len(sns))
    inverters = [
        dict(row)
        for row in db.q(
            f"SELECT sn, name, bms_sn, first_seen, last_seen FROM inverters WHERE sn IN ({marks}) ORDER BY name, sn", *sorted(sns)
        )
    ]
    resolution, fmt = query.get("resolution", "day"), query.get("format", "csv")
    separator = query.get("sep", "comma")
    if resolution not in (*export.RESOLUTIONS, export.ALL) or fmt not in export.FORMATS or separator not in export.SEPARATORS:
        raise ApiError(400, "invalid_request")
    today = datetime.now(config.TZ).date()
    try:
        last = date.fromisoformat(query["to"]) if DATE_RE.match(query.get("to", "")) else today
        if DATE_RE.match(query.get("from", "")):
            first = date.fromisoformat(query["from"])
        else:  # everything: from the oldest stored day, or the day the first inverter was seen
            first = datetime.fromtimestamp(min(i["first_seen"] for i in inverters), config.TZ).date()
            oldest = db.one(f"SELECT MIN(day) AS day FROM daily WHERE sn IN ({marks})", *sorted(sns))["day"]
            if oldest:
                first = min(first, date.fromisoformat(oldest))
    except ValueError:
        raise ApiError(400, "invalid_request") from None
    if first > last:
        raise ApiError(400, "export_range")
    return export.Request(inverters, first, last, resolution, fmt, separator)


async def export_data(request: web.Request) -> web.StreamResponse:
    """Downloads the history of the user's systems; built in a worker thread, then streamed."""
    user = require_user(request)
    db = request.app[DB]
    if not access.allowed(db, "export", user):
        raise ApiError(403, "export_disabled")
    req = export_request(request, user)
    limit = f"export:{user['id']}"
    if export_limiter.blocked(limit):
        raise ApiError(429, "too_many_requests")
    export_limiter.fail(limit)
    loop = asyncio.get_running_loop()
    async with _export_slots:
        out = await loop.run_in_executor(None, export.build, db.path, req)
    try:
        size = out.seek(0, 2)
        out.seek(0)
        response = web.StreamResponse(
            headers={
                "Content-Type": req.content_type(),
                "Content-Disposition": f'attachment; filename="{req.filename()}"',
                "Content-Length": str(size),
            }
        )
        secure_headers(response.headers, "no-store")
        await response.prepare(request)
        while chunk := out.read(256 * 1024):
            await response.write(chunk)
        await response.write_eof()
        return response
    finally:
        out.close()


# -- API keys (managed in the web app) ----------------------------------------


def key_id(request: web.Request) -> int:
    return int(request.match_info["key_id"])


async def list_keys(request: web.Request) -> web.Response:
    user = require_user(request)
    db = request.app[DB]
    return web.json_response({"allowed": access.allowed(db, "api", user), "keys": apikeys.describe(db, user["id"])})


async def create_key(request: web.Request) -> web.Response:
    user = require_user(request)
    db = request.app[DB]
    if not access.allowed(db, "api", user):
        raise ApiError(403, "api_disabled")
    data = await read_json(request)
    name = text(data, "name")
    if not 1 <= len(name) <= apikeys.MAX_NAME_LEN:
        raise ApiError(400, "api_key_name_invalid")
    allow_json, allow_metrics = data.get("json") is True, data.get("metrics") is True
    if not (allow_json or allow_metrics):
        raise ApiError(400, "api_key_no_format")
    selection = data.get("inverters")
    if selection == "all":
        sns = None
    elif isinstance(selection, list) and selection and all(isinstance(sn, str) for sn in selection):
        sns = sorted(set(selection))
        linked = {r["sn"] for r in db.q("SELECT sn FROM user_inverters WHERE user_id = ?", user["id"])}
        if not set(sns) <= linked:
            raise ApiError(404, "inverter_not_found")
    else:
        raise ApiError(400, "api_key_no_inverter")
    if apikeys.count(db, user["id"]) >= apikeys.MAX_KEYS_PER_USER:
        raise ApiError(400, "api_key_limit")
    token = apikeys.create(db, user["id"], name, sns, allow_json, allow_metrics)
    return web.json_response({"ok": True, "token": token})


async def lock_key(request: web.Request) -> web.Response:
    """Locks or unlocks one of the user's own keys; the admin uses admin_lock_key."""
    user = require_user(request)
    disabled = (await read_json(request)).get("disabled") is True
    if not apikeys.set_disabled(request.app[DB], key_id(request), disabled, user["id"]):
        raise ApiError(404, "api_key_not_found")
    return web.json_response({"ok": True})


async def delete_key(request: web.Request) -> web.Response:
    user = require_user(request)
    if not apikeys.delete(request.app[DB], key_id(request), user["id"]):
        raise ApiError(404, "api_key_not_found")
    return web.json_response({"ok": True})


# -- notifications --------------------------------------------------------------


def require_notify(request: web.Request):
    user = require_user(request)
    if not access.allowed(request.app[DB], "notify", user):
        raise ApiError(403, "notify_disabled")
    return user


async def get_notify(request: web.Request) -> web.Response:
    user = require_user(request)
    db = request.app[DB]
    allowed = access.allowed(db, "notify", user)
    return web.json_response(
        {
            "allowed": allowed,
            "prefs": notify.prefs(db, user["id"]),
            "devices": notify.device_count(db, user["id"]),
            "vapid_public": notify.vapid_public(db) if allowed else "",
            "ntfy_server": notify.ntfy_server(db),
            "offline_choices": notify.OFFLINE_CHOICES,
            "soc_choices": notify.SOC_CHOICES,
            "switches": {k: access.allowed(db, f, user) for k, f in notify.SWITCHES.items()},
        }
    )


async def set_notify(request: web.Request) -> web.Response:
    user = require_notify(request)
    data = await read_json(request)
    offline_min, soc_below = data.get("offline_min"), data.get("soc_below")
    topic, lang = text(data, "ntfy_topic"), text(data, "lang")
    if offline_min not in notify.OFFLINE_CHOICES or soc_below not in notify.SOC_CHOICES or not isinstance(data.get("faults"), bool):
        raise ApiError(400, "invalid_request")
    if topic and not notify.TOPIC_RE.match(topic):
        raise ApiError(400, "ntfy_topic_invalid")
    if not re.fullmatch(r"[a-z]{2}", lang):
        lang = "en"
    switches = {k: data.get(k, False) for k in notify.SWITCHES}
    if not all(isinstance(v, bool) for v in switches.values()):
        raise ApiError(400, "invalid_request")
    values = {"offline_min": offline_min, "faults": data["faults"], "soc_below": soc_below, **switches,
              "ntfy_topic": topic, "lang": lang}
    notify.save_prefs(request.app[DB], user["id"], values)
    return web.json_response({"ok": True})


async def push_subscribe(request: web.Request) -> web.Response:
    user = require_notify(request)
    data = await read_json(request)
    keys = data.get("keys") if isinstance(data.get("keys"), dict) else {}
    endpoint, p256dh, auth_secret = text(data, "endpoint"), text(keys, "p256dh"), text(keys, "auth")
    if not notify.push_endpoint_ok(endpoint):
        raise ApiError(400, "push_endpoint_invalid")
    if not (re.fullmatch(r"[A-Za-z0-9_-]{40,200}", p256dh) and re.fullmatch(r"[A-Za-z0-9_-]{10,64}", auth_secret)):
        raise ApiError(400, "invalid_request")
    db = request.app[DB]
    known = db.one("SELECT 1 FROM push_subscriptions WHERE user_id = ? AND endpoint = ?", user["id"], endpoint)
    if not known and notify.device_count(db, user["id"]) >= notify.MAX_SUBSCRIPTIONS:
        raise ApiError(400, "push_limit")
    notify.subscribe(db, user["id"], endpoint, p256dh, auth_secret)
    return web.json_response({"ok": True, "devices": notify.device_count(db, user["id"])})


async def push_unsubscribe(request: web.Request) -> web.Response:
    user = require_user(request)
    db = request.app[DB]
    notify.unsubscribe(db, user["id"], text(await read_json(request), "endpoint"))
    return web.json_response({"ok": True, "devices": notify.device_count(db, user["id"])})


async def notify_test(request: web.Request) -> web.Response:
    user = require_notify(request)
    limit = f"notify-test:{user['id']}"
    if notify_test_limiter.blocked(limit):
        raise ApiError(429, "too_many_requests")
    notify_test_limiter.fail(limit)
    lang = text(await read_json(request), "lang")
    if not re.fullmatch(r"[a-z]{2}", lang):
        lang = notify.prefs(request.app[DB], user["id"])["lang"]
    title = notify.TEXTS.get(lang, "notify.test_title")
    sent = await request.app[NOTIFIER].send(user["id"], title, notify.TEXTS.get(lang, "notify.test_body"), "test")
    if not sent:
        raise ApiError(400, "notify_no_channel")
    return web.json_response({"ok": True, "sent": sent})


# -- economics ------------------------------------------------------------------


def economics_inverter(request: web.Request) -> Inverter:
    """The system of the URL, for users with the economics feature; everyone who sees
    a system may edit its prices (family members share one tariff)."""
    user = require_user(request)
    if not access.allowed(request.app[DB], "economics", user):
        raise ApiError(403, "economics_disabled")
    return inverter_for(request, user)


async def economics_report(request: web.Request) -> web.Response:
    inv = economics_inverter(request)
    period = request.query.get("period", "")
    if not PERIOD_RE.match(period):
        period = datetime.now(config.TZ).strftime("%Y-%m")
    key = str(require_user(request)["id"])
    if report_limiter.blocked(key):
        raise ApiError(429, "too_many_requests")
    report_limiter.fail(key)
    async with _report_slots:
        data = await asyncio.get_running_loop().run_in_executor(None, economics.report, request.app[DB].path, inv.sn, period)
    return web.json_response(data)


async def list_tariffs(request: web.Request) -> web.Response:
    inv = economics_inverter(request)
    db = request.app[DB]
    return web.json_response(
        {"tariffs": economics.tariffs(db, inv.sn), "csv": economics.price_range(db, f"csv:{inv.sn}"),
         "sources": economics.SOURCES}
    )


async def add_tariff(request: web.Request) -> web.Response:
    inv = economics_inverter(request)
    count_edit(require_user(request))
    try:
        tariff = economics.check_tariff(await read_json(request))
    except economics.Invalid as exc:
        raise ApiError(400, str(exc)) from None
    db = request.app[DB]
    if db.one("SELECT COUNT(*) AS n FROM tariffs WHERE sn = ?", inv.sn)["n"] >= MAX_TARIFFS:
        raise ApiError(400, "too_many_tariffs")
    economics.save_tariff(db, inv.sn, tariff)
    if tariff["source"].startswith("awattar-"):
        request.app[MARKET].wakeup.set()  # fetch the market prices now
    return web.json_response({"ok": True})


async def delete_tariff(request: web.Request) -> web.Response:
    inv = economics_inverter(request)
    cursor = request.app[DB].run("DELETE FROM tariffs WHERE id = ? AND sn = ?", int(request.match_info["tariff_id"]), inv.sn)
    if cursor.rowcount == 0:
        raise ApiError(404, "tariff_not_found")
    return web.json_response({"ok": True})


async def upload_prices(request: web.Request) -> web.Response:
    """Prices of a dynamic tariff as CSV (time;price in ct/kWh), e.g. from the supplier's bill."""
    inv = economics_inverter(request)
    count_edit(require_user(request))
    csv_text = (await read_json(request, UPLOAD_JSON)).get("csv")
    if not isinstance(csv_text, str):
        raise ApiError(400, "invalid_request")
    try:
        rows = await asyncio.get_running_loop().run_in_executor(None, economics.parse_csv, csv_text)
    except economics.Invalid as exc:
        raise ApiError(400, str(exc)) from None
    db = request.app[DB]
    try:
        economics.store_prices(db, f"csv:{inv.sn}", rows)
    except economics.Invalid as exc:
        raise ApiError(400, str(exc)) from None
    return web.json_response({"ok": True, "rows": len(rows), "csv": economics.price_range(db, f"csv:{inv.sn}")})


async def delete_prices(request: web.Request) -> web.Response:
    inv = economics_inverter(request)
    request.app[DB].run("DELETE FROM prices WHERE source = ?", f"csv:{inv.sn}")
    return web.json_response({"ok": True})


# -- public API (API key, read-only) ------------------------------------------


def require_key(request: web.Request, kind: str):
    """The API key from `Authorization: Bearer rect_...`; kind is "json" or "metrics"."""
    scheme, _, token = request.headers.get("Authorization", "").partition(" ")
    token = token.strip()
    db = request.app[DB]
    key = apikeys.lookup(db, token) if scheme.lower() == "bearer" and token.startswith(apikeys.PREFIX) else None
    if key is None:
        raise ApiError(401, "api_key_invalid")
    if key["disabled"]:
        raise ApiError(401, "api_key_disabled")
    if not access.allowed(db, "api", key):
        raise ApiError(403, "api_disabled")
    if not key[f"allow_{kind}"]:
        raise ApiError(403, "api_scope")
    limit = f"key:{key['id']}"
    if api_limiter.blocked(limit):
        raise ApiError(429, "too_many_requests")
    api_limiter.fail(limit)
    apikeys.touch(db, key)
    return key


def key_inverters(request: web.Request, key) -> list[Inverter]:
    hub = request.app[HUB]
    return [inv for inv in (hub.get(sn) for sn in apikeys.scope(request.app[DB], key)) if inv]


def key_inverter(request: web.Request, key) -> Inverter:
    sn = request.match_info["sn"]
    inv = request.app[HUB].get(sn) if sn in apikeys.scope(request.app[DB], key) else None
    if inv is None:
        raise ApiError(404, "inverter_not_found")
    return inv


async def v1_inverters(request: web.Request) -> web.Response:
    key = require_key(request, "json")
    hub = request.app[HUB]
    return web.json_response([hub.summary(inv) for inv in key_inverters(request, key)])


async def v1_live(request: web.Request) -> web.Response:
    inv = key_inverter(request, require_key(request, "json"))
    return web.json_response(request.app[HUB].snapshot(inv))


async def v1_day(request: web.Request) -> web.Response:
    inv = key_inverter(request, require_key(request, "json"))
    return web.json_response(day_data(request.app[DB], inv.sn, request.query.get("date", "")))


async def v1_month(request: web.Request) -> web.Response:
    inv = key_inverter(request, require_key(request, "json"))
    return web.json_response(month_data(request.app[DB], inv.sn, request.query.get("month", "")))


async def v1_metrics(request: web.Request) -> web.Response:
    key = require_key(request, "metrics")
    body = apikeys.prometheus(request.app[HUB], key_inverters(request, key))
    return web.Response(body=body.encode(), headers={"Content-Type": "text/plain; version=0.0.4; charset=utf-8"})


# -- admin ------------------------------------------------------------------


async def admin_users(request: web.Request) -> web.Response:
    require_admin(request)
    db = request.app[DB]
    links: dict[int, list[str]] = {}
    for row in db.q("SELECT user_id, sn FROM user_inverters ORDER BY sn"):
        links.setdefault(row["user_id"], []).append(row["sn"])
    keys: dict[int, list[dict]] = {}
    for key in apikeys.describe(db):
        keys.setdefault(key["user_id"], []).append(key)
    users = db.q(f"SELECT {USER_COLUMNS} FROM users u ORDER BY u.username COLLATE NOCASE")
    return web.json_response(
        [
            {
                "id": u["id"],
                "username": u["username"],
                "is_admin": bool(u["is_admin"]),
                "inverters": links.get(u["id"], []),
                **{f"{f}_enabled": bool(u[f"{f}_enabled"]) for f in access.FEATURES},
                "api_keys": keys.get(u["id"], []),
            }
            for u in users
        ]
    )


async def admin_create_user(request: web.Request) -> web.Response:
    require_admin(request)
    data = await read_json(request)
    username = check_username(text(data, "username"))
    password = check_new_password(data.get("password"))
    db = request.app[DB]
    if db.one("SELECT 1 FROM users WHERE username = ?", username):
        raise ApiError(409, "username_taken")
    db.run(
        "INSERT INTO users (username, password_hash, is_admin, created_at) VALUES (?, ?, ?, ?)",
        username, await hash_password(password), 1 if data.get("is_admin") is True else 0, int(time.time()),
    )
    return web.json_response({"ok": True})


async def admin_delete_user(request: web.Request) -> web.Response:
    admin = require_admin(request)
    user_id = int(request.match_info["user_id"])
    if user_id == admin["id"]:
        raise ApiError(400, "cannot_delete_self")
    request.app[DB].run("DELETE FROM users WHERE id = ?", user_id)
    return web.json_response({"ok": True})


async def admin_reset_password(request: web.Request) -> web.Response:
    require_admin(request)
    user_id = int(request.match_info["user_id"])
    password = check_new_password((await read_json(request)).get("password"))
    db = request.app[DB]
    if db.one("SELECT 1 FROM users WHERE id = ?", user_id) is None:
        raise ApiError(404, "user_not_found")
    db.run("UPDATE users SET password_hash = ? WHERE id = ?", await hash_password(password), user_id)
    db.run("DELETE FROM sessions WHERE user_id = ?", user_id)
    # A reset usually means the account was lost or taken over: its API keys are locked too.
    db.run("UPDATE api_keys SET disabled = 1 WHERE user_id = ?", user_id)
    return web.json_response({"ok": True})


async def admin_inverters(request: web.Request) -> web.Response:
    require_admin(request)
    db, hub = request.app[DB], request.app[HUB]
    users: dict[str, list[str]] = {}
    for row in db.q(
        "SELECT ui.sn, u.username FROM user_inverters ui JOIN users u ON u.id = ui.user_id ORDER BY u.username"
    ):
        users.setdefault(row["sn"], []).append(row["username"])
    out = []
    stored = [hub.get(row["sn"]) for row in db.q("SELECT sn FROM inverters ORDER BY name, sn")]
    # Unregistered ones are connected but not stored; assigning one registers it.
    waiting = sorted(hub.unregistered(), key=lambda i: (i.name or i.sn).lower())
    for inv in [*stored, *waiting]:
        out.append({
            **hub.summary(inv),
            "last_seen": int(inv.last_seen),
            "users": users.get(inv.sn, []),
            "history": history.state(hub, inv.sn) if inv.registered else None,
            "has_slaves": inv.has_slaves,
            "registered": inv.registered,
        })
    return web.json_response(out)


async def admin_pair_requests(request: web.Request) -> web.Response:
    require_admin(request)
    db, hub = request.app[DB], request.app[HUB]
    out = []
    for row in db.q(
        """SELECT p.user_id, u.username, p.sn, p.created_at FROM pair_requests p
             JOIN users u ON u.id = p.user_id ORDER BY p.created_at"""
    ):
        inv = hub.get(row["sn"])  # None after a restart until the inverter connects again
        connection = inv.connection if inv else None
        out.append({
            **dict(row),
            "name": inv.name if inv else "",
            "online": bool(inv and inv.online()),
            "first_seen": int(inv.first_seen) if inv else None,
            "peer": connection.peer if connection is not None else "",
            "owners": [r["username"] for r in db.q(
                "SELECT u.username FROM user_inverters ui JOIN users u ON u.id = ui.user_id WHERE ui.sn = ?", row["sn"]
            )],
        })
    return web.json_response(out)


async def admin_pair_request(request: web.Request) -> web.Response:
    """POST approves a pair request, DELETE rejects it."""
    require_admin(request)
    db = request.app[DB]
    user_id, sn = int(request.match_info["user_id"]), request.match_info["sn"]
    if db.one("SELECT 1 FROM pair_requests WHERE user_id = ? AND sn = ?", user_id, sn) is None:
        raise ApiError(404, "request_not_found")
    db.run("DELETE FROM pair_requests WHERE user_id = ? AND sn = ?", user_id, sn)
    if request.method == "POST":
        request.app[HUB].register(sn)  # from now on its values are stored
        db.run("INSERT OR IGNORE INTO user_inverters (user_id, sn) VALUES (?, ?)", user_id, sn)
    return web.json_response({"ok": True})


async def admin_history_import(request: web.Request) -> web.Response:
    require_admin(request)
    hub, sn = request.app[HUB], request.match_info["sn"]
    if hub.get(sn) is None:
        raise ApiError(404, "inverter_not_found")
    hub.register(sn)  # an import is only useful for a stored inverter
    history.request(hub, sn)
    return web.json_response(history.state(hub, sn))


async def admin_slave_history(request: web.Request) -> web.Response:
    """Adds the history of a slave, read by tools/slave_history.py, to its master."""
    require_admin(request)
    hub, sn = request.app[HUB], request.match_info["sn"]
    inv = hub.get(sn)
    if inv is None:
        raise ApiError(404, "inverter_not_found")
    try:
        slave, minutes, days = slave_history.parse(await read_json(request, UPLOAD_JSON))
    except slave_history.OutdatedFile:
        raise ApiError(400, "outdated_file") from None
    except slave_history.InvalidFile:
        raise ApiError(400, "invalid_file") from None
    if not inv.has_slaves:
        raise ApiError(400, "no_slaves")
    if slave == sn or (inv.slaves and slave not in inv.slaves):
        raise ApiError(400, "not_a_slave")
    hub.register(sn)
    result = await slave_history.merge(hub, sn, slave, minutes, days)
    return web.json_response({"slave": slave, **result})


async def admin_link(request: web.Request) -> web.Response:
    require_admin(request)
    data = await read_json(request)
    user_id, sn = data.get("user_id"), text(data, "sn")
    db = request.app[DB]
    if not isinstance(user_id, int) or db.one("SELECT 1 FROM users WHERE id = ?", user_id) is None:
        raise ApiError(404, "user_not_found")
    if request.app[HUB].get(sn) is None:
        raise ApiError(404, "inverter_not_found")
    request.app[HUB].register(sn)
    db.run("INSERT OR IGNORE INTO user_inverters (user_id, sn) VALUES (?, ?)", user_id, sn)
    return web.json_response({"ok": True})


async def admin_get_legal(request: web.Request) -> web.Response:
    require_admin(request)
    db = request.app[DB]
    return web.json_response(
        {f"{kind}_{field}": db.setting(f"legal.{kind}.{field}") for kind in LEGAL_KINDS for field in ("url", "html")}
    )


async def admin_set_legal(request: web.Request) -> web.Response:
    require_admin(request)
    data = await read_json(request)
    db = request.app[DB]
    values = {}
    for kind in LEGAL_KINDS:
        url, html = text(data, f"{kind}_url"), text(data, f"{kind}_html")
        if url and not URL_RE.match(url):
            raise ApiError(400, "invalid_url")
        if len(html) > MAX_LEGAL_HTML:
            raise ApiError(400, "legal_too_long")
        values[f"legal.{kind}.url"] = url
        values[f"legal.{kind}.html"] = htmlclean.clean(html)
    for key, value in values.items():
        db.set_setting(key, value)
    return web.json_response({"ok": True, "legal": legal_links(db)})


def admin_get_mode(feature: str):
    async def handler(request: web.Request) -> web.Response:
        require_admin(request)
        return web.json_response({"mode": access.mode(request.app[DB], feature)})

    return handler


def admin_set_mode(feature: str):
    async def handler(request: web.Request) -> web.Response:
        require_admin(request)
        mode = text(await read_json(request), "mode")
        if mode not in access.MODES:
            raise ApiError(400, "invalid_request")
        request.app[DB].set_setting(f"{feature}.mode", mode)
        if feature == "forecast":
            request.app[WEATHER].poke()
        return web.json_response({"ok": True, "mode": mode})

    return handler


def admin_user_access(feature: str):
    """Grants or revokes a feature for one user (mode "selected")."""

    async def handler(request: web.Request) -> web.Response:
        require_admin(request)
        enabled = (await read_json(request)).get("enabled") is True
        cursor = request.app[DB].run(  # feature is one of access.FEATURES, never user input
            f"UPDATE users SET {feature}_enabled = ? WHERE id = ?", int(enabled), int(request.match_info["user_id"])
        )
        if cursor.rowcount == 0:
            raise ApiError(404, "user_not_found")
        return web.json_response({"ok": True})

    return handler


async def admin_get_ntfy(request: web.Request) -> web.Response:
    require_admin(request)
    return web.json_response({"url": request.app[DB].setting("notify.ntfy_url")})


async def admin_set_ntfy(request: web.Request) -> web.Response:
    require_admin(request)
    url = text(await read_json(request), "url").rstrip("/")
    if url and not (URL_RE.match(url) and url.startswith("https://")):
        raise ApiError(400, "ntfy_url_invalid")
    request.app[DB].set_setting("notify.ntfy_url", url)
    return web.json_response({"ok": True, "url": url})


OPEN_METEO_KEY_RE = re.compile(r"[A-Za-z0-9_-]{8,128}")


def open_meteo_state(db) -> dict:
    """Never the key itself: only whether one is set and where."""
    source = "env" if config.OPEN_METEO_KEY else ("admin" if db.setting(plant.KEY_SETTING) else "")
    return {"key_set": bool(source), "source": source}


async def admin_get_open_meteo(request: web.Request) -> web.Response:
    require_admin(request)
    return web.json_response(open_meteo_state(request.app[DB]))


async def admin_set_open_meteo(request: web.Request) -> web.Response:
    require_admin(request)
    key = text(await read_json(request), "key").strip()
    if key and not OPEN_METEO_KEY_RE.fullmatch(key):
        raise ApiError(400, "open_meteo_key_invalid")
    db = request.app[DB]
    db.set_setting(plant.KEY_SETTING, key)  # empty removes it
    return web.json_response({"ok": True, **open_meteo_state(db)})


async def admin_get_brand(request: web.Request) -> web.Response:
    require_admin(request)
    s = brand.settings(request.app[DB])
    return web.json_response({**s, "defaults": brand.DEFAULTS, "default_name": brand.DEFAULT_NAME})


async def admin_set_brand(request: web.Request) -> web.Response:
    require_admin(request)
    data = await read_json(request)
    try:
        name = brand.check_text(data.get("name", ""), brand.MAX_NAME_LEN, "brand_name_invalid") or brand.DEFAULT_NAME
        footer = brand.check_text(data.get("footer", ""), brand.MAX_FOOTER_LEN, "brand_footer_invalid")
        colors = brand.check_colors(data.get("colors", {}))
    except brand.Invalid as exc:
        raise ApiError(400, str(exc)) from None
    db = request.app[DB]
    brand.save(db, name, footer, colors)
    return web.json_response({"ok": True, "brand": brand_info(db)})


async def admin_brand_logo(request: web.Request) -> web.Response:
    require_admin(request)
    data = await read_json(request, UPLOAD_JSON)
    db = request.app[DB]
    try:
        raw = brand.decode_image(data.get("image"))
        accent, card = brand.logo_colors(brand.settings(db))
        async with _hash_slots:  # image work is heavy; share the limit with password hashing
            await asyncio.get_running_loop().run_in_executor(None, brand.process_logo, raw, accent, card)
        brand.bump(db)
    except brand.Invalid as exc:
        raise ApiError(400, str(exc)) from None
    return web.json_response({"ok": True, "brand": brand_info(db)})


async def admin_delete_brand_logo(request: web.Request) -> web.Response:
    require_admin(request)
    db = request.app[DB]
    brand.delete_logo(db)
    return web.json_response({"ok": True, "brand": brand_info(db)})


async def admin_lock_key(request: web.Request) -> web.Response:
    require_admin(request)
    disabled = (await read_json(request)).get("disabled") is True
    if not apikeys.set_disabled(request.app[DB], key_id(request), disabled):
        raise ApiError(404, "api_key_not_found")
    return web.json_response({"ok": True})


async def admin_delete_key(request: web.Request) -> web.Response:
    require_admin(request)
    if not apikeys.delete(request.app[DB], key_id(request)):
        raise ApiError(404, "api_key_not_found")
    return web.json_response({"ok": True})


async def admin_unlink(request: web.Request) -> web.Response:
    require_admin(request)
    request.app[DB].run(
        "DELETE FROM user_inverters WHERE user_id = ? AND sn = ?",
        int(request.match_info["user_id"]), request.match_info["sn"],
    )
    return web.json_response({"ok": True})


# -- forecast, battery, monitoring, reports ---------------------------------------


def feature_inverter(request: web.Request, feature: str) -> Inverter:
    """The system of the URL, for users with the feature."""
    user = require_user(request)
    if not access.allowed(request.app[DB], feature, user):
        raise ApiError(403, f"{feature}_disabled")
    return inverter_for(request, user)


async def get_plant(request: web.Request) -> web.Response:
    inv = feature_inverter(request, "forecast")
    return web.json_response({"setup": plant.get_setup(request.app[DB], inv.sn), "max_arrays": plant.MAX_ARRAYS,
                              "default_loss": plant.DEFAULT_LOSS})


async def set_plant(request: web.Request) -> web.Response:
    """Everyone who sees a system may edit its location and arrays, like its prices."""
    inv = feature_inverter(request, "forecast")
    count_edit(require_user(request))
    try:
        setup = plant.check_setup(await read_json(request))
    except plant.InvalidSetup as exc:
        raise ApiError(400, exc.code) from None
    plant.save_setup(request.app[DB], inv.sn, setup)
    request.app[WEATHER].poke()
    return web.json_response({"ok": True})


async def delete_plant(request: web.Request) -> web.Response:
    inv = feature_inverter(request, "forecast")
    plant.delete_setup(request.app[DB], inv.sn)
    return web.json_response({"ok": True})


async def forecast_view(request: web.Request) -> web.Response:
    inv = feature_inverter(request, "forecast")
    return web.json_response(insights.forecast_view(request.app[DB], inv.sn))


async def target_view(request: web.Request) -> web.Response:
    inv = feature_inverter(request, "forecast")
    year = request.query.get("year", "")
    year = int(year) if re.fullmatch(r"20\d\d", year) else datetime.now(config.TZ).year
    return web.json_response(insights.target_view(request.app[DB], inv.sn, year))


async def battery_view(request: web.Request) -> web.Response:
    inv = feature_inverter(request, "battery")
    return web.json_response(insights.battery_view(request.app[DB], inv.sn, inv))


async def monitoring_view(request: web.Request) -> web.Response:
    inv = feature_inverter(request, "monitoring")
    return web.json_response(await in_worker(request, require_user(request), insights.monitoring_view, inv.sn))


async def report_view(request: web.Request) -> web.Response:
    inv = feature_inverter(request, "reports")
    period = request.query.get("period", "")
    if not PERIOD_RE.match(period):
        period = datetime.now(config.TZ).strftime("%Y-%m")
    data = await in_worker(request, require_user(request), insights.report, inv.sn, period)
    data["name"] = inv.name or inv.sn
    return web.json_response(data)


# -- app --------------------------------------------------------------------


def make_app(
    db: Database, hub: Hub, notifier: notify.Notifier | None = None, market: economics.MarketPrices | None = None,
    weather: plant.Weather | None = None,
) -> web.Application:
    # 4 MiB: room for a year of 15-minute prices (CSV) and a logo upload; other requests are small.
    app = web.Application(middlewares=[middleware], client_max_size=4 * 1024 * 1024)
    app[DB] = db
    app[HUB] = hub
    app[NOTIFIER] = notifier or notify.Notifier(db, hub)
    app[MARKET] = market or economics.MarketPrices(db)
    app[WEATHER] = weather or plant.Weather(db)
    r = app.router
    r.add_get("/", index)
    r.add_get("/health", health)
    r.add_get("/sw.js", versioned("sw.js", "text/javascript"))
    r.add_get("/manifest.webmanifest", manifest)
    r.add_get("/brand.css", brand_css)
    r.add_get("/brand/{name}", brand_file)
    r.add_static("/assets", STATIC_DIR / "assets")
    r.add_get("/legal/{kind}", legal_page)

    r.add_get("/api/config", get_config)
    r.add_post("/api/login", login)
    r.add_post("/api/register", register)
    r.add_post("/api/logout", logout)
    r.add_get("/api/me", me)
    r.add_post("/api/me/password", change_password)
    r.add_post("/api/pair", pair)
    r.add_get("/api/admin/pair-requests", admin_pair_requests)
    r.add_post(r"/api/admin/pair-requests/{user_id:\d{1,12}}/{sn}", admin_pair_request)
    r.add_delete(r"/api/admin/pair-requests/{user_id:\d{1,12}}/{sn}", admin_pair_request)
    r.add_delete("/api/pair/{sn}", unpair)

    r.add_get("/api/inverters/{sn}/live", live)
    r.add_get("/api/inverters/{sn}/stream", stream)
    r.add_get("/api/inverters/{sn}/details", details)
    r.add_get("/api/inverters/{sn}/day", day_history)
    r.add_get("/api/inverters/{sn}/month", month_history)
    r.add_get("/api/inverters/{sn}/months", months_history)
    r.add_get("/api/inverters/{sn}/users", shared_users)
    r.add_post("/api/inverters/{sn}/share", share)
    r.add_get("/api/export", export_data)
    r.add_get("/api/inverters/{sn}/economics", economics_report)
    r.add_get("/api/inverters/{sn}/tariffs", list_tariffs)
    r.add_post("/api/inverters/{sn}/tariffs", add_tariff)
    r.add_delete(r"/api/inverters/{sn}/tariffs/{tariff_id:\d{1,12}}", delete_tariff)
    r.add_post("/api/inverters/{sn}/prices", upload_prices)
    r.add_get("/api/inverters/{sn}/plant", get_plant)
    r.add_post("/api/inverters/{sn}/plant", set_plant)
    r.add_delete("/api/inverters/{sn}/plant", delete_plant)
    r.add_get("/api/inverters/{sn}/forecast", forecast_view)
    r.add_get("/api/inverters/{sn}/target", target_view)
    r.add_get("/api/inverters/{sn}/battery", battery_view)
    r.add_get("/api/inverters/{sn}/monitoring", monitoring_view)
    r.add_get("/api/inverters/{sn}/report", report_view)
    r.add_delete("/api/inverters/{sn}/prices", delete_prices)

    r.add_get("/api/keys", list_keys)
    r.add_post("/api/keys", create_key)
    r.add_post(r"/api/keys/{key_id:\d{1,12}}", lock_key)
    r.add_delete(r"/api/keys/{key_id:\d{1,12}}", delete_key)

    r.add_get("/api/notify", get_notify)
    r.add_post("/api/notify", set_notify)
    r.add_post("/api/notify/subscribe", push_subscribe)
    r.add_post("/api/notify/unsubscribe", push_unsubscribe)
    r.add_post("/api/notify/test", notify_test)

    r.add_get("/api/v1/inverters", v1_inverters)
    r.add_get("/api/v1/inverters/{sn}/live", v1_live)
    r.add_get("/api/v1/inverters/{sn}/day", v1_day)
    r.add_get("/api/v1/inverters/{sn}/month", v1_month)
    r.add_get("/api/v1/metrics", v1_metrics)

    r.add_get("/api/admin/users", admin_users)
    r.add_post("/api/admin/users", admin_create_user)
    r.add_delete(r"/api/admin/users/{user_id:\d{1,12}}", admin_delete_user)
    r.add_post(r"/api/admin/users/{user_id:\d{1,12}}/password", admin_reset_password)
    r.add_get("/api/admin/inverters", admin_inverters)
    r.add_post("/api/admin/inverters/{sn}/history", admin_history_import)
    r.add_post("/api/admin/inverters/{sn}/slave-history", admin_slave_history)
    r.add_post("/api/admin/links", admin_link)
    r.add_delete(r"/api/admin/links/{user_id:\d{1,12}}/{sn}", admin_unlink)
    r.add_get("/api/admin/legal", admin_get_legal)
    r.add_post("/api/admin/legal", admin_set_legal)
    r.add_get("/api/admin/brand", admin_get_brand)
    r.add_post("/api/admin/brand", admin_set_brand)
    r.add_post("/api/admin/brand/logo", admin_brand_logo)
    r.add_delete("/api/admin/brand/logo", admin_delete_brand_logo)
    r.add_get("/api/admin/ntfy", admin_get_ntfy)
    r.add_post("/api/admin/ntfy", admin_set_ntfy)
    r.add_get("/api/admin/open-meteo", admin_get_open_meteo)
    r.add_post("/api/admin/open-meteo", admin_set_open_meteo)
    for feature in access.FEATURES:
        r.add_get(f"/api/admin/{feature}", admin_get_mode(feature))
        r.add_post(f"/api/admin/{feature}", admin_set_mode(feature))
        r.add_post(rf"/api/admin/users/{{user_id:\d{{1,12}}}}/{feature}", admin_user_access(feature))
    r.add_post(r"/api/admin/keys/{key_id:\d{1,12}}", admin_lock_key)
    r.add_delete(r"/api/admin/keys/{key_id:\d{1,12}}", admin_delete_key)
    return app
