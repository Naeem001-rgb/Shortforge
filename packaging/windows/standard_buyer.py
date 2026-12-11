"""Disposable standard-user Windows acceptance worker. Run through standard_user.ps1."""

import argparse
import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import secrets
import socket
import struct
import subprocess
import sys
import time


PORT = 8787


class CheckError(RuntimeError):
    """Only known diagnostic messages from this test may enter its report."""


def os_query(script, **values):
    # Query Windows locally as this user; return a deliberately small record.
    command = (
        Path(os.environ["SystemRoot"])
        / "System32/WindowsPowerShell/v1.0/powershell.exe"
    )
    command_text = (
        "$ErrorActionPreference='Stop'; [Console]::OutputEncoding=[Text.UTF8Encoding]::new($false); "
        + script.strip()
        + " | ConvertTo-Json -Compress"
    )
    result = subprocess.run(
        [
            str(command),
            "-NoLogo",
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            command_text,
        ],
        env={**os.environ, **values},
        capture_output=True,
        timeout=25,
    )
    if result.returncode:
        raise CheckError(f"Local Windows identity query failed ({result.returncode}).")
    return json.loads(result.stdout.decode("utf-8-sig"))


def listener():
    """Read Windows' IPv4 listening-socket table, independently of the server."""
    get_table = ctypes.WinDLL("iphlpapi").GetExtendedTcpTable
    get_table.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(wintypes.DWORD),
        wintypes.BOOL,
        wintypes.ULONG,
        ctypes.c_int,
        wintypes.ULONG,
    ]
    get_table.restype = wintypes.DWORD
    size = wintypes.DWORD(0)
    for _ in range(4):
        buf = ctypes.create_string_buffer(size.value) if size.value else None
        code = get_table(
            buf, ctypes.byref(size), False, socket.AF_INET, 3, 0
        )  # TCP_TABLE_OWNER_PID_LISTENER
        if code == 122:
            continue
        if code:
            raise CheckError(f"Windows could not enumerate listeners ({code}).")
        count = struct.unpack_from("<I", buf)[0]
        pids = []
        for i in range(count):
            state, address, port, _, _, pid = struct.unpack_from("<6I", buf, 4 + i * 24)
            if state == 2 and socket.ntohs(port & 65535) == PORT:
                if address != int.from_bytes(socket.inet_aton("127.0.0.1"), "little"):
                    raise CheckError(
                        "A non-loopback process is occupying the test port."
                    )
                pids.append(pid)
        if len(pids) > 1:
            raise CheckError("The test port has multiple owners.")
        return pids[0] if pids else None
    raise CheckError("The Windows listener table kept changing.")


