"""Branding of an instance: name, colours, logo and footer text, set by the admin.

One branding per instance. The settings live in the settings table (brand.*), the
logo and the app icons made from it in DATA_DIR/brand. Without branding every
value falls back to ReCT. The source link ("Powered by ReCT") and the note that
ReCT is not affiliated with RCT Power stay visible in any case (AGPL-3.0).
"""

import base64
import binascii
import io
import json
import re
import time
from pathlib import Path

from PIL import Image, UnidentifiedImageError

from . import config
from .db import Database

DEFAULT_NAME = "ReCT"
MAX_NAME_LEN = 40
MAX_FOOTER_LEN = 200
MAX_LOGO_BYTES = 3 * 1024 * 1024
MIN_LOGO_PX = 128
MAX_LOGO_PX = 4000
LOGO_FORMATS = ("PNG", "JPEG", "WEBP")
COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
MODES = ("light", "dark")
COLOR_KEYS = ("bg", "card", "text")
# Must match the :root values in static/assets/style.css.
DEFAULTS = {
    "accent": "#0d9488",
    "light": {"bg": "#f1f5f9", "card": "#ffffff", "text": "#0f172a"},
    "dark": {"bg": "#0b1220", "card": "#131c2e", "text": "#e2e8f0"},
}
MIN_TEXT_CONTRAST = 4.5  # WCAG AA for normal text
MIN_UI_CONTRAST = 3.0  # WCAG AA for buttons and large text
# Files made from the logo; served under /brand/<name>, with the ReCT icon as fallback.
FILES = {
    "logo": ("logo.png", "icon.svg"),
    "icon-192.png": ("icon-192.png", "icon-192.png"),
    "icon-512.png": ("icon-512.png", "icon-512.png"),
    "icon-maskable-512.png": ("icon-maskable-512.png", "icon-maskable-512.png"),
    "apple-touch-icon.png": ("apple-touch-icon.png", "apple-touch-icon.png"),
    "favicon": ("favicon-32.png", "icon.svg"),
}

Image.MAX_IMAGE_PIXELS = MAX_LOGO_PX * MAX_LOGO_PX


class Invalid(ValueError):
    """Invalid input; the message is an error code of the web app (errors.<code>)."""


def brand_dir() -> Path:
    return config.DATA_DIR / "brand"


# -- settings -----------------------------------------------------------------------


def settings(db: Database) -> dict:
    try:
        colors = json.loads(db.setting("brand.colors") or "{}")
    except ValueError:
        colors = {}
    return {
        "name": db.setting("brand.name") or DEFAULT_NAME,
        "footer": db.setting("brand.footer"),
        "colors": colors if isinstance(colors, dict) else {},
        "rev": db.setting("brand.rev") or "0",
        "has_logo": (brand_dir() / "logo.png").is_file(),
    }


def is_custom(s: dict) -> bool:
    return s["name"] != DEFAULT_NAME or bool(s["footer"]) or bool(s["colors"]) or s["has_logo"]


def bump(db: Database) -> None:
    """New revision: URLs of the brand files change, so no browser keeps an old logo."""
    db.set_setting("brand.rev", str(int(time.time() * 1000)))


def _luminance(color: str) -> float:
    channels = []
    for i in (1, 3, 5):
        c = int(color[i:i + 2], 16) / 255
        channels.append(c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4)
    r, g, b = channels
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(a: str, b: str) -> float:
    la, lb = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def mix(a: str, b: str, share_a: float) -> str:
    """Colour between a and b; share_a = 1 gives a."""
    out = "#"
    for i in (1, 3, 5):
        out += f"{round(int(a[i:i + 2], 16) * share_a + int(b[i:i + 2], 16) * (1 - share_a)):02x}"
    return out


def check_colors(data) -> dict:
    """Validates {"accent": "#rrggbb", "light": {...}, "dark": {...}}; empty values mean default.
    Rejects combinations that would be hard to read."""
    if not isinstance(data, dict):
        raise Invalid("invalid_request")
    colors: dict = {}
    accent = data.get("accent") or ""
    if accent:
        if not COLOR_RE.match(accent):
            raise Invalid("brand_color_invalid")
        colors["accent"] = accent.lower()
    for mode in MODES:
        part = data.get(mode) if isinstance(data.get(mode), dict) else {}
        values = {}
        for key in COLOR_KEYS:
            value = part.get(key) or ""
            if value:
                if not COLOR_RE.match(value):
                    raise Invalid("brand_color_invalid")
                values[key] = value.lower()
        if values:
            colors[mode] = values
    for mode in MODES:
        eff = {**DEFAULTS[mode], **colors.get(mode, {})}
        if min(contrast(eff["text"], eff["card"]), contrast(eff["text"], eff["bg"])) < MIN_TEXT_CONTRAST:
            raise Invalid("brand_contrast_text")
    if "accent" in colors:
        light_card = {**DEFAULTS["light"], **colors.get("light", {})}["card"]
        if contrast("#ffffff", colors["accent"]) < MIN_UI_CONTRAST or contrast(colors["accent"], light_card) < MIN_UI_CONTRAST:
            raise Invalid("brand_contrast_accent")
    return colors


def check_text(value, max_len: int, code: str) -> str:
    if not isinstance(value, str):
        raise Invalid("invalid_request")
    value = " ".join(value.split())  # no line breaks or control characters
    if len(value) > max_len or any(ord(c) < 32 for c in value):
        raise Invalid(code)
    return value


