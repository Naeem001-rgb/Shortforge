"""The public core API for local footage, YouTube videos and Instagram Reels."""

import asyncio
import hashlib
import json
import mimetypes
from pathlib import Path
import shutil
import subprocess
from uuid import NAMESPACE_URL, uuid4, uuid5

from . import accounts, cloud_library

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Body,
    File,
    Form,
    HTTPException,
    Request,
    Response,
    UploadFile,
)
from fastapi.responses import FileResponse, StreamingResponse
import httpx
from starlette.concurrency import run_in_threadpool

from . import db, media, runtime, script_extraction
from .models import (
    ClipBatch,
    ClipDeleteInput,
    ClipPatch,
    ExtractScriptInput,
    SettingsPatch,
    TranscribeInput,
    TranscriptInput,
)
from .source_urls import (
    canonical_clip_url,
    instagram_thumbnail_url,
    is_youtube_clip,
)
from .thumbnails import public_clip, thumbnail_path


router = APIRouter(prefix="/api")
MAX_UPLOAD = 500 * 1024 * 1024


def enrich_clips(clip_ids: list[str], *, strict: bool = False):
    if not clip_ids:
        return
    with db.connect() as conn:
        by_id = {
            row["id"]: dict(row)
            for row in conn.execute(
                f"SELECT * FROM clips WHERE id IN ({','.join('?' for _ in clip_ids)})",
                clip_ids,
            )
        }
    try:
        clips = [by_id[clip_id] for clip_id in clip_ids]
    except KeyError:
        raise HTTPException(404, "Clip not found.") from None
    external = {clip["video_id"]: clip for clip in clips if is_youtube_clip(clip)}
    if not external:
        return
    settings = db.get_settings()
    key = settings.get("youtube_api_key")
    if not key:
        if strict:
            raise HTTPException(
                400,
                "Add a free YouTube Data API key in Settings to check video statistics and license labels.",
            )
        return
    ids = list(external)
    for offset in range(0, len(ids), 50):
        try:
            response = httpx.get(
                "https://www.googleapis.com/youtube/v3/videos",
                params={
                    "part": "snippet,statistics,status",
                    "id": ",".join(ids[offset : offset + 50]),
                    "key": key,
                },
                timeout=20,
            )
            response.raise_for_status()
            items = response.json().get("items", [])
        except (httpx.HTTPError, ValueError) as exc:
            if strict:
                raise HTTPException(
                    502,
                    "YouTube could not verify the clip. Check your API key, YouTube Data API access, and quota in Google Cloud.",
                ) from exc
            return
        if strict and not items:
            raise HTTPException(
                404, "YouTube could not find this video. It may be private or removed."
            )
        with db.connect() as conn:
            for item in items:
                if item.get("id") not in external:
                    continue
                old = external[item["id"]]
                snippet, stats = item.get("snippet", {}), item.get("statistics", {})
                license_status = (
                    "cc_by"
                    if item.get("status", {}).get("license") == "creativeCommon"
                    else "unknown"
                )
                # Keep permission granted while the network lookup was pending.
                conn.execute(
                    "UPDATE clips SET title=?,description=?,channel_name=?,likes=?,views=?,published_at=?,license_status=CASE WHEN license_status IN ('permission','owned') THEN license_status ELSE ? END WHERE id=?",
                    (
                        snippet.get("title", old["title"]),
                        snippet.get("description", old["description"]),
                        snippet.get("channelTitle", old["channel_name"]),
                        int(stats["likeCount"])
                        if "likeCount" in stats
                        else old["likes"],
                        int(stats["viewCount"])
                        if "viewCount" in stats
                        else old["views"],
                        snippet.get("publishedAt", old["published_at"]),
                        license_status,
                        old["id"],
                    ),
                )


