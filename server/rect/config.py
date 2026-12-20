"""Settings from environment variables (see .env.example)."""

import os
from pathlib import Path
from zoneinfo import ZoneInfo


def _bool(name: str, default: bool) -> bool:
    return os.environ.get(name, str(default)).strip().lower() in ("1", "true", "yes", "on")


DATA_DIR = Path(os.environ.get("DATA_DIR", "/data"))
INGEST_PORT = 8899
WEB_PORT = 8021

TZ = ZoneInfo(os.environ.get("TZ", "Europe/Berlin"))
RETENTION_DAYS = int(os.environ.get("RETENTION_DAYS", "365"))

ADMIN_USERNAME = os.environ.get("ADMIN_USERNAME", "admin").strip()
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "")
ALLOW_REGISTRATION = _bool("ALLOW_REGISTRATION", False)
COOKIE_SECURE = _bool("COOKIE_SECURE", True)
# Contact sent to the push services with every Web Push message (VAPID "sub"):
# mailto:you@example.org or https://your-host (no path). See notify.push_contact().
PUSH_CONTACT = os.environ.get("PUSH_CONTACT", "").strip()
