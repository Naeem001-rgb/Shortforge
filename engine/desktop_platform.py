"""OS integration used only by ShortForge on the local desktop."""

from functools import lru_cache
from hashlib import sha256
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import stat
import subprocess
import sys
from tempfile import NamedTemporaryFile

from . import file_lock

CHALLENGE_HEADER = "X-ShortForge-Desktop-Challenge"


def state_dir():
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData/Local")
        folder = base / "ShortForge/desktop"
    elif sys.platform == "darwin":
        folder = Path.home() / "Library/Application Support/ShortForge/desktop"
    else:
        base = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
        folder = base / "shortforge/desktop"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = folder.lstat()
    if (
        not stat.S_ISDIR(info.st_mode)
        or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    ):
        raise RuntimeError(
            "ShortForge could not use its private startup folder. Check your account’s file permissions."
        )
    if os.name != "nt":
        if info.st_uid != os.getuid():
            raise RuntimeError(
                "ShortForge’s startup folder belongs to a different user."
            )
        folder.chmod(0o700)
    return folder


def open_state_file(path, flags):
    try:
        info = path.lstat()
    except FileNotFoundError:
        pass
    else:
        if (
            not stat.S_ISREG(info.st_mode)
            or getattr(info, "st_file_attributes", 0)
            & stat.FILE_ATTRIBUTE_REPARSE_POINT
        ):
            raise OSError("Invalid desktop state file")
    fd = os.open(
        path, flags | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0), 0o600
    )
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or (
        os.name != "nt" and info.st_uid != os.getuid()
    ):
        os.close(fd)
        raise OSError("Invalid desktop state file")
    return fd


@lru_cache(maxsize=4)
def _owner_key(folder):
    # The nonce proof is between the desktop executable and its own engine.
    # Browser sessions, the install, library copies and backups never receive this key.
    keyfile = folder / "instance.key"
    with os.fdopen(
        open_state_file(folder / "instance.lock", os.O_CREAT | os.O_RDWR), "r+b"
    ) as guard:
        file_lock.lock(guard)
        try:
            fd = open_state_file(keyfile, os.O_RDONLY)
        except FileNotFoundError:
            key = secrets.token_bytes(32)
            sealed = key
            if os.name == "nt":
                from .core.private_storage import _windows_protect

                sealed = _windows_protect(key)
            pending = None
            try:
                with NamedTemporaryFile(dir=folder, delete=False) as output:
                    pending = Path(output.name)
                    output.write(sealed)
                    output.flush()
                    os.fsync(output.fileno())
                os.replace(pending, keyfile)
            finally:
                if pending is not None:
                    pending.unlink(missing_ok=True)
            return key
        with os.fdopen(fd, "rb") as stream:
            value = stream.read(16385)
        if len(value) > 16384:
            raise RuntimeError("The desktop identity could not be verified.")
        if os.name == "nt":
            from .core.private_storage import _windows_protect

            value = _windows_protect(value, decrypt=True)
        if len(value) != 32:
            raise RuntimeError("The desktop identity could not be verified.")
        return value


def owner_proof(challenge, metadata):
    if not isinstance(challenge, str) or not re.fullmatch(r"[0-9a-f]{64}", challenge):
        return ""
    fields = {k: v for k, v in metadata.items() if k != "owner_proof"}
    body = json.dumps(
        ["shortforge-desktop-1", challenge, fields],
        separators=(",", ":"),
        sort_keys=True,
        allow_nan=False,
    ).encode()
    return hmac.new(_owner_key(state_dir()), body, sha256).hexdigest()


def verified_owner(challenge, metadata):
    supplied = metadata.get("owner_proof")
    if not isinstance(supplied, str) or not re.fullmatch(r"[a-f0-9]{64}", supplied):
        return False
    return hmac.compare_digest(supplied, owner_proof(challenge, metadata))


def open_url(url):
    if sys.platform == "win32":
        os.startfile(url, "open")
        return True
    command = "/usr/bin/open" if sys.platform == "darwin" else "xdg-open"
    opener = subprocess.Popen(
        [command, url], stdin=subprocess.DEVNULL, start_new_session=True
    )
    try:
        return opener.wait(timeout=0.5) == 0
    except subprocess.TimeoutExpired:
        return True  # Some xdg-open implementations stay alive with the browser.


