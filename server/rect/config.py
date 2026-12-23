"""Settings from environment variables (see .env.example)."""

import os
from pathlib import Path
from zoneinfo import ZoneInfo


def _bool(name: str, default: bool) -> bool:
    return os.environ.get(name, str(default)).strip().lower() in ("1", "true", "yes", "on")


DATA_DIR = Path(os.environ.get("DATA_DIR", "/data"))
OLD_DATA_DIR = Path("/old-data")  # the Docker volume used before ./data (docker-compose.yml)
INGEST_PORT = 8899
WEB_PORT = 8021

TZ = ZoneInfo(os.environ.get("TZ", "Europe/Berlin"))
RETENTION_DAYS = int(os.environ.get("RETENTION_DAYS", "365"))
BACKUP_KEEP = int(os.environ.get("BACKUP_KEEP", "3"))  # daily backups kept (backup.py); 0 turns them off

ADMIN_USERNAME = os.environ.get("ADMIN_USERNAME", "admin").strip()
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "")
ALLOW_REGISTRATION = _bool("ALLOW_REGISTRATION", False)
COOKIE_SECURE = _bool("COOKIE_SECURE", True)
# Header with the client's address, set by the reverse proxy (e.g. CF-Connecting-IP behind
# Cloudflare, X-Forwarded-For behind HAProxy). Empty: the TCP peer. Only set it if the web
# port is reachable through that proxy alone, else clients can fake their address.
CLIENT_IP_HEADER = os.environ.get("CLIENT_IP_HEADER", "").strip()
# Contact sent to the push services with every Web Push message (VAPID "sub"):
# mailto:you@example.org or https://your-host (no path). See notify.push_contact().
PUSH_CONTACT = os.environ.get("PUSH_CONTACT", "").strip()
# Weather services of the forecast feature (plant.py). Open-Meteo is free for non-commercial use;
# commercial operators set their customer URL and key: https://customer-api.open-meteo.com/v1/forecast
OPEN_METEO_URL = os.environ.get("OPEN_METEO_URL", "").strip()  # empty: chosen by plant.open_meteo
OPEN_METEO_KEY = os.environ.get("OPEN_METEO_KEY", "").strip()
PVGIS_URL = os.environ.get("PVGIS_URL", "https://re.jrc.ec.europa.eu/api/v5_3/PVcalc").strip()
