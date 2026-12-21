"""Features the admin switches for the instance: off, on for all users, or only for users
the admin enables one by one (column users.<feature>_enabled)."""

from .db import Database

MODES = ("off", "all", "selected")
FEATURES = ("api", "export", "notify", "economics", "forecast", "battery", "monitoring", "reports")


def mode(db: Database, feature: str) -> str:
    value = db.setting(f"{feature}.mode")
    return value if value in MODES else "off"


def allowed(db: Database, feature: str, user) -> bool:
    """Whether the user may use the feature; `user` needs the column <feature>_enabled."""
    current = mode(db, feature)
    return current == "all" or (current == "selected" and bool(user[f"{feature}_enabled"]))
