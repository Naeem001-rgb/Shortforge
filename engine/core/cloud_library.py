"""Sync an account's library catalog and original uploads with Supabase."""

import json
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import NAMESPACE_URL, UUID, uuid5

from fastapi import HTTPException

from . import accounts, db

FIELDS = (
    "video_id",
    "url",
    "channel_name",
    "channel_handle",
    "title",
    "description",
    "likes",
    "views",
    "published_at",
    "credit_target",
    "credit_snippet",
    "license_status",
    "permission_note",
    "thumbnail_url",
    "workflow_status",
    "discovery_mode",
    "created_at",
)
SUFFIXES = {".mp4", ".mov", ".m4v", ".webm", ".mkv", ".avi"}
MAX_SOURCE = 50 * 1024 * 1024
BUCKET = "/storage/v1/object/shortforge-sources"
NEW = "json_object(" + ",".join(f"'{key}',NEW.{key}" for key in FIELDS) + ")"
OLD = NEW.replace("NEW.", "OLD.")
SCHEMA = f"""
CREATE TABLE IF NOT EXISTS cloud_state (id INTEGER PRIMARY KEY, cursor INTEGER NOT NULL, applying INTEGER NOT NULL);
INSERT OR IGNORE INTO cloud_state VALUES(1,0,0);
CREATE TABLE IF NOT EXISTS cloud_outbox (
 seq INTEGER PRIMARY KEY AUTOINCREMENT, op TEXT NOT NULL DEFAULT(lower(hex(randomblob(16)))),
 clip_id TEXT NOT NULL, kind TEXT NOT NULL, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS cloud_files (clip_id TEXT PRIMARY KEY REFERENCES clips(id) ON DELETE CASCADE, suffix TEXT NOT NULL);
CREATE TRIGGER IF NOT EXISTS cloud_add AFTER INSERT ON clips WHEN (SELECT applying=0 FROM cloud_state)
BEGIN INSERT INTO cloud_outbox(clip_id,kind,data) VALUES(NEW.id,'add',{NEW}); END;
CREATE TRIGGER IF NOT EXISTS cloud_edit AFTER UPDATE ON clips WHEN (SELECT applying=0 FROM cloud_state) AND {NEW}<>{OLD}
BEGIN INSERT INTO cloud_outbox(clip_id,kind,data) SELECT NEW.id,'edit',json_group_object(n.key,n.value)
 FROM json_each({NEW}) n JOIN json_each({OLD}) o ON o.key=n.key WHERE n.value IS NOT o.value; END;
CREATE TRIGGER IF NOT EXISTS cloud_delete AFTER DELETE ON clips WHEN (SELECT applying=0 FROM cloud_state)
BEGIN INSERT INTO cloud_outbox(clip_id,kind,data) VALUES(OLD.id,'delete','{{}}'); END;
"""


def initialize(conn):
    if (
        conn.execute("SELECT 1 FROM sqlite_master WHERE name='cloud_outbox'").fetchone()
        is None
    ):
        conn.executescript(SCHEMA)


def queue_source(conn, clip_id, path):
    if not accounts.subject.get():
        return
    suffix = path.suffix.lower()
    if suffix not in SUFFIXES or path.stat().st_size > MAX_SOURCE:
        raise HTTPException(
            413, "Synced footage must be a supported video of 50 MiB or less."
        )
    conn.execute("INSERT INTO cloud_files VALUES(?,?)", (clip_id, suffix))
    conn.execute(
        "INSERT INTO cloud_outbox(clip_id,kind,data) VALUES(?, 'file', ?)",
        (clip_id, json.dumps({"source_ext": suffix})),
    )


def push(conn, login):
    while rows := conn.execute(
        "SELECT * FROM cloud_outbox ORDER BY seq LIMIT 100"
    ).fetchall():
        changes = []
        deletes = []
        for row in rows:
            clip = str(UUID(row["clip_id"]))
            entry = {
                "op": row["op"],
                "clip_id": clip,
                "kind": row["kind"],
                "data": json.loads(row["data"]),
            }
            if row["kind"] == "file":
                source = conn.execute(
                    "SELECT path FROM assets WHERE clip_id=? AND kind='source' LIMIT 1",
                    (clip,),
                ).fetchone()
                if source:
                    file = db.resolve_data_path(source["path"])
                    with file.open("rb") as stream:
                        accounts.provider(
                            "POST",
                            f"{BUCKET}/{login.uid}/{clip}/source",
                            token=login.token(),
                            content=stream,
                            headers={
                                "Content-Type": "application/octet-stream",
                                "x-upsert": "true",
                                "Content-Length": str(file.stat().st_size),
                            },
                        )
            if row["kind"] == "delete":
                deletes.append(f"{login.uid}/{clip}/source")
            changes.append(entry)
        accounts.provider(
            "POST",
            "/rest/v1/rpc/shortforge_apply",
            token=login.token(),
            json={"changes": changes},
        )
        if deletes:
            accounts.provider(
                "DELETE", BUCKET, token=login.token(), json={"prefixes": deletes}
            )
        conn.execute("DELETE FROM cloud_outbox WHERE seq<=?", (rows[-1]["seq"],))


