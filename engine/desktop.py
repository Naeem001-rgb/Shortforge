"""Open the installed ShortForge Library from the desktop app menu or Scout."""

from contextlib import contextmanager
from enum import Enum, auto
from http.client import HTTPConnection, HTTPException
import json
import os
import re
from pathlib import Path
import secrets
import subprocess
import sys
import time
from threading import Timer

from engine import desktop_platform, file_lock
from engine.desktop_platform import open_state_file, state_dir
from engine.desktop_service import ALREADY_STARTING
from engine.core.runtime import LOADED_DESKTOP_REVISION, workspace_id
from engine.installation import (
    choose_workspace,
    selected_workspace,
    workspace_migrating,
)

ROOT = Path(__file__).resolve().parents[1]
HOST, PORT = "127.0.0.1", 8787
LIBRARY = f"http://{HOST}:{PORT}/?view=library"
START_SECONDS = 45
DUPLICATE_CLICK_SECONDS = 2


class StartupError(Exception):
    """A startup problem that can be shown directly to the app's owner."""


class RestartNeeded(StartupError):
    """Saved changes take effect after the current app finishes."""


class Probe(Enum):
    STOPPED = auto()
    STARTING = auto()
    READY = auto()
    UPDATE = auto()
    DIFFERENT_LIBRARY = auto()
    OCCUPIED = auto()


def _foreign_listener(table=Path("/proc/net/tcp")):
    # Linux records the listening socket's owner independently of the HTTP reply.
    candidates = {f"0100007F:{PORT:04X}", f"00000000:{PORT:04X}"}
    try:
        with table.open() as lines:
            for line in lines:
                fields = line.split()
                if len(fields) > 7 and fields[1] in candidates and fields[3] == "0A":
                    if int(fields[7]) != os.getuid():
                        return True
    except (OSError, ValueError):
        pass
    return False


def probe():
    connection = HTTPConnection(HOST, PORT, timeout=0.8)
    challenge = secrets.token_hex(32) if sys.platform in {"win32", "darwin"} else None
    headers = {"Accept": "application/json"}
    if challenge:
        headers[desktop_platform.CHALLENGE_HEADER] = challenge
    try:
        connection.request("GET", "/api/health", headers=headers)
        response = connection.getresponse()
        if (
            response.status != 200
            or response.headers.get_content_type() != "application/json"
        ):
            return Probe.OCCUPIED
        payload = json.loads(response.read(16385))
        if not isinstance(payload, dict) or (
            sys.platform == "linux" and _foreign_listener()
        ):
            return Probe.OCCUPIED
        runtime = payload.get("runtime")
        if challenge and (
            not isinstance(runtime, dict)
            or runtime.get("desktop_port") != PORT
            or not desktop_platform.verified_owner(challenge, runtime)
        ):
            return Probe.OCCUPIED
        if (
            LOADED_DESKTOP_REVISION
            and payload.get("application") is None
            and payload.get("status") == "ok"
            and isinstance(runtime, dict)
            and runtime.get("started_at")
            and re.fullmatch(r"[0-9a-f]{16}", str(runtime.get("loaded_revision", "")))
        ):
            return Probe.UPDATE
        if (
            payload.get("application") == "shortforge"
            and payload.get("status") == "ok"
            and isinstance(runtime, dict)
            and (os.name == "nt" or runtime.get("owner_uid") == os.getuid())
            and runtime.get("started_at")
        ):
            if LOADED_DESKTOP_REVISION and (
                runtime.get("desktop_revision") != LOADED_DESKTOP_REVISION
                or runtime.get("restart_required")
            ):
                return Probe.UPDATE
            if LOADED_DESKTOP_REVISION and runtime.get("workspace_id") != workspace_id(
                os.getenv("SHORTFORGE_DATA_DIR") or selected_workspace()
            ):
                return Probe.DIFFERENT_LIBRARY
            return Probe.READY
        return Probe.OCCUPIED
    except ConnectionRefusedError:
        return Probe.STOPPED
    except TimeoutError:
        return Probe.STARTING
    except (OSError, HTTPException, ValueError, RecursionError):
        return Probe.OCCUPIED
    finally:
        connection.close()


@contextmanager
def startup_lock(folder):
    fd = open_state_file(folder / "open.lock", os.O_RDWR | os.O_CREAT)
    with os.fdopen(fd, "r+", encoding="ascii") as handle:
        deadline = time.monotonic() + START_SECONDS + 10
        while not file_lock.try_lock(handle):
            if (
                time.monotonic() >= deadline
                and LOADED_DESKTOP_REVISION
                and workspace_migrating()
            ):
                deadline = time.monotonic() + START_SECONDS + 10
            if time.monotonic() >= deadline:
                raise StartupError(
                    "ShortForge is taking longer to start. Wait a moment, then open it again."
                )
            time.sleep(0.1)
        yield handle


def start_engine(folder):
    log = folder / "engine.log"
    lease_fd = open_state_file(folder / "engine.lock", os.O_CREAT | os.O_RDWR)
    with os.fdopen(lease_fd, "r+b") as lease:
        if not file_lock.try_lock(lease):
            return None
        if log.exists() and not log.is_symlink() and log.stat().st_size >= 1024 * 1024:
            log.replace(log.with_suffix(".previous.log"))
        fd = open_state_file(log, os.O_WRONLY | os.O_APPEND | os.O_CREAT)
        with os.fdopen(fd, "ab") as output:
            if os.name == "nt":
                # Windows byte-range locks belong to the process, not the handle.
                # The child service acquires its own lease before loading the engine.
                file_lock.unlock(lease)
                args = [
                    sys.executable,
                    "-IB" if LOADED_DESKTOP_REVISION else "-B",
                    "-m",
                    "engine.desktop_service",
                ]
                options = {
                    "creationflags": subprocess.CREATE_NO_WINDOW
                    | subprocess.CREATE_NEW_PROCESS_GROUP
                }
            else:
                args = [
                    sys.executable,
                    *(
                        ["-IB"]
                        if sys.platform == "darwin" and LOADED_DESKTOP_REVISION
                        else []
                    ),
                    "-m",
                    "engine",
                ]
                options = {"start_new_session": True, "pass_fds": (lease.fileno(),)}
            return subprocess.Popen(
                args,
                cwd=ROOT,
                stdin=subprocess.DEVNULL,
                stdout=output,
                stderr=subprocess.STDOUT,
                **options,
            )