def _win_folder():
    import ctypes
    from ctypes import wintypes

    class FolderInfo(ctypes.Structure):
        _fields_ = [
            ("owner", wintypes.HWND),
            ("root", ctypes.c_void_p),
            ("name", wintypes.LPWSTR),
            ("title", wintypes.LPCWSTR),
            ("flags", wintypes.UINT),
            ("callback", ctypes.c_void_p),
            ("param", wintypes.LPARAM),
            ("image", ctypes.c_int),
        ]

    ole = ctypes.WinDLL("ole32")
    shell = ctypes.WinDLL("shell32")
    ole.CoInitializeEx.argtypes = [ctypes.c_void_p, wintypes.DWORD]
    ole.CoInitializeEx.restype = ctypes.c_long
    ole.CoTaskMemFree.argtypes = [ctypes.c_void_p]
    ole.CoTaskMemFree.restype = None
    ole.CoUninitialize.argtypes = []
    ole.CoUninitialize.restype = None
    shell.SHBrowseForFolderW.argtypes = [ctypes.POINTER(FolderInfo)]
    shell.SHBrowseForFolderW.restype = ctypes.c_void_p
    shell.SHGetPathFromIDListEx.argtypes = [
        ctypes.c_void_p,
        wintypes.LPWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
    ]
    shell.SHGetPathFromIDListEx.restype = wintypes.BOOL
    initialized = ole.CoInitializeEx(None, 2)  # apartment-threaded dialog
    if initialized < 0:
        raise RuntimeError("Windows could not open the folder picker.")
    item = None
    try:
        name = ctypes.create_unicode_buffer(260)
        info = FolderInfo(
            None,
            None,
            ctypes.cast(name, wintypes.LPWSTR),
            "Choose your previous ShortForge project or data folder",
            0x51,
            None,
            0,
            0,
        )
        item = shell.SHBrowseForFolderW(ctypes.byref(info))
        if not item:
            return None
        selected = ctypes.create_unicode_buffer(32768)
        if not shell.SHGetPathFromIDListEx(item, selected, len(selected), 0):
            raise RuntimeError("Choose a folder on this computer or a mounted drive.")
        return Path(selected.value)
    finally:
        if item:
            ole.CoTaskMemFree(item)
        ole.CoUninitialize()


def pick_folder():
    if sys.platform == "win32":
        return _win_folder()
    if sys.platform == "darwin":
        args = [
            "/usr/bin/osascript",
            "-e",
            "try",
            "-e",
            'return POSIX path of (choose folder with prompt "Choose your previous ShortForge project or data folder")',
            "-e",
            "on error number -128",
            "-e",
            'return ""',
            "-e",
            "end try",
        ]
    else:
        tool = shutil.which("zenity")
        if not tool:
            raise RuntimeError(
                "ShortForge could not open the folder picker. Repair the desktop installation and try again."
            )
        args = [
            tool,
            "--file-selection",
            "--directory",
            "--title=Choose your previous ShortForge project or data folder",
        ]
    result = subprocess.run(
        args,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        encoding="utf-8",
        check=False,
    )
    if (sys.platform != "darwin" and result.returncode == 1) or (
        result.returncode == 0 and not result.stdout.strip()
    ):
        return None
    if result.returncode:
        raise RuntimeError(
            "The folder picker could not open. Open ShortForge from the desktop and try again."
        )
    selected = Path(result.stdout.removesuffix("\n"))
    if not selected.is_absolute():
        raise RuntimeError(
            "Choose the full folder containing your previous ShortForge library."
        )
    return selected


def message(text, informational=False):
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        box = ctypes.WinDLL("user32").MessageBoxW
        box.argtypes = [
            wintypes.HWND,
            wintypes.LPCWSTR,
            wintypes.LPCWSTR,
            wintypes.UINT,
        ]
        box.restype = ctypes.c_int
        box(None, text, "ShortForge", 0x10000 | (0x40 if informational else 0x10))
    elif sys.platform == "darwin":
        kind = "informational" if informational else "critical"
        subprocess.Popen(
            [
                "/usr/bin/osascript",
                "-e",
                "on run argv",
                "-e",
                f'display alert "ShortForge" message (item 1 of argv) as {kind} buttons {{"OK"}} default button "OK"',
                "-e",
                "end run",
                "--",
                text,
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    elif os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"):
        if executable := shutil.which("zenity"):
            subprocess.Popen(
                [
                    executable,
                    "--info" if informational else "--error",
                    "--title=ShortForge",
                    "--no-markup",
                    "--text",
                    text,
                ]
            )
        elif executable := shutil.which("notify-send"):
            subprocess.run(
                [executable, "--app-name=ShortForge", "ShortForge", text], check=False
            )


def preparing():
    if sys.platform == "darwin":
        subprocess.Popen(
            [
                "/usr/bin/osascript",
                "-e",
                'display notification "ShortForge is checking and copying your saved files." with title "Preparing your library"',
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    elif sys.platform == "linux" and (
        os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")
    ):
        if executable := shutil.which("notify-send"):
            subprocess.Popen(
                [
                    executable,
                    "--app-name=ShortForge",
                    "Preparing your ShortForge library",
                    "ShortForge is checking and copying your saved files. Large libraries can take several minutes.",
                ],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