@router.get("/health")
def health(request: Request):
    return {
        "application": "shortforge",
        "status": "ok",
        "version": "0.2.0",
        "runtime": runtime.status(
            request.headers.get("X-ShortForge-Desktop-Challenge"),
            request.scope.get("server"),
        ),
        "tools": {
            "ffmpeg": bool(media.find_ffmpeg()),
            "yt_dlp": media.tool_available("yt_dlp"),
            "whisper": media.tool_available("faster_whisper"),
            "piper": bool(shutil.which("piper")) or media.tool_available("piper"),
            "espeak": bool(shutil.which("espeak-ng") or shutil.which("espeak")),
        },
    }


@router.get("/clips")
def list_clips(
    request: Request,
    q: str = "",
    license_status: str | None = None,
    workflow_status: str | None = None,
    sort: str = "date",
):
    cloud_library.sync()
    orders = {
        "date": "created_at DESC",
        "created_at": "created_at DESC",
        "newest": "created_at DESC",
        "views": "views DESC, created_at DESC",
        "likes": "likes DESC, created_at DESC",
        "title": "title COLLATE NOCASE",
    }
    if sort not in orders:
        raise HTTPException(422, "Choose date, views, likes, or title sorting.")
    predicates, values = [], []
    if q:
        predicates.append(
            "(title LIKE ? OR description LIKE ? OR channel_name LIKE ? OR credit_target LIKE ?)"
        )
        values.extend([f"%{q[:1000]}%"] * 4)
    if license_status and license_status != "all":
        if license_status not in {"unknown", "cc_by", "permission", "owned"}:
            raise HTTPException(422, "Unknown license filter.")
        predicates.append("license_status = ?")
        values.append(license_status)
    if workflow_status and workflow_status != "all":
        if workflow_status not in {
            "collected",
            "downloaded",
            "transcribed",
            "editing",
            "exported",
            "archived",
        }:
            raise HTTPException(422, "Unknown workflow filter.")
        predicates.append("workflow_status = ?")
        values.append(workflow_status)
    where = " WHERE " + " AND ".join(predicates) if predicates else ""
    with db.connect() as conn:
        clips = [
            dict(row)
            for row in conn.execute(
                f"SELECT * FROM clips{where} ORDER BY {orders[sort]}", values
            )
        ]
    content = json.dumps(
        {"clips": [public_clip(clip) for clip in clips]},
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
    ).encode("utf-8")
    etag = '"' + hashlib.sha256(content).hexdigest() + '"'
    headers = {"ETag": etag, "Cache-Control": "private, no-cache"}
    validators = [
        value.strip().removeprefix("W/")
        for value in request.headers.get("if-none-match", "").split(",")
    ]
    if etag in validators or "*" in validators:
        return Response(status_code=304, headers=headers)
    return Response(content, media_type="application/json", headers=headers)


@router.post("/clips")
def import_clips(batch: ClipBatch, background_tasks: BackgroundTasks):
    # Validate every URL first so a bad batch never leaves a partial import.
    prepared = [
        (item, canonical_clip_url(item.url, item.video_id)) for item in batch.clips
    ]
    output, created = [], []
    with db.connect() as conn:
        for item, (video_id, url) in prepared:
            old = conn.execute(
                "SELECT * FROM clips WHERE video_id = ?", (video_id,)
            ).fetchone()
            if old:
                existing = dict(old)
                if video_id.startswith("ig:") and (
                    thumbnail := instagram_thumbnail_url(item.thumbnail_url)
                ):
                    conn.execute(
                        "UPDATE clips SET thumbnail_url=? WHERE id=?",
                        (thumbnail, old["id"]),
                    )
                    existing["thumbnail_url"] = thumbnail
                output.append(existing)
                continue
            instagram = video_id.startswith("ig:")
            clip = {
                **item.model_dump(),
                "id": str(
                    uuid5(NAMESPACE_URL, url) if accounts.subject.get() else uuid4()
                ),
                "video_id": video_id,
                "url": url,
                "title": item.title
                or (
                    f"Instagram Reel · {video_id[3:]}"
                    if instagram
                    else f"YouTube Short · {video_id}"
                ),
                "license_status": "unknown",
                "permission_note": "",
                "workflow_status": "collected",
                "created_at": db.now(),
                "thumbnail_url": instagram_thumbnail_url(item.thumbnail_url)
                if instagram
                else f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg",
            }
            if clip["discovery_mode"] == "upload":
                clip["discovery_mode"] = "manual"
            inserted = conn.execute(
                f"INSERT INTO clips ({','.join(clip)}) VALUES ({','.join('?' for _ in clip)}) ON CONFLICT(video_id) DO NOTHING",
                tuple(clip.values()),
            )
            if inserted.rowcount:
                created.append(clip["id"])
                output.append(clip)
            else:
                # Scout and the dashboard may import the same link together.
                existing = conn.execute(
                    "SELECT * FROM clips WHERE video_id = ?", (video_id,)
                ).fetchone()
                output.append(dict(existing))
    cloud_library.sync()
    if created and db.get_settings().get("youtube_api_key"):
        background_tasks.add_task(enrich_clips, created)
    return {"clips": [public_clip(clip) for clip in output], "added": len(created)}