def ensure_ready(folder, interactive=True):
    started = time.monotonic()
    deadline = started + START_SECONDS
    next_migration_check = started + min(2, START_SECONDS / 2)
    notified = False
    child = None
    while True:
        status = probe()
        if status is Probe.READY:
            return
        if status is Probe.DIFFERENT_LIBRARY:
            raise RestartNeeded(
                "Your library selection has been saved. Finish your work in the open library, then restart your computer and open ShortForge to use the selected library."
            )
        if status is Probe.UPDATE:
            raise RestartNeeded(
                "An earlier version of ShortForge is still running. Finish and save your current edits, "
                "then restart your computer and open ShortForge from your desktop to use the update."
            )
        if status is Probe.OCCUPIED:
            raise StartupError(
                "Another app is using ShortForge’s local address (port 8787). "
                "Close that app, then open ShortForge again."
            )
        if child is not None and child.poll() == ALREADY_STARTING:
            child = None
        if child is not None and child.poll() is not None:
            raise StartupError(
                f"ShortForge could not start. Open it again or share the startup log at {folder / 'engine.log'} with support."
            )
        if status is Probe.STOPPED and child is None:
            child = start_engine(folder)
        now = time.monotonic()
        if LOADED_DESKTOP_REVISION and now >= next_migration_check:
            if workspace_migrating():
                deadline = now + START_SECONDS
                if interactive and not notified:
                    preparing_notice()
                    notified = True
            next_migration_check = now + min(1, START_SECONDS / 2)
        if time.monotonic() >= deadline:
            raise StartupError(
                f"ShortForge is still starting. Try opening it again in a moment. Its startup log is at {folder / 'engine.log'}."
            )
        time.sleep(0.15)


def open_library():
    try:
        opened = desktop_platform.open_url(LIBRARY)
    except OSError:
        opened = False
    if not opened:
        raise StartupError(
            f"Your Library is ready. Open {LIBRARY} in your usual browser."
        )


def activate(background=False):
    folder = state_dir()
    with startup_lock(folder) as handle:
        ensure_ready(folder, interactive=not background)
        if background:
            return
        # A double-click or two simultaneous protocol activations open one tab.
        try:
            previous_open = float(handle.read(64))
        except ValueError:
            previous_open = 0
        now = time.monotonic()
        if previous_open and 0 <= now - previous_open < DUPLICATE_CLICK_SECONDS:
            return
        open_library()
        handle.seek(0)
        handle.truncate()
        handle.write(str(time.monotonic()))


def preparing_notice():
    try:
        desktop_platform.preparing()
    except OSError:
        pass


def pick_previous_folder():
    return desktop_platform.pick_folder()


def change_workspace(previous):
    if not LOADED_DESKTOP_REVISION:
        raise StartupError(
            "Choose a previous library from the installed ShortForge desktop app."
        )
    selection = pick_previous_folder() if previous else None
    if previous and selection is None:
        return False
    notice = Timer(3, preparing_notice)
    notice.daemon = True
    notice.start()
    try:
        choose_workspace(selection)
    except (ValueError, RuntimeError) as exc:
        raise StartupError(str(exc)) from exc
    except OSError as exc:
        raise StartupError(
            "ShortForge could not copy that library. Check that the folder is readable and your laptop has enough free space, then try again."
        ) from exc
    finally:
        notice.cancel()
    return True


def show_error(message, *, informational=False):
    if sys.stderr is not None:
        print(message, file=sys.stderr)
    try:
        desktop_platform.message(message, informational=informational)
    except OSError:
        pass


def report_failure(message, background):
    if not background:
        show_error(message)
        return
    if sys.stderr is not None:
        print(message, file=sys.stderr)
    # Automatic login startup must not leave a hidden process waiting on a modal.
    try:
        fd = open_state_file(
            state_dir() / "startup.log", os.O_CREAT | os.O_APPEND | os.O_WRONLY
        )
        with os.fdopen(fd, "ab") as output:
            if os.fstat(fd).st_size > 65536:
                output.truncate(0)
            output.write((message + "\n").encode("utf-8", errors="replace"))
    except (OSError, RuntimeError):
        pass


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if args not in (
        [],
        ["shortforge://library"],
        ["shortforge://library/"],
        ["--background"],
        ["--choose-library"],
        ["--default-library"],
    ):
        show_error(
            "ShortForge could not open this link. Use your ShortForge app icon to open your library."
        )
        return 2
    try:
        if args in (
            ["--choose-library"],
            ["--default-library"],
        ) and not change_workspace(args == ["--choose-library"]):
            return 0
        activate(background=args == ["--background"])
    except RestartNeeded as exc:
        if args != ["--background"]:
            show_error(str(exc), informational=True)
        return 0
    except (StartupError, RuntimeError) as exc:
        report_failure(str(exc), args == ["--background"])
        return 1
    except (OSError, subprocess.SubprocessError):
        report_failure(
            "ShortForge could not finish starting. Check that your account can write to its startup folder, then open it again.",
            args == ["--background"],
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