def save(db: Database, name: str, footer: str, colors: dict) -> None:
    db.set_setting("brand.name", "" if name == DEFAULT_NAME else name)
    db.set_setting("brand.footer", footer)
    db.set_setting("brand.colors", json.dumps(colors) if colors else "")
    bump(db)


# -- stylesheet and manifest -------------------------------------------------------------


def css(s: dict) -> str:
    """Overrides of the CSS variables; empty without custom colours."""
    colors = s["colors"]
    blocks = {mode: {} for mode in MODES}
    if "accent" in colors:
        accent = colors["accent"]
        blocks["light"]["accent"] = accent
        blocks["light"]["accent-strong"] = mix(accent, "#000000", 0.8)
        blocks["dark"]["accent"] = accent
        blocks["dark"]["accent-strong"] = mix(accent, "#ffffff", 0.7)
    for mode in MODES:
        custom = colors.get(mode)
        if custom:
            eff = {**DEFAULTS[mode], **custom}
            blocks[mode].update(eff)
            blocks[mode]["muted"] = mix(eff["text"], eff["card"], 0.6)
            blocks[mode]["line"] = mix(eff["text"], eff["card"], 0.15)
    out = ""
    for mode in MODES:
        if blocks[mode]:
            body = "".join(f"  --{key}: {value};\n" for key, value in blocks[mode].items())
            rule = f":root {{\n{body}}}\n"
            out += rule if mode == "light" else f"@media (prefers-color-scheme: dark) {{\n{rule}}}\n"
    return out


def manifest(base: dict, s: dict) -> dict:
    out = dict(base)
    out["name"] = s["name"]
    out["short_name"] = s["name"][:12]
    out["theme_color"] = s["colors"].get("accent", base.get("theme_color"))
    out["background_color"] = s["colors"].get("light", {}).get("bg", base.get("background_color"))
    out["icons"] = [
        {**icon, "src": f"/brand/{Path(icon['src']).name}?v={s['rev']}"} for icon in base.get("icons", [])
    ]
    return out


def file_for(name: str, static_icons: Path) -> Path | None:
    entry = FILES.get(name)
    if entry is None:
        return None
    custom = brand_dir() / entry[0]
    return custom if custom.is_file() else static_icons / entry[1]


# -- logo ------------------------------------------------------------------------------


def decode_image(data) -> bytes:
    """Bytes of a data URL or plain base64 string."""
    if not isinstance(data, str):
        raise Invalid("invalid_request")
    data = data.split(",", 1)[1] if data.startswith("data:") else data
    if len(data) > MAX_LOGO_BYTES * 4 // 3 + 4:
        raise Invalid("brand_logo_too_large")
    try:
        return base64.b64decode(data, validate=True)
    except (binascii.Error, ValueError):
        raise Invalid("brand_logo_invalid") from None


def _fit(img: Image.Image, size: int, share: float, background: str | None) -> Image.Image:
    canvas = Image.new("RGBA", (size, size), background or (0, 0, 0, 0))
    inner = max(1, round(size * share))
    logo = img.copy()
    logo.thumbnail((inner, inner), Image.Resampling.LANCZOS)
    canvas.alpha_composite(logo, ((size - logo.width) // 2, (size - logo.height) // 2))
    return canvas


def logo_colors(s: dict) -> tuple[str, str]:
    """Background of the maskable icon (accent) and of the iOS icon (card colour)."""
    accent = s["colors"].get("accent", DEFAULTS["accent"])
    card = s["colors"].get("light", {}).get("card", DEFAULTS["light"]["card"])
    return accent, card


def process_logo(raw: bytes, accent: str, card: str) -> None:
    """Checks the image and writes the logo and the app icons. Only PNG, JPEG and WebP:
    SVG could carry scripts. Every file is encoded anew, without metadata. Runs in a
    worker thread: no database access here."""
    try:
        with Image.open(io.BytesIO(raw), formats=LOGO_FORMATS) as probe:  # no other decoders run
            if probe.format not in LOGO_FORMATS:
                raise Invalid("brand_logo_invalid")
            if max(probe.size) > MAX_LOGO_PX:
                raise Invalid("brand_logo_size")
            probe.verify()
        img = Image.open(io.BytesIO(raw), formats=LOGO_FORMATS)
        img.load()
    except (UnidentifiedImageError, OSError, SyntaxError, Image.DecompressionBombError):
        raise Invalid("brand_logo_invalid") from None
    if min(img.size) < MIN_LOGO_PX or max(img.size) > MAX_LOGO_PX:
        raise Invalid("brand_logo_size")
    img = img.convert("RGBA")
    folder = brand_dir()
    folder.mkdir(parents=True, exist_ok=True)
    outputs = {
        "logo.png": _fit(img, 512, 1.0, None),
        "icon-512.png": _fit(img, 512, 1.0, None),
        "icon-192.png": _fit(img, 192, 1.0, None),
        # Android crops maskable icons to a circle: keep the logo inside the safe zone.
        "icon-maskable-512.png": _fit(img, 512, 0.7, accent),
        # iOS shows transparency as black: put the logo on the card colour.
        "apple-touch-icon.png": _fit(img, 180, 0.86, card).convert("RGB"),
        "favicon-32.png": _fit(img, 32, 1.0, None),
    }
    for name, image in outputs.items():
        tmp = folder / f".{name}.tmp"
        image.save(tmp, "PNG", optimize=True)
        tmp.replace(folder / name)


def delete_logo(db: Database) -> None:
    for name, _ in FILES.values():
        (brand_dir() / name).unlink(missing_ok=True)
    bump(db)
