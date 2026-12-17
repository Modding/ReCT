"""Web interface and JSON API on WEB_PORT.

Login, live view (Server-Sent Events), history, pairing and the admin pages,
plus the static web app. Meant to run behind a TLS-terminating reverse proxy.
"""

import asyncio
import hashlib
import json
import logging
import mimetypes
import re
import time
from datetime import date, datetime
from pathlib import Path

from aiohttp import web

from . import auth, config
from .db import Database
from .live import BUCKET_S, DAILY_FIELDS, SAMPLE_FIELDS, SN_RE, Hub, Inverter, day_bounds

log = logging.getLogger("rect.web")

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"
COOKIE = "rect_session"
SESSION_TTL_S = 30 * 86400
KEEPALIVE_S = 20  # below the 100 s idle timeout of Cloudflare
USERNAME_RE = re.compile(r"^[A-Za-z0-9_.@-]{3,64}$")
MONTH_RE = re.compile(r"^\d{4}-\d{2}$")
LEGAL_KINDS = ("imprint", "privacy")
MAX_LEGAL_HTML = 50_000
URL_RE = re.compile(r"^https?://[^\s<>\"']{3,500}$")
MIN_PASSWORD_LEN = 8
MAX_PASSWORD_LEN = 256
CSP = (
    "default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; "
    "connect-src 'self'; manifest-src 'self'; worker-src 'self'; "
    "frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
)

DB = web.AppKey("db", Database)
HUB = web.AppKey("hub", Hub)

login_limiter = auth.Limiter(max_failures=5, window_s=300)
pair_limiter = auth.Limiter(max_failures=5, window_s=900)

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
    if not response.prepared:
        headers = response.headers
        headers.setdefault("X-Content-Type-Options", "nosniff")
        headers.setdefault("Referrer-Policy", "same-origin")
        headers.setdefault("X-Frame-Options", "DENY")
        headers.setdefault("Content-Security-Policy", CSP)
        headers.setdefault("Cache-Control", "no-store" if is_api else "no-cache")
    return response


# -- helpers ----------------------------------------------------------------


async def read_json(request: web.Request) -> dict:
    try:
        data = await request.json()
    except ValueError:
        raise ApiError(400, "invalid_request") from None
    if not isinstance(data, dict):
        raise ApiError(400, "invalid_request")
    return data


def text(data: dict, key: str) -> str:
    value = data.get(key, "")
    return value.strip() if isinstance(value, str) else ""


# Each scrypt run needs 128 MiB; never run more than two at once.
_hash_slots = asyncio.Semaphore(2)


async def hash_password(password: str) -> str:
    async with _hash_slots:
        return await asyncio.get_running_loop().run_in_executor(None, auth.hash_password, password)


