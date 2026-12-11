"""Small SQLite helpers shared by the editor and AI tools.

Files stay inside DATA_DIR. API keys are used internally; the settings endpoint
returns only whether a key exists, never the key itself.
"""

from contextlib import contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sqlite3
from uuid import uuid4

from fastapi import HTTPException


DATA_DIR = Path(
    os.getenv("SHORTFORGE_DATA_DIR", Path(__file__).resolve().parents[2] / "data")
).resolve()
DEFAULT_SETTINGS = {
    "gemini_model": "gemini-3.8-flash",
    "niche": "",
    "language": "English",
    "min_likes": 5000,
    "min_views": 10000,
    "target_count": 30,
    "scout_mode": "narrated",
    "tts_provider": "piper",
    "piper_model": "",
    "whisper_model": "base",
    "clone_model_path": "",
    "clone_vocab_path": "",
    "clone_config_path": "",
}
SECRET_SETTINGS = {
    "youtube_api_key",
    "gemini_api_key",
    "elevenlabs_api_key",
    "youtube_client_id",
    "youtube_client_secret",
}
SCHEMA = """
CREATE TABLE IF NOT EXISTS clips (
    id TEXT PRIMARY KEY, video_id TEXT UNIQUE, url TEXT NOT NULL DEFAULT '',
    channel_name TEXT NOT NULL DEFAULT '', channel_handle TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL DEFAULT '', description TEXT NOT NULL DEFAULT '',
    likes INTEGER, views INTEGER, published_at TEXT, credit_target TEXT NOT NULL DEFAULT '',
    credit_snippet TEXT NOT NULL DEFAULT '',
    license_status TEXT NOT NULL DEFAULT 'unknown' CHECK (license_status IN ('unknown','cc_by','permission','owned')),
    permission_note TEXT NOT NULL DEFAULT '', thumbnail_url TEXT NOT NULL DEFAULT '',
    workflow_status TEXT NOT NULL DEFAULT 'collected' CHECK (workflow_status IN ('collected','downloaded','transcribed','editing','exported','archived')),
    discovery_mode TEXT NOT NULL DEFAULT 'manual', created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY, type TEXT NOT NULL, clip_id TEXT REFERENCES clips(id) ON DELETE CASCADE,
    status TEXT NOT NULL DEFAULT 'queued', progress REAL NOT NULL DEFAULT 0,
    error TEXT, result TEXT
);
CREATE TABLE IF NOT EXISTS scripts (
    clip_id TEXT PRIMARY KEY REFERENCES clips(id) ON DELETE CASCADE,
    original_text TEXT NOT NULL, rewritten_text TEXT NOT NULL,
    words_original INTEGER NOT NULL, words_rewritten INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS assets (
    id TEXT PRIMARY KEY, clip_id TEXT REFERENCES clips(id) ON DELETE CASCADE,
    kind TEXT NOT NULL, path TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS editor_projects (
    clip_id TEXT PRIMARY KEY REFERENCES clips(id) ON DELETE CASCADE,
    project TEXT NOT NULL, saved_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS transcripts (
    clip_id TEXT PRIMARY KEY REFERENCES clips(id) ON DELETE CASCADE,
    text TEXT NOT NULL, words TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS voices (
    id TEXT PRIMARY KEY, name TEXT NOT NULL,
    reference_asset_id TEXT REFERENCES assets(id) ON DELETE CASCADE,
    reference_text TEXT NOT NULL DEFAULT '', consent INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS assets_by_clip ON assets(clip_id, created_at);
CREATE INDEX IF NOT EXISTS clips_by_created ON clips(created_at);
CREATE INDEX IF NOT EXISTS jobs_by_clip_type_status ON jobs(clip_id, type, status);
"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def accounts_dir() -> Path:
    from .accounts import settings
    from hashlib import sha256

    project = sha256(settings()[0].encode()).hexdigest()[:20]
    return DATA_DIR / "accounts" / project


def workspace_dir() -> Path:
    from .accounts import subject

    owner = subject.get()
    return accounts_dir() / owner if owner else DATA_DIR


@contextmanager
def connect():
    workspace_dir().mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        # The WAL journal can contain settings too, so protect the entire folder.
        workspace_dir().chmod(0o700)
    database = workspace_dir() / "shortforge.db"
    conn = sqlite3.connect(database, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA secure_delete = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.executescript(SCHEMA)
    from .accounts import subject

    if subject.get():
        from .cloud_library import initialize

        initialize(conn)
    if os.name != "nt":
        database.chmod(0o600)
    try:
        yield conn
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()


def get_clip(clip_id: str) -> dict:
    with connect() as conn:
        row = conn.execute("SELECT * FROM clips WHERE id = ?", (clip_id,)).fetchone()
    if row is None:
        raise HTTPException(404, "Clip not found.")
    return dict(row)


def require_editable(clip_id: str) -> dict:
    """Local editing is available for every project; rights remain metadata.

    Keep this shared existence check for compatibility with media routes. It
    must never promote an unknown source to owned or bypass asset ownership.
    """
    return get_clip(clip_id)


def resolve_data_path(path: str | Path) -> Path:
    candidate = Path(path)
    if not candidate.is_absolute():
        candidate = workspace_dir() / candidate
    resolved = candidate.resolve()
    if (
        not resolved.is_relative_to(workspace_dir().resolve())
        or resolved == workspace_dir().resolve()
    ):
        raise HTTPException(400, "The file must be inside ShortForge's data folder.")
    return resolved


def asset_dict(row) -> dict:
    from .security import media_url

    asset = dict(row)
    asset["url"] = media_url(f"/api/assets/{asset['id']}")
    return asset


# Deleting a clip should also give the disk space back, not just the row.
# A voice reference recording belongs to its voice profile, not to a clip.
CLIP_OWNED_ASSETS = (
    "source",
    "voiceover",
    "export",
    "video",
    "image",
    "sfx",
    "music",
    "audio",
    "vocals",
    "instrumental",
)


def _prune_empty_folders(directory: Path) -> None:
    """Remove folders a deleted clip left behind, stopping at the data root."""
    root = workspace_dir().resolve()
    while directory != root and directory.is_relative_to(root):
        try:
            directory.rmdir()
        except OSError:
            return
        directory = directory.parent


def _remove_clip_files(rows) -> None:
    for row in rows:
        if row["kind"] not in CLIP_OWNED_ASSETS:
            continue
        try:
            path = resolve_data_path(row["path"])
        except HTTPException:
            continue
        # Voiceover and export jobs leave a timing/subtitle sidecar behind.
        for candidate in (
            path,
            path.with_suffix(".timing.json"),
            path.with_suffix(".ass"),
            path.with_suffix(path.suffix + ".name.json"),
        ):
            try:
                candidate.unlink()
            except OSError:
                pass
        _prune_empty_folders(path.parent)


def delete_clip(clip_id: str) -> None:
    """Delete a clip, its related rows, and the media files it owns."""
    with connect() as conn:
        if (
            conn.execute("SELECT 1 FROM clips WHERE id=?", (clip_id,)).fetchone()
            is None
        ):
            raise HTTPException(404, "Clip not found.")
        rows = conn.execute(
            "SELECT path,kind FROM assets WHERE clip_id=?", (clip_id,)
        ).fetchall()
        conn.execute("DELETE FROM clips WHERE id=?", (clip_id,))
    _remove_clip_files(rows)
    from .thumbnails import cache_path

    cache_path(clip_id).unlink(missing_ok=True)


def add_asset(clip_id: str | None, kind: str, path: Path) -> dict:
    if kind not in {*CLIP_OWNED_ASSETS, "reference"}:
        raise ValueError("Unsupported asset kind")
    resolved = resolve_data_path(path)
    if clip_id is not None:
        get_clip(clip_id)
    asset = {
        "id": str(uuid4()),
        "clip_id": clip_id,
        "kind": kind,
        "path": str(resolved.relative_to(workspace_dir().resolve())),
        "created_at": now(),
    }
    with connect() as conn:
        conn.execute(
            "INSERT INTO assets (id,clip_id,kind,path,created_at) VALUES (:id,:clip_id,:kind,:path,:created_at)",
            asset,
        )
    return asset_dict(asset)


def get_asset(asset_id: str) -> dict:
    with connect() as conn:
        row = conn.execute("SELECT * FROM assets WHERE id = ?", (asset_id,)).fetchone()
    if row is None:
        raise HTTPException(404, "File not found.")
    return asset_dict(row)


def get_settings() -> dict:
    settings = dict(DEFAULT_SETTINGS)
    for key in SECRET_SETTINGS:
        settings[key] = (
            os.getenv(key.upper(), "") if workspace_dir() == DATA_DIR else ""
        )
    for key in DEFAULT_SETTINGS:
        value = os.getenv(key.upper())
        if value is not None:
            if isinstance(DEFAULT_SETTINGS[key], int):
                try:
                    settings[key] = int(value)
                except ValueError:
                    pass
            else:
                settings[key] = value
    with connect() as conn:
        for row in conn.execute("SELECT key,value FROM settings"):
            if row["key"] in DEFAULT_SETTINGS or row["key"] in SECRET_SETTINGS:
                value = json.loads(row["value"])
                settings[row["key"]] = (
                    reveal_secret(value) if row["key"] in SECRET_SETTINGS else value
                )
    return settings


def protect_secret(value: str) -> str:
    from .private_storage import seal

    return seal(workspace_dir(), value)


def reveal_secret(value: str) -> str:
    from .private_storage import unseal

    return unseal(workspace_dir(), value)


def setting_value(key: str, value) -> str:
    return json.dumps(protect_secret(value) if key in SECRET_SETTINGS else value)


def migrate_secrets() -> None:
    """Encrypt legacy credentials atomically, without changing their values."""
    from .private_storage import PREFIX

    changed = False
    with connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        for row in conn.execute("SELECT key,value FROM settings").fetchall():
            if row["key"] not in SECRET_SETTINGS:
                continue
            value = json.loads(row["value"])
            if value and not value.startswith(PREFIX):
                conn.execute(
                    "UPDATE settings SET value=? WHERE key=?",
                    (setting_value(row["key"], value), row["key"]),
                )
                changed = True
        tables = {
            row[0]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        for table, columns in (
            ("youtube_channels", ("access_token", "refresh_token")),
            ("youtube_oauth_states", ("verifier",)),
            ("youtube_uploads", ("session_url",)),
        ):
            if table not in tables:
                continue
            for column in columns:
                for row in conn.execute(
                    f"SELECT rowid,{column} FROM {table}"
                ).fetchall():
                    value = row[column]
                    if value and not value.startswith(PREFIX):
                        conn.execute(
                            f"UPDATE {table} SET {column}=? WHERE rowid=?",
                            (protect_secret(value), row["rowid"]),
                        )
                        changed = True
    if changed:
        # Remove old plaintext pages from the active SQLite journal after commit.
        with sqlite3.connect(
            workspace_dir() / "shortforge.db", timeout=30
        ) as connection:
            connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")


def public_settings() -> dict:
    values = get_settings()
    return {
        **{key: values[key] for key in DEFAULT_SETTINGS},
        **{f"{key}_set": bool(values.get(key)) for key in SECRET_SETTINGS},
    }


def save_script(clip_id: str, original_text: str, rewritten_text: str) -> dict:
    get_clip(clip_id)
    script = {
        "clip_id": clip_id,
        "original_text": original_text,
        "rewritten_text": rewritten_text,
        "words_original": len(re.findall(r"\S+", original_text)),
        "words_rewritten": len(re.findall(r"\S+", rewritten_text)),
    }
    with connect() as conn:
        conn.execute(
            "INSERT INTO scripts VALUES (:clip_id,:original_text,:rewritten_text,:words_original,:words_rewritten) ON CONFLICT(clip_id) DO UPDATE SET original_text=excluded.original_text, rewritten_text=excluded.rewritten_text, words_original=excluded.words_original, words_rewritten=excluded.words_rewritten",
            script,
        )
    return script


def new_job(type: str, clip_id: str | None, *, unique_active: bool = False) -> dict:
    """Create a job, optionally rejecting an active match in the same transaction."""
    if clip_id is not None and not unique_active:
        get_clip(clip_id)
    job = {
        "id": str(uuid4()),
        "type": type,
        "clip_id": clip_id,
        "status": "queued",
        "progress": 0,
        "error": None,
        "result": None,
    }
    with connect() as conn:
        if unique_active:
            conn.execute("BEGIN IMMEDIATE")
            if (
                clip_id is not None
                and conn.execute(
                    "SELECT 1 FROM clips WHERE id=?", (clip_id,)
                ).fetchone()
                is None
            ):
                raise HTTPException(404, "Clip not found.")
            if conn.execute(
                "SELECT 1 FROM jobs WHERE clip_id IS ? AND type=? AND status IN ('queued','running') LIMIT 1",
                (clip_id, type),
            ).fetchone():
                raise HTTPException(
                    409,
                    "This clip already has that job running. Wait for it to finish.",
                )
        conn.execute(
            "INSERT INTO jobs VALUES (:id,:type,:clip_id,:status,:progress,:error,:result)",
            job,
        )
    return job


def update_job(job_id: str, **fields):
    if not fields or not set(fields).issubset(
        {"status", "progress", "error", "result"}
    ):
        raise ValueError("Unsupported job fields")
    if "progress" in fields:
        fields["progress"] = max(0, min(100, float(fields["progress"])))
    if "status" in fields and fields["status"] not in {
        "queued",
        "running",
        "completed",
        "failed",
    }:
        raise ValueError("Unsupported job status")
    if "error" in fields and fields["error"]:
        fields["error"] = redact_secrets(str(fields["error"]))[:2000]
    if "result" in fields:
        fields["result"] = json.dumps(fields["result"])
    with connect() as conn:
        assignments = ",".join(f"{key} = ?" for key in fields)
        conn.execute(
            f"UPDATE jobs SET {assignments} WHERE id = ?", (*fields.values(), job_id)
        )


def get_job(job_id: str) -> dict:
    from .security import refresh_media_links

    with connect() as conn:
        row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
    if row is None:
        raise HTTPException(404, "Job not found.")
    result = dict(row)
    result["result"] = (
        refresh_media_links(json.loads(result["result"])) if result["result"] else None
    )
    return result


def redact_secrets(message: str) -> str:
    values = get_settings()
    for key in SECRET_SETTINGS:
        if values.get(key):
            message = message.replace(values[key], "[redacted]")
    return message
