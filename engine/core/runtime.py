"""Identify a running engine without depending on Git or exposing local paths."""

from datetime import datetime, timezone
from hashlib import sha256
import os
import sys
from pathlib import Path


ENGINE_ROOT = Path(__file__).resolve().parents[1]
STARTED_AT = datetime.now(timezone.utc).isoformat()


def source_revision() -> str:
    digest = sha256()
    for path in sorted(ENGINE_ROOT.rglob("*.py")):
        relative = path.relative_to(ENGINE_ROOT)
        if "tests" in relative.parts or path.name.startswith("test_"):
            continue
        digest.update(relative.as_posix().encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()[:16]


def desktop_revision():
    try:
        return sha256(
            (ENGINE_ROOT.parent / "desktop-release.json").read_bytes()
        ).hexdigest()[:16]
    except FileNotFoundError:
        return None


LOADED_DESKTOP_REVISION = desktop_revision()
LOADED_REVISION = source_revision()


def workspace_id(path):
    """Identify this computer's active store without disclosing its path."""
    return sha256(os.fsencode(os.path.normcase(Path(path).resolve()))).hexdigest()


def status(desktop_challenge=None, server_address=None) -> dict:
    from . import db

    try:
        disk_revision = source_revision()
    except OSError:
        disk_revision = None
    data = {
        "started_at": STARTED_AT,
        "workspace_id": workspace_id(db.DATA_DIR),
        "owner_uid": os.getuid() if hasattr(os, "getuid") else None,
        "loaded_revision": LOADED_REVISION,
        "desktop_revision": LOADED_DESKTOP_REVISION,
        "disk_revision": disk_revision,
        "restart_required": (
            disk_revision is not None and disk_revision != LOADED_REVISION
        )
        or desktop_revision() != LOADED_DESKTOP_REVISION,
    }
    if (
        desktop_challenge
        and sys.platform in {"win32", "darwin"}
        and server_address
        and len(server_address) == 2
        and isinstance(server_address[1], int)
    ):
        # Use the ASGI socket endpoint, not the client-controlled Host header.
        data["desktop_port"] = server_address[1]
        from engine.desktop_platform import owner_proof

        signature = owner_proof(desktop_challenge, data)
        if signature:
            data["owner_proof"] = signature
    return data