@router.get("/clips/{clip_id}/thumbnail")
async def preview_clip(clip_id: str):
    return FileResponse(
        await thumbnail_path(clip_id),
        media_type="image/jpeg",
        headers={"Cache-Control": "private, max-age=86400"},
    )


@router.post("/clips/{clip_id}/source-link")
def source_link(clip_id: str):
    db.get_clip(clip_id)
    asset, _ = media.get_source(clip_id)
    return {"url": asset["url"]}


@router.get("/clips/{clip_id}")
def clip_detail(clip_id: str):
    clip = db.get_clip(clip_id)
    with db.connect() as conn:
        clip["assets"] = [
            db.asset_dict(row)
            for row in conn.execute(
                "SELECT * FROM assets WHERE clip_id = ? ORDER BY created_at", (clip_id,)
            )
        ]
        script = conn.execute(
            "SELECT * FROM scripts WHERE clip_id = ?", (clip_id,)
        ).fetchone()
        transcript = conn.execute(
            "SELECT text,words FROM transcripts WHERE clip_id = ?", (clip_id,)
        ).fetchone()
    clip["script"] = dict(script) if script else None
    clip["transcript"] = (
        {"text": transcript["text"], "words": json.loads(transcript["words"])}
        if transcript
        else None
    )
    return public_clip(clip)


@router.patch("/clips/{clip_id}")
def patch_clip(clip_id: str, patch: ClipPatch):
    clip = db.get_clip(clip_id)
    fields = patch.model_dump(exclude_unset=True, exclude_none=True)
    status = fields.get("license_status", clip["license_status"])
    if (
        status == "permission"
        and not fields.get("permission_note", clip["permission_note"]).strip()
    ):
        raise HTTPException(
            422, "Add a link or note recording the creator's permission."
        )
    if fields:
        with db.connect() as conn:
            conn.execute(
                f"UPDATE clips SET {','.join(f'{key}=?' for key in fields)} WHERE id=?",
                (*fields.values(), clip_id),
            )
    cloud_library.sync()
    return public_clip(db.get_clip(clip_id))


@router.delete("/clips/{clip_id}")
def delete_clip(clip_id: str):
    db.delete_clip(clip_id)
    cloud_library.sync()
    return {"ok": True}


@router.post("/clips/delete-bulk")
def delete_clips(body: ClipDeleteInput):
    """Delete several videos at once so the library reports one honest count."""
    deleted, missing = [], []
    for clip_id in body.ids:
        try:
            db.delete_clip(clip_id)
        except HTTPException as exc:
            if exc.status_code != 404:
                raise
            missing.append(clip_id)
        else:
            deleted.append(clip_id)
    cloud_library.sync()
    return {"deleted": deleted, "missing": missing}


