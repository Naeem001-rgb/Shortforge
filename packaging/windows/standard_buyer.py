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


def owned_engine(pid, sid, stop=False):
    # Keep the OS process handle open across identity checks and termination.
    # A reused PID or an unrelated listener must never be stopped.
    result = os_query(
        """
$p=[Diagnostics.Process]::GetProcessById([int]$env:SF_QA_PID);
$null=$p.Handle;
$win=Get-CimInstance Win32_Process -Filter ('ProcessId='+$p.Id);
$owner=Invoke-CimMethod -InputObject $win -MethodName GetOwnerSid;
$same=$owner.ReturnValue -eq 0 -and $owner.Sid -eq $env:SF_QA_SID -and
  $p.MainModule.FileName -eq $env:SF_QA_IMAGE -and
  $win.CommandLine -match '(?:^|\\s)-m\\s+engine\\.desktop_service(?:\\s|$)';
if ($same -and $env:SF_QA_STOP -eq '1') {$p.Kill();if(-not $p.WaitForExit(15000)){throw 'stop timeout'}};
@{verified=[bool]$same}
""",
        SF_QA_PID=str(pid),
        SF_QA_SID=sid,
        SF_QA_IMAGE=str(Path(sys.executable).with_name("python.exe")),
        SF_QA_STOP="1" if stop else "0",
    )
    if not result["verified"]:
        raise CheckError(
            "The listener did not belong to the standard user and installed engine."
        )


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
            file_owner = os_query(
                "([Security.AccessControl.FileSecurity](Get-Acl -LiteralPath $env:SF_QA_DB)).GetOwner([Security.Principal.SecurityIdentifier]).Value",
                SF_QA_DB=str(workspace / "shortforge.db"),
            )
            if file_owner != sid:
                raise CheckError(
                    "The standard user does not own its workspace database."
                )
            receipt["cold_activations"] += 1
        finally:
            if listener() == pid:
                owned_engine(pid, sid, stop=True)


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
