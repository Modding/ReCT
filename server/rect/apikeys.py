"""API keys for the read-only public API (/api/v1) and the Prometheus endpoint.

The admin sets the mode: off, on for all users, or only for users the admin selects.
A key belongs to one user and sees all inverters of that user ("all", which includes
inverters shared later) or a fixed selection. Either way it never sees more than its
user: an inverter that is unlinked from the user drops out of every key of that user.
"""

import secrets
import sqlite3
import time

from . import auth
from .db import Database
from .live import DAILY_FIELDS, Hub, Inverter

PREFIX = "rect_"
MODES = ("off", "all", "selected")
MAX_KEYS_PER_USER = 20
MAX_NAME_LEN = 64
TOUCH_INTERVAL_S = 60  # last_used_at is updated at most once a minute


def mode(db: Database) -> str:
    value = db.setting("api.mode")
    return value if value in MODES else "off"


def allowed(db: Database, user) -> bool:
    """Whether the user may use the API; `user` needs the column api_enabled."""
    current = mode(db)
    return current == "all" or (current == "selected" and bool(user["api_enabled"]))


def create(db: Database, user_id: int, name: str, sns: list[str] | None, allow_json: bool, allow_metrics: bool) -> str:
    """Creates a key and returns it. It is shown once; only its hash is stored."""
    token = PREFIX + secrets.token_urlsafe(32)
    cursor = db.run(
        """INSERT INTO api_keys (user_id, name, token_hash, prefix, all_inverters, allow_json, allow_metrics, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
        user_id, name, auth.token_hash(token), token[: len(PREFIX) + 4],
        1 if sns is None else 0, int(allow_json), int(allow_metrics), int(time.time()),
    )
    for sn in sns or []:
        db.run("INSERT OR IGNORE INTO api_key_inverters (key_id, sn) VALUES (?, ?)", cursor.lastrowid, sn)
    return token


def count(db: Database, user_id: int) -> int:
    return db.one("SELECT COUNT(*) AS n FROM api_keys WHERE user_id = ?", user_id)["n"]


def describe(db: Database, user_id: int | None = None) -> list[dict]:
    """Keys of one user, or of all users for the admin (user_id None)."""
    where, args = ("WHERE user_id = ?", (user_id,)) if user_id is not None else ("", ())
    selected: dict[int, list[str]] = {}
    for row in db.q("SELECT key_id, sn FROM api_key_inverters ORDER BY sn"):
        selected.setdefault(row["key_id"], []).append(row["sn"])
    return [
        {
            "id": k["id"],
            "user_id": k["user_id"],
            "name": k["name"],
            "prefix": k["prefix"],
            "inverters": "all" if k["all_inverters"] else selected.get(k["id"], []),
            "json": bool(k["allow_json"]),
            "metrics": bool(k["allow_metrics"]),
            "disabled": bool(k["disabled"]),
            "created_at": k["created_at"],
            "last_used_at": k["last_used_at"],
        }
        for k in db.q(f"SELECT * FROM api_keys {where} ORDER BY created_at, id", *args)
    ]


def lookup(db: Database, token: str) -> sqlite3.Row | None:
    return db.one(
        "SELECT k.*, u.api_enabled FROM api_keys k JOIN users u ON u.id = k.user_id WHERE k.token_hash = ?",
        auth.token_hash(token),
    )


def touch(db: Database, key: sqlite3.Row) -> None:
    now = int(time.time())
    if (key["last_used_at"] or 0) < now - TOUCH_INTERVAL_S:
        db.run("UPDATE api_keys SET last_used_at = ? WHERE id = ?", now, key["id"])


def scope(db: Database, key: sqlite3.Row) -> list[str]:
    """Serial numbers the key may read: never more than its user can see."""
    if key["all_inverters"]:
        rows = db.q("SELECT sn FROM user_inverters WHERE user_id = ? ORDER BY sn", key["user_id"])
    else:
        rows = db.q(
            """SELECT ki.sn FROM api_key_inverters ki
               JOIN user_inverters ui ON ui.sn = ki.sn AND ui.user_id = ?
               WHERE ki.key_id = ? ORDER BY ki.sn""",
            key["user_id"], key["id"],
        )
    return [r["sn"] for r in rows]


def set_disabled(db: Database, key_id: int, disabled: bool, user_id: int | None = None) -> bool:
    """Locks or unlocks a key; with user_id only a key of that user."""
    sql, args = "UPDATE api_keys SET disabled = ? WHERE id = ?", [int(disabled), key_id]
    if user_id is not None:
        sql, args = sql + " AND user_id = ?", args + [user_id]
    return db.run(sql, *args).rowcount > 0


def delete(db: Database, key_id: int, user_id: int | None = None) -> bool:
    sql, args = "DELETE FROM api_keys WHERE id = ?", [key_id]
    if user_id is not None:
        sql, args = sql + " AND user_id = ?", args + [user_id]
    return db.run(sql, *args).rowcount > 0


# -- Prometheus text format -------------------------------------------------

POWER_HELP = (
    "Power in watts by source: pv1, pv2 and pv_slave are the PV inputs, pv their sum; "
    "grid is + import / - export; battery is + discharging / - charging."
)


def _label(value) -> str:
    return str(value).replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


class _Families:
    def __init__(self):
        self.families: dict[str, tuple[str, str, list[str]]] = {}

    def add(self, name: str, kind: str, help_text: str, labels: dict, value) -> None:
        if value is None:
            return
        family = self.families.setdefault(name, (kind, help_text, []))
        rendered = ",".join(f'{key}="{_label(v)}"' for key, v in labels.items())
        family[2].append(f"{name}{{{rendered}}} {float(value)!r}")

    def text(self) -> str:
        out = []
        for name, (kind, help_text, samples) in self.families.items():
            out += [f"# HELP {name} {help_text}", f"# TYPE {name} {kind}", *samples]
        return "\n".join(out) + "\n"


def prometheus(hub: Hub, inverters: list[Inverter]) -> str:
    f = _Families()
    for inv in inverters:
        base = {"inverter": inv.sn}
        f.add("rect_info", "gauge", "Inverter name; always 1.", {**base, "name": inv.name}, 1)
        f.add("rect_online", "gauge", "1 if the inverter sent data in the last 10 minutes.", base, int(inv.online()))
        f.add(
            "rect_last_seen_timestamp_seconds", "gauge", "Time of the last data from the inverter.",
            base, inv.last_seen or None,
        )
        metrics = inv.metrics()
        for source in ("pv1", "pv2", "pv_slave", "pv", "ext", "house", "grid", "battery"):
            f.add("rect_power_watts", "gauge", POWER_HELP, {**base, "source": source}, metrics[source])
        f.add("rect_battery_soc_percent", "gauge", "Battery state of charge in percent.", base, metrics["soc"])
        today = hub.today(inv.sn)
        for field in DAILY_FIELDS:
            f.add(
                "rect_energy_today_wh", "gauge", "Energy of the current day in Wh; resets at midnight.",
                {**base, "kind": field.removesuffix("_wh")}, today[field],
            )
        for device in inv.devices():
            labels = {**base, "device": device["sn"], "role": device["role"]}
            f.add("rect_device_pv_watts", "gauge", "PV power per device of a master/slave system.", labels, device["pv"])
            f.add(
                "rect_device_battery_watts", "gauge", "Battery power per device; + discharging / - charging.",
                labels, device["battery"],
            )
            f.add("rect_device_soc_percent", "gauge", "State of charge per device in percent.", labels, device["soc"])
        faults = inv.faults()
        f.add("rect_faults_active", "gauge", "Number of active fault bits.", base, len(faults))
        for fault in faults:
            f.add("rect_fault_active", "gauge", "Active fault; code = field * 32 + bit.", {**base, "code": fault["code"]}, 1)
    return f.text()