def video_header_valid(header: bytes, suffix: str) -> bool:
    if suffix in {".mp4", ".mov", ".m4v"}:
        return len(header) >= 12 and header[4:8] in {
            b"ftyp",
            b"moov",
            b"mdat",
            b"wide",
            b"free",
        }
    if suffix in {".mkv", ".webm"}:
        return header.startswith(b"\x1aE\xdf\xa3")
    if suffix == ".avi":
        return header[:4] == b"RIFF" and header[8:12] == b"AVI "
    return False


@router.post("/upload")
def upload(file: UploadFile = File(...), title: str = Form("")):
    suffix = Path(file.filename or "").suffix.lower()
    if suffix not in {".mp4", ".mov", ".m4v", ".webm", ".mkv", ".avi"}:
        file.file.close()
        raise HTTPException(422, "Choose an MP4, MOV, WebM, MKV, M4V, or AVI video.")
    if len(title) > 1000:
        file.file.close()
        raise HTTPException(422, "Use a video title under 1,000 characters.")
    clip_id = str(uuid4())
    path = db.workspace_dir() / "uploads" / clip_id / f"source{suffix}"
    original_path = path
    path.parent.mkdir(parents=True, exist_ok=True)
    total = 0
    try:
        with path.open("wb") as destination:
            while chunk := file.file.read(1024 * 1024):
                if total == 0 and not video_header_valid(chunk[:32], suffix):
                    raise HTTPException(
                        422,
                        "The file contents do not match a supported video. Export a real video from your camera or editor and try again.",
                    )
                total += len(chunk)
                if accounts.subject.get() and total > cloud_library.MAX_SOURCE:
                    raise HTTPException(413, "Synced footage must be 50 MiB or less.")
                if total > MAX_UPLOAD:
                    raise HTTPException(413, "Choose a video smaller than 500 MB.")
                destination.write(chunk)
        if total == 0:
            raise HTTPException(422, "The video file is empty.")
        from engine.studio.editor_media import normalize_browser_video, probe_media

        try:
            # A valid container header alone does not mean the file can play.
            # Validate video contents before registering a Library item.
            metadata = probe_media(path)
            if metadata["media_type"] != "video":
                raise ValueError(
                    "This file contains no video. Choose a video file to add to your Library."
                )
            path = normalize_browser_video(path)
        except (ValueError, OSError, subprocess.SubprocessError) as exc:
            raise HTTPException(
                422,
                str(exc)
                if isinstance(exc, ValueError)
                else "This video could not be read. Try another MP4, MOV, or WebM file.",
            ) from None
        asset = {
            "id": str(uuid4()),
            "clip_id": clip_id,
            "kind": "source",
            "path": str(db.resolve_data_path(path).relative_to(db.workspace_dir())),
            "created_at": db.now(),
        }
        with db.connect() as conn:
            conn.execute(
                "INSERT INTO clips(id,url,channel_name,title,license_status,workflow_status,discovery_mode,created_at) VALUES (?,?,?,?,?,?,?,?)",
                (
                    clip_id,
                    "",
                    "Your footage",
                    title.strip() or Path(file.filename or "My video").stem[:1000],
                    "owned",
                    "downloaded",
                    "upload",
                    db.now(),
                ),
            )
            conn.execute(
                "INSERT INTO assets (id,clip_id,kind,path,created_at) VALUES (:id,:clip_id,:kind,:path,:created_at)",
                asset,
            )
            cloud_library.queue_source(conn, clip_id, path)
        if original_path != path:
            original_path.unlink(missing_ok=True)
    except BaseException:
        original_path.unlink(missing_ok=True)
        path.unlink(missing_ok=True)
        try:
            original_path.parent.rmdir()
        except OSError:
            pass
        raise
    finally:
        file.file.close()
    cloud_library.sync()
    return clip_detail(clip_id)


@router.post("/clips/{clip_id}/enrich")
def enrich_clip(clip_id: str):
    clip = db.get_clip(clip_id)
    if not clip["video_id"]:
        raise HTTPException(
            400, "Your own uploaded footage does not need a YouTube license lookup."
        )
    if not is_youtube_clip(clip):
        raise HTTPException(
            400,
            "YouTube statistics and license lookup is available only for YouTube clips. Instagram keeps the statistics collected by Scout.",
        )
    enrich_clips([clip_id], strict=True)
    return db.get_clip(clip_id)


