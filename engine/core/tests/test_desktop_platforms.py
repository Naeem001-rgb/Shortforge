"""Deterministic platform integration contracts; real GUI acceptance is a separate check."""

import os
from pathlib import Path, PureWindowsPath
import plistlib
import subprocess
import sys
from types import SimpleNamespace

from fastapi import HTTPException
import pytest

from engine import desktop, desktop_platform, file_lock
from engine.core import desktop_settings as settings


def test_owner_proof_covers_the_challenge_build_workspace_and_user_profile(
    tmp_path, monkeypatch
):
    first = tmp_path / "first"
    second = tmp_path / "second"
    first.mkdir()
    second.mkdir()
    monkeypatch.setattr(desktop_platform, "state_dir", lambda: first)
    challenge = "ab" * 32
    runtime = {
        "workspace_id": "my-workspace",
        "desktop_revision": "release",
        "started_at": "now",
        "restart_required": False,
    }
    signed = {
        **runtime,
        "owner_proof": desktop_platform.owner_proof(challenge, runtime),
    }
    assert desktop_platform.verified_owner(challenge, signed)
    for change in (
        {"workspace_id": "previous"},
        {"desktop_revision": "old"},
        {"restart_required": True},
        {"owner_proof": "invalid"},
    ):
        assert not desktop_platform.verified_owner(challenge, {**signed, **change})
    assert not desktop_platform.verified_owner("cd" * 32, signed)
    monkeypatch.setattr(desktop_platform, "state_dir", lambda: second)
    assert not desktop_platform.verified_owner(challenge, signed)
    assert desktop_platform.owner_proof("invalid", runtime) == ""
    if os.name != "nt":
        assert (first / "instance.key").stat().st_mode & 0o077 == 0


@pytest.mark.parametrize("platform", ["darwin", "win32"])
def test_forged_health_cannot_trigger_a_desktop_open(tmp_path, monkeypatch, platform):
    from engine.core.tests.test_desktop_startup import local_server

    monkeypatch.setattr(desktop_platform, "state_dir", lambda: tmp_path)
    monkeypatch.setattr(sys, "platform", platform)
    payload = {
        "application": "shortforge",
        "status": "ok",
        "runtime": {
            "workspace_id": "guess",
            "owner_uid": os.getuid() if hasattr(os, "getuid") else None,
            "started_at": "now",
        },
    }
    with local_server(payload, sign_owner=False) as port:
        monkeypatch.setattr(desktop, "PORT", port)
        assert desktop.probe() is desktop.Probe.OCCUPIED
    with local_server(
        {**payload, "runtime": {**payload["runtime"], "desktop_port": 12}},
        sign_owner=True,
    ) as port:
        monkeypatch.setattr(desktop, "PORT", port)
        assert desktop.probe() is desktop.Probe.OCCUPIED
    with local_server(payload, sign_owner=True) as port:
        monkeypatch.setattr(desktop, "PORT", port)
        assert desktop.probe() is desktop.Probe.READY


@pytest.mark.parametrize("platform", ["darwin", "win32"])
def test_open_uses_default_application_for_only_the_fixed_library(
    monkeypatch, platform
):
    monkeypatch.setattr(sys, "platform", platform)
    opened = []
    if platform == "win32":
        monkeypatch.setattr(
            os,
            "startfile",
            lambda url, action: opened.append((url, action)),
            raising=False,
        )
        desktop.open_library()
        assert opened == [(desktop.LIBRARY, "open")]
    else:
        monkeypatch.setattr(
            subprocess,
            "Popen",
            lambda argv, **opts: (
                opened.append(argv) or SimpleNamespace(wait=lambda timeout: 0)
            ),
        )
        desktop.open_library()
        assert opened == [["/usr/bin/open", desktop.LIBRARY]]


def test_macos_location_and_login_agent_preserve_the_bundle_path(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    target = Path("/Applications/ShortForge App.app/Contents/MacOS/ShortForge")
    assert not settings.preference(target)
    assert settings.preference(target, True)
    plist = tmp_path / "Library/LaunchAgents" / (settings.MAC_LABEL + ".plist")
    data = plistlib.loads(plist.read_bytes())
    assert (
        data["ProgramArguments"] == [str(target), "--background"] and data["RunAtLoad"]
    )
    assert settings.preference(target)
    assert not settings.preference(target, False) and not plist.exists()
    plist.write_bytes(plistlib.dumps({"Label": "other", "RunAtLoad": True}))
    with pytest.raises(HTTPException, match="existing"):
        settings.preference(target, False)
    assert plist.exists()


def test_windows_run_value_only_changes_shortforge_for_current_user(monkeypatch):
    import types

    monkeypatch.setattr(sys, "platform", "win32")
    registry = {"Other": "unrelated"}

    class Key:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

    def open_key(hive, path, *args):
        assert hive == "HKCU" and path == settings.WINDOWS_RUN_KEY
        return Key()

    def query(k, name):
        if name not in registry:
            raise FileNotFoundError()
        return registry[name], 1

    winreg = types.SimpleNamespace(
        KEY_QUERY_VALUE=1,
        KEY_SET_VALUE=2,
        HKEY_CURRENT_USER="HKCU",
        REG_SZ=1,
        OpenKey=open_key,
        CreateKeyEx=open_key,
        QueryValueEx=query,
        SetValueEx=lambda k, n, _, kind, v: registry.__setitem__(n, v),
        DeleteValue=lambda k, n: registry.__delitem__(n),
    )
    monkeypatch.setitem(sys.modules, "winreg", winreg)
    cmd = PureWindowsPath(r"C:\Program Files\ShortForge\ShortForge.exe")
    assert not settings.preference(cmd)
    assert settings.preference(cmd, True)
    assert registry["ShortForge"] == f'"{cmd}" --background'
    assert settings.preference(cmd)
    assert not settings.preference(cmd, False) and registry == {"Other": "unrelated"}
    registry["ShortForge"] = "a custom command"
    with pytest.raises(HTTPException, match="Startup Apps"):
        settings.preference(cmd, False)
    assert registry["ShortForge"] == "a custom command"


def test_file_lock_overlaps_and_releases_across_distinct_file_handles(tmp_path):
    target = tmp_path / "lease"
    with target.open("a+b") as first, target.open("a+b") as second:
        assert file_lock.try_lock(first)
        assert not file_lock.try_lock(second)
        assert not file_lock.try_lock(second, shared=True)
        file_lock.unlock(first)
        assert file_lock.try_lock(second, shared=True)
        assert file_lock.try_lock(first, shared=True)
    with target.open("a+b") as third:
        assert file_lock.try_lock(third)


def test_background_start_failure_leaves_a_private_log_without_a_modal(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(desktop, "state_dir", lambda: tmp_path)

    def unavailable(background):
        raise desktop.StartupError("The local address is in use.")

    monkeypatch.setattr(desktop, "activate", unavailable)
    monkeypatch.setattr(
        desktop,
        "show_error",
        lambda *a, **k: pytest.fail("Unexpected modal during login"),
    )
    assert desktop.main(["--background"]) == 1
    assert (
        tmp_path / "startup.log"
    ).read_text().strip() == "The local address is in use."