def _sid_text(pointer):
    api = ctypes.WinDLL("advapi32", use_last_error=True)
    free = ctypes.WinDLL("kernel32", use_last_error=True).LocalFree
    free.argtypes = [ctypes.c_void_p]
    text = wintypes.LPWSTR()
    fn = api.ConvertSidToStringSidW
    fn.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.LPWSTR)]
    if not fn(pointer, ctypes.byref(text)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return text.value
    finally:
        free(ctypes.cast(text, ctypes.c_void_p))


def file_owner_sid(path):
    api = ctypes.WinDLL("advapi32", use_last_error=True)
    free = ctypes.WinDLL("kernel32", use_last_error=True).LocalFree
    ptr = ctypes.c_void_p
    free.argtypes = [ptr]
    owner, descriptor = ptr(), ptr()
    fn = api.GetNamedSecurityInfoW
    fn.argtypes = [
        wintypes.LPCWSTR,
        ctypes.c_int,
        wintypes.DWORD,
        ctypes.POINTER(ptr),
        ptr,
        ptr,
        ptr,
        ctypes.POINTER(ptr),
    ]
    rc = fn(
        str(path), 1, 1, ctypes.byref(owner), None, None, None, ctypes.byref(descriptor)
    )
    if rc:
        raise ctypes.WinError(rc)
    try:
        return _sid_text(owner)
    finally:
        free(descriptor)


def owned_engine(pid, sid, stop=False):
    # A limited user can query its own listener via these kernel APIs even
    # when the runner's WMI service denies process control to secondary logons.
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    a = ctypes.WinDLL("advapi32", use_last_error=True)
    H, D, P = wintypes.HANDLE, wintypes.DWORD, ctypes.c_void_p
    k.OpenProcess.argtypes = [D, wintypes.BOOL, D]
    k.OpenProcess.restype = H
    k.CloseHandle.argtypes = [H]
    k.QueryFullProcessImageNameW.argtypes = [H, D, wintypes.LPWSTR, ctypes.POINTER(D)]
    k.TerminateProcess.argtypes = [H, wintypes.UINT]
    k.WaitForSingleObject.argtypes = [H, D]
    a.OpenProcessToken.argtypes = [H, D, ctypes.POINTER(H)]
    a.GetTokenInformation.argtypes = [H, ctypes.c_int, P, D, ctypes.POINTER(D)]
    process = k.OpenProcess(0x1000 | (0x100001 if stop else 0), False, pid)
    if not process:
        raise ctypes.WinError(ctypes.get_last_error())
    token = H()
    try:
        name = ctypes.create_unicode_buffer(32768)
        size = D(len(name))
        if not k.QueryFullProcessImageNameW(
            process, 0, name, ctypes.byref(size)
        ) or not a.OpenProcessToken(process, 8, ctypes.byref(token)):
            raise ctypes.WinError(ctypes.get_last_error())
        data = ctypes.create_string_buffer(512)
        length = D()
        if not a.GetTokenInformation(token, 1, data, len(data), ctypes.byref(length)):
            raise ctypes.WinError(ctypes.get_last_error())
        owner = _sid_text(ctypes.cast(data, ctypes.POINTER(P))[0])
        if (
            owner != sid
            or Path(name.value).resolve()
            != Path(sys.executable).with_name("python.exe").resolve()
        ):
            raise CheckError(
                "The listening process did not belong to the test user and installed engine."
            )
        if stop and (
            not k.TerminateProcess(process, 0)
            or k.WaitForSingleObject(process, 15000) != 0
        ):
            raise CheckError("The verified test engine did not stop.")
    finally:
        if token.value:
            k.CloseHandle(token)
        k.CloseHandle(process)


def open_and_check(workspace, sid, first, receipt):
    import httpx
    from engine import desktop
    from engine.core.runtime import workspace_id

    if listener() is not None:
        raise CheckError(
            "The test requires an unused port. No existing listener was stopped."
        )
    expected_hash = workspace_id(workspace)
    lock = workspace.parent / "desktop/open.lock"

    def open_time():
        try:
            return float(lock.read_bytes()[:64])
        except (OSError, ValueError):
            return 0

    previous = open_time()
    if previous and 0 <= time.monotonic() - previous < 3:
        time.sleep(3)
    receipt["stage"] = "registered ShellExecute activation"
    # CPython implements os.startfile with ShellExecuteW. There is no direct
    # executable, --background invocation, or replacement default browser here.
    os.startfile("shortforge://library", "open")
    deadline = time.monotonic() + 90
    pid = None
    with httpx.Client(
        base_url="http://127.0.0.1:8787", timeout=2, trust_env=False
    ) as http:
        while time.monotonic() < deadline:
            pid = listener()
            if pid:
                try:
                    reply = http.get("/api/health")
                    data = reply.json() if reply.status_code == 200 else {}
                except (httpx.HTTPError, ValueError):
                    data = {}
                if (
                    data.get("application") == "shortforge"
                    and data.get("status") == "ok"
                ):
                    break
            time.sleep(0.4)
        else:
            raise CheckError(
                "Protocol activation did not produce the installed engine in this user's session."
            )
        receipt["stage"] = "listener SID and default private workspace"
        owned_engine(pid, sid)
        try:
            if (
                data["runtime"].get("workspace_id") != expected_hash
                or desktop.probe() != desktop.Probe.READY
            ):
                raise CheckError(
                    "The engine's workspace or per-user desktop identity did not match."
                )
            if http.get("/api/clips").status_code not in (401, 403):
                raise CheckError("The signed-out process could read a private library.")
            receipt["stage"] = "default-browser handoff"
            deadline = time.monotonic() + 25
            while open_time() <= previous:
                if time.monotonic() >= deadline:
                    raise CheckError(
                        "Engine is ready, but Windows did not confirm the default-browser handoff in this logon session."
                    )
                time.sleep(0.25)
            receipt["stage"] = "save fixture" if first else "reopen saved fixture"
            from importlib.util import module_from_spec, spec_from_file_location

            spec = spec_from_file_location(
                "sf_acceptance_runtime", Path(__file__).with_name("check_runtime.py")
            )
            module = module_from_spec(spec)
            spec.loader.exec_module(module)
            module.check(
                argparse.Namespace(workspace=workspace, save=first, open_studio=False)
            )
            if not (workspace / "shortforge.db").is_file():
                raise CheckError(
                    "The default workspace database is missing from this user's profile."
                )
            receipt["stage"] = "verify saved database ownership"
            file_owner = file_owner_sid(workspace / "shortforge.db")
            if file_owner != sid:
                raise CheckError(
                    "The standard user does not own its workspace database."
                )
            receipt["cold_activations"] += 1
        finally:
            if listener() == pid:
                prior = sys.exc_info()[0]
                try:
                    owned_engine(pid, sid, stop=True)
                except (CheckError, OSError):
                    if prior is None:
                        raise


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--sid", required=True)
    parser.add_argument("--name", required=True)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    receipt = {"ok": False, "stage": "standard Windows logon", "cold_activations": 0}
    try:
        info = os_query(r"""
$id=[Security.Principal.WindowsIdentity]::GetCurrent();$p=Get-Process -Id $PID;
@{sid=$id.User.Value; name=$id.Name; admin=([Security.Principal.WindowsPrincipal]::new($id)).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator);
  adminGroup=(@($id.Groups | ForEach-Object {$_.Value}) -contains 'S-1-5-32-544');
  profile=[Environment]::ExpandEnvironmentVariables((Get-ItemPropertyValue -LiteralPath ("Registry::HKEY_LOCAL_MACHINE\SOFTWARE\Microsoft\Windows NT\CurrentVersion\ProfileList\"+$id.User.Value) -Name ProfileImagePath));
  local=[Environment]::GetFolderPath('LocalApplicationData','DoNotVerify');
  interactive=[Environment]::UserInteractive; session=$p.SessionId;
  explorer=[bool](@(Get-Process explorer -ErrorAction SilentlyContinue | Where-Object {$_.SessionId -eq $p.SessionId}).Count)}
""")
        receipt.update(
            session=info["session"],
            interactive=info["interactive"],
            explorer_in_session=info["explorer"],
        )
        if (
            info["sid"] != args.sid
            or info["name"].split("\\")[-1].lower() != args.name.lower()
            or info["admin"]
            or info["adminGroup"]
        ):
            raise CheckError("Expected a newly created ordinary Windows user.")
        profile = Path(info["profile"])
        if not profile.is_absolute() or not profile.is_dir():
            raise CheckError("Windows did not provision the standard user's profile.")
        # A non-interactive secondary logon can inherit its parent's environment.
        # Derive the new test session from its own SID's Windows profile record.
        local = Path(info["local"])
        if not local.is_absolute() or not local.is_relative_to(profile):
            local = profile / "AppData" / "Local"
        local.mkdir(parents=True, exist_ok=True)
        temp = local / "Temp"
        roaming = profile / "AppData" / "Roaming"
        temp.mkdir(exist_ok=True)
        roaming.mkdir(parents=True, exist_ok=True)
        os.environ.update(
            USERPROFILE=str(profile),
            LOCALAPPDATA=str(local),
            APPDATA=str(roaming),
            TEMP=str(temp),
            TMP=str(temp),
        )
        workspace = local / "ShortForge/workspace"
        if workspace.exists():
            raise CheckError(
                "The standard test profile already contains a ShortForge workspace."
            )
        for key in (
            "SHORTFORGE_DATA_DIR",
            "SHORTFORGE_LEGACY_DATA_DIR",
            "SHORTFORGE_PRIVATE_KEYS_DIR",
            "SHORTFORGE_PREVIOUS_DATA_DIR",
            "SUPABASE_URL",
            "SUPABASE_PUBLISHABLE_KEY",
        ):
            os.environ.pop(key, None)
        os.environ["SHORTFORGE_LOCAL_ONLY"] = "1"
        os.environ["SHORTFORGE_LOCAL_PASSWORD"] = secrets.token_urlsafe(32)
        for first in (True, False):
            open_and_check(workspace, args.sid, first, receipt)
        receipt.update(
            ok=True, stage="completed", standard_user=True, default_profile=True
        )
    except Exception as exc:
        receipt["failure"] = (
            str(exc) if isinstance(exc, CheckError) else type(exc).__name__
        )
        if (winerror := getattr(exc, "winerror", None)) is not None:
            receipt["winerror"] = winerror
    args.report.write_text(json.dumps(receipt), encoding="utf-8")
    return 0 if receipt["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