@router.post("/clips/{clip_id}/download")
def download(clip_id: str, background_tasks: BackgroundTasks):
    job, claimed = media.claim_download(clip_id)
    if claimed:
        background_tasks.add_task(media.download_job, job["id"], clip_id)
    return job


@router.post("/clips/{clip_id}/transcribe")
def transcribe(
    clip_id: str,
    background_tasks: BackgroundTasks,
    body: TranscribeInput = Body(default=TranscribeInput()),
):
    db.require_editable(clip_id)
    _, path = media.get_source(clip_id)
    if not media.tool_available("faster_whisper"):
        raise HTTPException(
            503,
            "Transcription needs optional faster-whisper and a local base/small model. See the setup guide. Nothing was downloaded.",
        )
    job = db.new_job("transcribe", clip_id, unique_active=True)
    background_tasks.add_task(
        media.transcribe_job, job["id"], clip_id, path, body.model
    )
    return job


@router.post("/clips/{clip_id}/extract-script")
def extract_script(
    clip_id: str,
    background_tasks: BackgroundTasks,
    body: ExtractScriptInput = Body(default=ExtractScriptInput()),
):
    # Text extraction is independent of permission to download or reuse footage.
    db.get_clip(clip_id)
    job = db.new_job("extract-script", clip_id, unique_active=True)
    background_tasks.add_task(
        script_extraction.extract_script_job,
        job["id"],
        clip_id,
        body.provider,
        body.replace_existing,
    )
    return job


@router.put("/clips/{clip_id}/transcript")
def save_transcript(clip_id: str, transcript: TranscriptInput):
    db.require_editable(clip_id)
    value = transcript.model_dump()
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO transcripts(clip_id,text,words) VALUES(?,?,?) ON CONFLICT(clip_id) DO UPDATE SET text=excluded.text,words=excluded.words",
            (clip_id, value["text"], json.dumps(value["words"])),
        )
        conn.execute(
            "UPDATE clips SET workflow_status='transcribed' WHERE id=?", (clip_id,)
        )
    return value


@router.get("/jobs/{job_id}")
def job_detail(job_id: str):
    return db.get_job(job_id)


@router.get("/jobs/{job_id}/events")
async def job_events(job_id: str, request: Request):
    await run_in_threadpool(db.get_job, job_id)

    async def stream():
        previous = None
        while not await request.is_disconnected():
            job = await run_in_threadpool(db.get_job, job_id)
            payload = json.dumps(job)
            if payload != previous:
                yield f"data: {payload}\n\n"
                previous = payload
            else:
                yield ": keep-alive\n\n"
            if job["status"] in {"completed", "failed"}:
                break
            await asyncio.sleep(0.5)

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.get("/assets/{asset_id}")
def serve_asset(asset_id: str):
    asset = db.get_asset(asset_id)
    if asset["clip_id"] and asset["kind"] in {
        "source",
        "export",
        "video",
        "voiceover",
        "music",
        "audio",
        "vocals",
        "instrumental",
    }:
        db.require_editable(asset["clip_id"])
    path = db.resolve_data_path(asset["path"])
    if not path.is_file():
        raise HTTPException(404, "The file is missing from your data folder.")
    mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    return FileResponse(
        path,
        media_type=mime,
        filename=path.name,
        content_disposition_type="inline"
        if mime.startswith(("video/", "audio/"))
        else "attachment",
        headers={"X-Content-Type-Options": "nosniff"},
    )


@router.get("/settings")
def settings():
    return db.public_settings()


@router.put("/settings")
def update_settings(patch: SettingsPatch):
    values = patch.model_dump(exclude_unset=True, exclude_none=True)
    with db.connect() as conn:
        for key, value in values.items():
            conn.execute(
                "INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, db.setting_value(key, value)),
            )
    return db.public_settings()
