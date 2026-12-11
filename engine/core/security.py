"""Approved application origins, a local audit trail, and signed media URLs."""

import base64
from functools import lru_cache
from contextlib import contextmanager
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
from threading import RLock
import time
from urllib.parse import urlsplit

from . import accounts, db
from .private_storage import private_directory

MEDIA_SECONDS = 3600
_lock = RLock()
_media_epoch = secrets.token_hex(16)
_media_key = secrets.token_bytes(32)
EXTENSION_ORIGIN = re.compile(r"chrome-extension://[a-p]{32}")
MEDIA_PATH = re.compile(
    r"/api/(?:assets/[A-Za-z0-9_-]{1,80}|clips/[A-Za-z0-9_-]{1,80}/thumbnail)"
)
SCHEMA = """
CREATE TABLE IF NOT EXISTS audit (
 id INTEGER PRIMARY KEY, at REAL NOT NULL, event TEXT NOT NULL, client_id TEXT
);
"""


@contextmanager
def connect():
    folder = private_directory(db.DATA_DIR / "security")
    path = folder / "access.db"
    if path.is_symlink():
        raise RuntimeError("The connection database cannot be a symbolic link.")
    with _lock:
        connection = sqlite3.connect(path, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.executescript(SCHEMA)
        if os.name != "nt":
            path.chmod(0o600)
        try:
            yield connection
            connection.commit()
        except BaseException:
            connection.rollback()
            raise
        finally:
            connection.close()


def dashboard_origins() -> set[str]:
    origins = {
        "http://127.0.0.1:8787",
        "http://localhost:8787",
        "http://127.0.0.1:5173",
        "http://localhost:5173",
    }
    for origin in os.getenv("SHORTFORGE_DASHBOARD_ORIGINS", "").split(","):
        if not origin:
            continue
        parsed = urlsplit(origin)
        if (
            parsed.scheme != "http"
            or parsed.hostname not in {"127.0.0.1", "localhost", "::1"}
            or parsed.username
            or parsed.password
            or parsed.path
            or parsed.query
            or parsed.fragment
        ):
            raise RuntimeError("Dashboard origins must be exact local HTTP origins.")
        origins.add(origin)
    return origins


def _scout_id(material: bytes) -> str:
    return "".join(
        chr(ord("a") + int(n, 16)) for n in hashlib.sha256(material).hexdigest()[:32]
    )


def _unpacked_id(path: Path) -> str:
    name = str(path)
    if os.name == "nt" and len(name) > 1 and name[1] == ":":
        name = name[0].upper() + name[1:]
    return _scout_id(name.encode())


@lru_cache(maxsize=1)
def scout_origin() -> str:
    root = Path(__file__).resolve().parents[2]
    manifest = json.loads((root / "extension/static/manifest.json").read_text())
    identity = (
        _scout_id(base64.b64decode(manifest["key"], validate=True))
        if manifest.get("key")
        else _unpacked_id(root / "extension/dist")
    )
    return "chrome-extension://" + identity


def scout_origins() -> tuple[str, ...]:
    origins = []
    store_id = os.getenv("SHORTFORGE_SCOUT_EXTENSION_ID", "")
    if re.fullmatch("[a-p]{32}", store_id):
        origins.append("chrome-extension://" + store_id)
    origins.append(scout_origin())
    previous = os.getenv("SHORTFORGE_PREVIOUS_SCOUT_PATH")
    if previous and Path(previous).is_absolute():
        origins.append("chrome-extension://" + _unpacked_id(Path(previous)))
    return tuple(dict.fromkeys(origins))


def allowed_origin(origin: str) -> bool:
    return origin in dashboard_origins() or origin in scout_origins()


def audit(event: str, client_id: str | None = None) -> None:
    # Never store headers, connection codes, provider text, or query strings.
    with connect() as connection:
        connection.execute(
            "INSERT INTO audit(at,event,client_id) VALUES(?,?,?)",
            (time.time(), event, client_id),
        )
        connection.execute(
            "DELETE FROM audit WHERE id <= (SELECT COALESCE(MAX(id),0)-2000 FROM audit)"
        )


def start_session() -> None:
    global _media_epoch, _media_key
    accounts.start_sessions()
    _media_epoch = secrets.token_hex(16)
    _media_key = secrets.token_bytes(32)
    private_directory(db.DATA_DIR)


def media_url(path: str) -> str:
    if not MEDIA_PATH.fullmatch(path):
        raise ValueError("Unsupported media URL")
    # Stable within a time bucket so unchanged Library responses retain ETags.
    expires = (int(time.time()) // MEDIA_SECONDS + 2) * MEDIA_SECONDS
    owner = accounts.subject.get()
    message = f"media:{_media_epoch}:{owner}:{path}:{expires}".encode()
    signature = hmac.new(_media_key, message, hashlib.sha256).hexdigest()
    scope = f"&account={owner}" if owner else ""
    return f"{path}?expires={expires}&access={signature}{scope}"


def valid_media_url(path: str, query) -> bool:
    if not MEDIA_PATH.fullmatch(path):
        return False
    expires, signature = query.get("expires", ""), query.get("access", "")
    if not re.fullmatch(r"\d{1,12}", expires) or not re.fullmatch(
        r"[0-9a-f]{64}", signature
    ):
        return False
    if not time.time() < int(expires) <= time.time() + 2 * MEDIA_SECONDS:
        return False
    owner = query.get("account", "")
    if owner and not re.fullmatch(
        r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", owner
    ):
        return False
    expected = hmac.new(
        _media_key,
        f"media:{_media_epoch}:{owner}:{path}:{expires}".encode(),
        hashlib.sha256,
    ).hexdigest()
    return hmac.compare_digest(expected, signature)


def refresh_media_links(value):
    if isinstance(value, list):
        return [refresh_media_links(item) for item in value]
    if isinstance(value, dict):
        return {
            key: media_url(urlsplit(item).path)
            if key in {"url", "thumbnail_url"}
            and isinstance(item, str)
            and MEDIA_PATH.fullmatch(urlsplit(item).path)
            else refresh_media_links(item)
            for key, item in value.items()
        }
    return value