def pull(conn, login):
    cursor = conn.execute("SELECT cursor FROM cloud_state WHERE id=1").fetchone()[0]
    discarded = []
    while True:
        rows = accounts.provider(
            "GET",
            "/rest/v1/shortforge_clips",
            token=login.token(),
            params={
                "select": "clip_id,data,deleted,revision",
                "owner_id": "eq." + login.uid,
                "revision": f"gt.{cursor}",
                "order": "revision.asc",
                "limit": "200",
            },
        ).json()
        for row in rows:
            clip = str(UUID(row["clip_id"]))
            if row["deleted"]:
                discarded.extend(
                    conn.execute(
                        "SELECT path,kind FROM assets WHERE clip_id=?", (clip,)
                    ).fetchall()
                )
                conn.execute("DELETE FROM clips WHERE id=?", (clip,))
            else:
                data = row["data"]
                record = {key: data[key] for key in FIELDS if key in data}
                keys = list(record)
                if not keys or not record.get("created_at"):
                    raise HTTPException(
                        502, "The synced library contains an invalid video record."
                    )
                conn.execute(
                    f"INSERT INTO clips(id,{','.join(keys)}) VALUES({','.join('?' for _ in range(1 + len(keys)))}) "
                    f"ON CONFLICT(id) DO UPDATE SET {','.join(k + '=excluded.' + k for k in keys)}",
                    (clip, *record.values()),
                )
                if data.get("source_ext") in SUFFIXES:
                    conn.execute(
                        "INSERT OR REPLACE INTO cloud_files VALUES(?,?)",
                        (clip, data["source_ext"]),
                    )
            cursor = row["revision"]
        if rows:
            conn.execute("UPDATE cloud_state SET cursor=? WHERE id=1", (cursor,))
        if len(rows) < 200:
            return discarded


def sync():
    login = accounts.current.get()
    if not login:
        return
    # Keep the local changes and cursor in one transaction. The server's operation
    # receipts make lost responses safe to retry, including across process restarts.
    with db.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        push(conn, login)
        conn.execute("UPDATE cloud_state SET applying=1 WHERE id=1")
        discarded = pull(conn, login)
        conn.execute("UPDATE cloud_state SET applying=0 WHERE id=1")
    db._remove_clip_files(discarded)


def restore_source(clip):
    login = accounts.current.get()
    if not login:
        return
    with db.connect() as conn:
        row = conn.execute(
            "SELECT suffix FROM cloud_files WHERE clip_id=?", (clip,)
        ).fetchone()
    if not row or row["suffix"] not in SUFFIXES:
        return
    folder = db.resolve_data_path(Path("uploads") / str(UUID(clip)))
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / ("source" + row["suffix"])
    response = accounts.provider(
        "GET",
        f"/storage/v1/object/authenticated/shortforge-sources/{login.uid}/{clip}/source",
        token=login.token(),
    )
    if not response.content or len(response.content) > MAX_SOURCE:
        raise HTTPException(502, "The saved source file could not be restored.")
    with NamedTemporaryFile(dir=folder, delete=False) as temp:
        temporary = Path(temp.name)
        temp.write(response.content)
    try:
        with db.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            if not conn.execute("SELECT 1 FROM clips WHERE id=?", (clip,)).fetchone():
                raise HTTPException(404, "This video was removed.")
            temporary.replace(path)
            conn.execute(
                "INSERT OR IGNORE INTO assets(id,clip_id,kind,path,created_at) VALUES(?,?,'source',?,?)",
                (
                    str(uuid5(NAMESPACE_URL, "shortforge-source:" + clip)),
                    clip,
                    str(path.relative_to(db.workspace_dir())),
                    db.now(),
                ),
            )
    finally:
        temporary.unlink(missing_ok=True)