async def verify_password(password: str, stored: str) -> bool:
    async with _hash_slots:
        return await asyncio.get_running_loop().run_in_executor(None, auth.verify_password, password, stored)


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
        """SELECT u.id, u.username, u.is_admin FROM sessions s JOIN users u ON u.id = s.user_id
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


async def manifest(request: web.Request) -> web.FileResponse:
    return web.FileResponse(STATIC_DIR / "manifest.webmanifest")


# -- account ----------------------------------------------------------------


def get_setting(db: Database, key: str) -> str:
    row = db.one("SELECT value FROM settings WHERE key = ?", key)
    return row["value"] if row else ""


def legal_links(db: Database) -> dict:
    """Where the footer links point: an external URL, the built-in page, or nowhere."""
    links = {}
    for kind in LEGAL_KINDS:
        url = get_setting(db, f"legal.{kind}.url")
        if url:
            links[kind] = url
        elif get_setting(db, f"legal.{kind}.html"):
            links[kind] = f"/legal/{kind}"
    return links


async def get_config(request: web.Request) -> web.Response:
    return web.json_response(
        {"allow_registration": config.ALLOW_REGISTRATION, "legal": legal_links(request.app[DB])}
    )


async def legal_page(request: web.Request) -> web.Response:
    """Imprint or privacy policy as entered by the admin. Public: required without login.
    The HTML comes from the admin; the CSP blocks scripts and inline styles in it."""
    kind = request.match_info["kind"]
    content = get_setting(request.app[DB], f"legal.{kind}.html") if kind in LEGAL_KINDS else ""
    if not content:
        raise web.HTTPNotFound()
    page = (
        "<!DOCTYPE html>\n<html>\n<head>\n<meta charset=\"utf-8\">\n"
        "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">\n"
        "<meta name=\"robots\" content=\"noindex\">\n<title>ReCT</title>\n"
        f"<link rel=\"stylesheet\" href=\"/assets/style.css?v={VERSION}\">\n"
        f"</head>\n<body>\n<main class=\"content\"><article class=\"card legal\">\n{content}\n"
        "</article></main>\n</body>\n</html>\n"
    )
    return web.Response(text=page, content_type="text/html")


async def login(request: web.Request) -> web.Response:
    data = await read_json(request)
    username = text(data, "username")
    password = data.get("password") if isinstance(data.get("password"), str) else ""
    key = username.lower()
    if login_limiter.blocked(key):
        raise ApiError(429, "too_many_attempts")
    row = request.app[DB].one("SELECT id, password_hash FROM users WHERE username = ?", username)
    valid = await verify_password(password, row["password_hash"] if row else auth.DUMMY_HASH)
    if row is None or not valid:
        login_limiter.fail(key)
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
    data = await read_json(request)
    username = check_username(text(data, "username"))
    password = check_new_password(data.get("password"))
    db = request.app[DB]
    if db.one("SELECT 1 FROM users WHERE username = ?", username):
        raise ApiError(409, "username_taken")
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
    return web.json_response(
        {"id": user["id"], "username": user["username"], "is_admin": bool(user["is_admin"]), "inverters": inverters}
    )


async def change_password(request: web.Request) -> web.Response:
    user = require_user(request)
    data = await read_json(request)
    current = data.get("current") if isinstance(data.get("current"), str) else ""
    new = check_new_password(data.get("new"))
    db = request.app[DB]
    row = db.one("SELECT password_hash FROM users WHERE id = ?", user["id"])
    if not await verify_password(current, row["password_hash"]):
        raise ApiError(400, "wrong_current_password")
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
    linked = db.one("SELECT 1 FROM user_inverters WHERE user_id = ? AND sn = ?", user["id"], inv.sn)
    # Self-pairing only claims an inverter without owner. Spoofed serials cannot take over an owned one.
    if not linked and db.one("SELECT 1 FROM user_inverters WHERE sn = ?", inv.sn):
        raise ApiError(409, "inverter_owned")
    db.run("INSERT OR IGNORE INTO user_inverters (user_id, sn) VALUES (?, ?)", user["id"], inv.sn)
    return web.json_response({"ok": True, "sn": inv.sn})


async def unpair(request: web.Request) -> web.Response:
    user = require_user(request)
    request.app[DB].run("DELETE FROM user_inverters WHERE user_id = ? AND sn = ?", user["id"], request.match_info["sn"])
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
    inv = inverter_for(request, require_user(request))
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


async def stream(request: web.Request) -> web.StreamResponse:
    inv = inverter_for(request, require_user(request))
    hub = request.app[HUB]
    response = web.StreamResponse(
        headers={
            "Content-Type": "text/event-stream",
            "Cache-Control": "no-cache, no-transform",
            "X-Accel-Buffering": "no",
        }
    )
    await response.prepare(request)
    queue = inv.subscribe()
    try:
        snapshot = hub.snapshot(inv)
        while True:
            await response.write(f"data: {json.dumps(snapshot)}\n\n".encode())
            while True:
                try:
                    snapshot = await asyncio.wait_for(queue.get(), KEEPALIVE_S)
                    break
                except asyncio.TimeoutError:
                    await response.write(b": ping\n\n")
    except (ConnectionResetError, ConnectionError):
        pass
    finally:
        inv.unsubscribe(queue)
    return response


async def details(request: web.Request) -> web.Response:
    inv = inverter_for(request, require_user(request))
    return web.json_response(request.app[HUB].details(inv))


async def day_history(request: web.Request) -> web.Response:
    inv = inverter_for(request, require_user(request))
    try:
        day = date.fromisoformat(request.query.get("date", ""))
    except ValueError:
        day = datetime.now(config.TZ).date()
    start, end = day_bounds(day)
    rows = request.app[DB].q(
        f"SELECT ts, {', '.join(SAMPLE_FIELDS)} FROM samples WHERE sn = ? AND ts >= ? AND ts < ? ORDER BY ts",
        inv.sn, start, end,
    )
    return web.json_response(
        {
            "date": day.isoformat(),
            "start": start,
            "end": end,
            "bucket_s": BUCKET_S,
            "fields": ["ts", *SAMPLE_FIELDS],
            "rows": [list(r) for r in rows],
        }
    )


async def month_history(request: web.Request) -> web.Response:
    inv = inverter_for(request, require_user(request))
    month = request.query.get("month", "")
    if not MONTH_RE.match(month):
        month = datetime.now(config.TZ).strftime("%Y-%m")
    rows = request.app[DB].q(
        f"SELECT day, {', '.join(DAILY_FIELDS)} FROM daily WHERE sn = ? AND day LIKE ? ORDER BY day",
        inv.sn, f"{month}-%",
    )
    return web.json_response({"month": month, "fields": ["day", *DAILY_FIELDS], "rows": [list(r) for r in rows]})


# -- admin ------------------------------------------------------------------


async def admin_users(request: web.Request) -> web.Response:
    require_admin(request)
    db = request.app[DB]
    links: dict[int, list[str]] = {}
    for row in db.q("SELECT user_id, sn FROM user_inverters ORDER BY sn"):
        links.setdefault(row["user_id"], []).append(row["sn"])
    users = db.q("SELECT id, username, is_admin FROM users ORDER BY username COLLATE NOCASE")
    return web.json_response(
        [
            {"id": u["id"], "username": u["username"], "is_admin": bool(u["is_admin"]), "inverters": links.get(u["id"], [])}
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
    for row in db.q("SELECT sn FROM inverters ORDER BY name, sn"):
        inv = hub.get(row["sn"])
        out.append({**hub.summary(inv), "last_seen": int(inv.last_seen), "users": users.get(inv.sn, [])})
    return web.json_response(out)


async def admin_link(request: web.Request) -> web.Response:
    require_admin(request)
    data = await read_json(request)
    user_id, sn = data.get("user_id"), text(data, "sn")
    db = request.app[DB]
    if not isinstance(user_id, int) or db.one("SELECT 1 FROM users WHERE id = ?", user_id) is None:
        raise ApiError(404, "user_not_found")
    if request.app[HUB].get(sn) is None:
        raise ApiError(404, "inverter_not_found")
    db.run("INSERT OR IGNORE INTO user_inverters (user_id, sn) VALUES (?, ?)", user_id, sn)
    return web.json_response({"ok": True})


async def admin_get_legal(request: web.Request) -> web.Response:
    require_admin(request)
    db = request.app[DB]
    return web.json_response(
        {f"{kind}_{field}": get_setting(db, f"legal.{kind}.{field}") for kind in LEGAL_KINDS for field in ("url", "html")}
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
        values[f"legal.{kind}.html"] = html
    for key, value in values.items():
        if value:
            db.run("INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value", key, value)
        else:
            db.run("DELETE FROM settings WHERE key = ?", key)
    return web.json_response({"ok": True, "legal": legal_links(db)})


async def admin_unlink(request: web.Request) -> web.Response:
    require_admin(request)
    request.app[DB].run(
        "DELETE FROM user_inverters WHERE user_id = ? AND sn = ?",
        int(request.match_info["user_id"]), request.match_info["sn"],
    )
    return web.json_response({"ok": True})


# -- app --------------------------------------------------------------------


def make_app(db: Database, hub: Hub) -> web.Application:
    app = web.Application(middlewares=[middleware], client_max_size=256 * 1024)
    app[DB] = db
    app[HUB] = hub
    r = app.router
    r.add_get("/", versioned("index.html", "text/html"))
    r.add_get("/sw.js", versioned("sw.js", "text/javascript"))
    r.add_get("/manifest.webmanifest", manifest)
    r.add_static("/assets", STATIC_DIR / "assets")
    r.add_get("/legal/{kind}", legal_page)

    r.add_get("/api/config", get_config)
    r.add_post("/api/login", login)
    r.add_post("/api/register", register)
    r.add_post("/api/logout", logout)
    r.add_get("/api/me", me)
    r.add_post("/api/me/password", change_password)
    r.add_post("/api/pair", pair)
    r.add_delete("/api/pair/{sn}", unpair)

    r.add_get("/api/inverters/{sn}/live", live)
    r.add_get("/api/inverters/{sn}/stream", stream)
    r.add_get("/api/inverters/{sn}/details", details)
    r.add_get("/api/inverters/{sn}/day", day_history)
    r.add_get("/api/inverters/{sn}/month", month_history)
    r.add_get("/api/inverters/{sn}/users", shared_users)
    r.add_post("/api/inverters/{sn}/share", share)

    r.add_get("/api/admin/users", admin_users)
    r.add_post("/api/admin/users", admin_create_user)
    r.add_delete(r"/api/admin/users/{user_id:\d+}", admin_delete_user)
    r.add_post(r"/api/admin/users/{user_id:\d+}/password", admin_reset_password)
    r.add_get("/api/admin/inverters", admin_inverters)
    r.add_post("/api/admin/links", admin_link)
    r.add_delete(r"/api/admin/links/{user_id:\d+}/{sn}", admin_unlink)
    r.add_get("/api/admin/legal", admin_get_legal)
    r.add_post("/api/admin/legal", admin_set_legal)
    return app
