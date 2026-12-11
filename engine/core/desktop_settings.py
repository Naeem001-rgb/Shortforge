"""The installed desktop app's opt-in, per-user login preference."""

import os
import plistlib
from pathlib import Path
import shutil
import sys
from tempfile import NamedTemporaryFile
from threading import Lock
from xml.parsers.expat import ExpatError

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, StrictBool

from .security import dashboard_origins

router = APIRouter(prefix="/api/desktop")
ROOT = Path(__file__).resolve().parents[2]
_lock = Lock()
MARKER = "X-ShortForge-Managed=true"


def executable():
    if (
        sys.platform not in {"linux", "darwin", "win32"}
        or not (ROOT / "desktop-release.json").is_file()
    ):
        return None
    cmd = os.environ.get("SHORTFORGE_DESKTOP_EXECUTABLE")
    if not cmd and sys.platform == "linux":
        cmd = shutil.which("shortforge")
    if (
        not cmd
        or not os.path.isabs(cmd)
        or not Path(cmd).is_file()
        or not os.access(cmd, os.X_OK)
    ):
        return None
    return Path(cmd)


MAC_LABEL = "io.github.Naeem001-rgb.ShortForge.login"
MAC_COMMENT = "Managed by ShortForge's desktop startup preference"
WINDOWS_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
WINDOWS_RUN_NAME = "ShortForge"


def entry_path():
    if sys.platform == "darwin":
        return Path.home() / "Library/LaunchAgents" / (MAC_LABEL + ".plist")
    return (
        Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
        / "autostart"
        / "shortforge-autostart.desktop"
    )


def entry_contents(command):
    # Desktop entries unescape strings once, then apply Exec's quoting rules.
    raw = str(command)
    if any(ord(c) < 32 for c in raw):
        raise ValueError("Invalid installation path")
    escaped = (
        raw.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("$", "\\$")
        .replace("`", "\\`")
        .replace("%", "%%")
    )
    escaped = escaped.replace("\\", "\\\\")
    try_exec = raw.replace("\\", "\\\\")
    return f"""[Desktop Entry]
Type=Application
Name=ShortForge
Icon=shortforge
Exec="{escaped}" --background
TryExec={try_exec}
Terminal=false
{MARKER}
"""


def current_entry(path):
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise HTTPException(
            409,
            "Manage ShortForge startup in your desktop’s Startup Applications settings.",
        )
    if not path.exists():
        return None
    lines = set(path.read_text(encoding="utf-8").splitlines())
    if MARKER not in lines:
        raise HTTPException(
            409,
            "A custom ShortForge startup entry already exists. Manage it in Startup Applications.",
        )
    return lines


def mac_entry(path):
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise HTTPException(
            409, "Manage the existing ShortForge login item in System Settings."
        )
    if not path.exists():
        return None
    try:
        with path.open("rb") as file:
            entry = plistlib.load(file)
    except (ValueError, TypeError, ExpatError, plistlib.InvalidFileException) as exc:
        raise HTTPException(
            409, "Manage the existing ShortForge login item in System Settings."
        ) from exc
    if (
        not isinstance(entry, dict)
        or entry.get("Label") != MAC_LABEL
        or entry.get("Comment") != MAC_COMMENT
    ):
        raise HTTPException(
            409, "Manage the existing ShortForge login item in System Settings."
        )
    return entry


def windows_run(command, enabled=None):
    import winreg

    raw = str(command)
    if '"' in raw or any(ord(ch) < 32 for ch in raw):
        raise ValueError("Invalid installation path")
    desired = f'"{raw}" --background'
    access = winreg.KEY_QUERY_VALUE | (
        winreg.KEY_SET_VALUE if enabled is not None else 0
    )
    try:
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, WINDOWS_RUN_KEY, 0, access)
    except FileNotFoundError:
        if not enabled:
            return False
        key = winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, WINDOWS_RUN_KEY, 0, access)
    with key:
        try:
            value, kind = winreg.QueryValueEx(key, WINDOWS_RUN_NAME)
        except FileNotFoundError:
            value, kind = None, None
        if value is not None and (
            kind != winreg.REG_SZ
            or not isinstance(value, str)
            or value.casefold() != desired.casefold()
        ):
            raise HTTPException(
                409,
                "Manage the existing ShortForge login item in Windows Startup Apps.",
            )
        if enabled is True:
            if len(desired) > 260:
                raise ValueError("Windows login command exceeds the Run key limit")
            winreg.SetValueEx(key, WINDOWS_RUN_NAME, 0, winreg.REG_SZ, desired)
        elif enabled is False and value is not None:
            winreg.DeleteValue(key, WINDOWS_RUN_NAME)
        return value is not None if enabled is None else enabled


def preference(command, enabled=None):
    if sys.platform == "win32":
        return windows_run(command, enabled)
    target = entry_path()
    if sys.platform == "darwin":
        entry = mac_entry(target)
        if enabled is None:
            return bool(entry and entry.get("RunAtLoad") and not entry.get("Disabled"))
        content = plistlib.dumps(
            {
                "Label": MAC_LABEL,
                "Comment": MAC_COMMENT,
                "ProgramArguments": [str(command), "--background"],
                "RunAtLoad": True,
                "ProcessType": "Background",
            }
        )
    else:
        lines = current_entry(target)
        if enabled is None:
            return bool(
                lines
                and "Hidden=true" not in lines
                and "X-GNOME-Autostart-enabled=false" not in lines
            )
        content = entry_contents(command).encode("utf-8")
    if not enabled:
        target.unlink(missing_ok=True)
        return False
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with NamedTemporaryFile(dir=target.parent, delete=False) as output:
            temporary = Path(output.name)
            output.write(content)
            output.flush()
            os.fsync(output.fileno())
        temporary.replace(target)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return True


class Preference(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: StrictBool


@router.get("/start-at-login")
def login_preference():
    command = executable()
    if not command:
        return {"available": False, "enabled": False}
    try:
        with _lock:
            enabled = preference(command)
    except (OSError, UnicodeError) as exc:
        raise HTTPException(
            503, "ShortForge could not read your startup preference."
        ) from exc
    return {"available": True, "enabled": enabled, "platform": sys.platform}


@router.put("/start-at-login")
def set_login_preference(body: Preference, request: Request):
    command = executable()
    if not command:
        raise HTTPException(
            404, "Start at login is available in the installed desktop app."
        )
    if request.state.account_client["origin"] not in dashboard_origins():
        raise HTTPException(
            403, "Change startup preferences in the ShortForge dashboard."
        )
    try:
        with _lock:
            preference(command, body.enabled)
    except (OSError, ValueError) as exc:
        raise HTTPException(
            503, "ShortForge could not save your startup preference. Try again."
        ) from exc
    return {"available": True, "enabled": body.enabled, "platform": sys.platform}
