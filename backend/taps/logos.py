"""Beer logos (the image in the silver medallion): stored in data/logos/, shared by the CLI and the console."""
from __future__ import annotations

import secrets
import urllib.request
from pathlib import Path

from . import config as config_mod
from .db import Database

LOGO_TYPES = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp", "image/svg+xml": "svg", "image/gif": "gif"}
LOGO_EXTS = {"png", "jpg", "jpeg", "webp", "svg", "gif"}
MAX_LOGO_BYTES = 5 * 1024 * 1024


def logos_dir() -> Path:
    return config_mod.data_dir() / "logos"


def ext_of(name: str) -> str:
    return Path(name.split("?")[0]).suffix.lstrip(".").lower()


def download(url: str) -> tuple[bytes, str]:
    """(image bytes, extension) from a URL. Raises ValueError with something readable."""
    if not url.startswith(("http://", "https://")):
        raise ValueError("That isn't a web address (it should start with http:// or https://)")
    req = urllib.request.Request(url, headers={"User-Agent": "smart-taps"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            ctype = r.headers.get_content_type()
            data = r.read(MAX_LOGO_BYTES + 1)
    except OSError as e:
        raise ValueError(f"Couldn't download that: {e}") from e
    return data, LOGO_TYPES.get(ctype) or ext_of(url)


def save(db: Database, beer: dict, data: bytes, ext: str) -> str:
    """Store an image as this beer's logo (replacing any old one). Returns the stored file name."""
    ext = ext.lower()
    if ext not in LOGO_EXTS:
        raise ValueError("Logo must be a PNG, JPG, WebP, SVG or GIF.")
    if len(data) > MAX_LOGO_BYTES:
        raise ValueError("That image is over 5 MB; use something smaller.")
    if not data:
        raise ValueError("That image is empty.")
    folder = logos_dir()
    folder.mkdir(parents=True, exist_ok=True)
    name = f"beer-{beer['id']}-{secrets.token_hex(3)}.{'jpg' if ext == 'jpeg' else ext}"
    (folder / name).write_bytes(data)
    db.update_beer(beer["id"], {"logo": name})
    remove_file(beer.get("logo"))
    return name


def clear(db: Database, beer: dict) -> None:
    db.update_beer(beer["id"], {"logo": None})
    remove_file(beer.get("logo"))


def remove_file(name: str | None) -> None:
    if name and (logos_dir() / name).is_file():
        (logos_dir() / name).unlink()
