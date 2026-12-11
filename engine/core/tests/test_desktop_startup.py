"""The app menu and Scout can bring the dashboard up without a terminal."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import sys
import threading
import time

import pytest

from engine import desktop, desktop_platform
from engine.core import desktop_settings

UID = os.getuid() if hasattr(os, "getuid") else None


@pytest.fixture(autouse=True)
def disposable_desktop_state(tmp_path, monkeypatch):
    folder = tmp_path / "desktop-state"
    folder.mkdir()
    monkeypatch.setattr(desktop, "state_dir", lambda: folder)
    monkeypatch.setattr(desktop_platform, "state_dir", lambda: folder)


@contextmanager
def local_server(payload, sign_owner=True):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            assert self.path == "/api/health"
            reply = dict(payload)
            challenge = self.headers.get(desktop_platform.CHALLENGE_HEADER)
            if sign_owner and challenge and reply.get("runtime"):
                reply["runtime"] = dict(reply["runtime"])
                reply["runtime"].setdefault("desktop_port", self.server.server_port)
                reply["runtime"]["owner_proof"] = desktop_platform.owner_proof(
                    challenge, reply["runtime"]
                )
            raw = json.dumps(reply).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_port
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_readiness_recognizes_only_this_users_shortforge(monkeypatch, tmp_path):
    monkeypatch.setattr(desktop_platform, "state_dir", lambda: tmp_path)
    health = {
        "application": "shortforge",
        "status": "ok",
        "runtime": {"started_at": "now", "owner_uid": UID},
    }
    for response, want in [
        (health, desktop.Probe.READY),
        ({"status": "ok"}, desktop.Probe.OCCUPIED),
        (
            {**health, "runtime": {**health["runtime"], "owner_uid": (UID or 0) + 1}},
            desktop.Probe.OCCUPIED,
        ),
    ]:
        with local_server(response, sign_owner=want is desktop.Probe.READY) as port:
            monkeypatch.setattr(desktop, "PORT", port)
            assert desktop.probe() is want


@pytest.mark.skipif(sys.platform != "linux", reason="Linux kernel socket table")
def test_listener_owner_comes_from_the_kernel_as_well_as_health(tmp_path):
    table = tmp_path / "tcp"
    address = f"0100007F:{desktop.PORT:04X}"
    line = f"0: {address} 00000000:0000 0A 0:0 00:0 0 "
    table.write_text(line + str(os.getuid()))
    assert not desktop._foreign_listener(table)
    table.write_text(line + str((UID or 0) + 1))
    assert desktop._foreign_listener(table)


def test_concurrent_clicks_start_one_engine_and_one_browser_tab(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    started, opened = [], []

    def start(folder):
        started.append(time.monotonic())
        return type("Child", (), {"poll": lambda self: None})()

    def state():
        if not started:
            return desktop.Probe.STOPPED
        return (
            desktop.Probe.READY
            if time.monotonic() - started[0] > 0.03
            else desktop.Probe.STARTING
        )

    monkeypatch.setattr(desktop, "start_engine", start)
    monkeypatch.setattr(desktop, "probe", state)
    monkeypatch.setattr(desktop, "open_library", lambda: opened.append(True))
    with ThreadPoolExecutor(4) as threads:
        assert (
            list(
                threads.map(
                    desktop.main,
                    [[], ["shortforge://library"], [], ["shortforge://library/"]],
                )
            )
            == [0] * 4
        )
    assert len(started) == len(opened) == 1


def test_background_start_stays_quiet_and_later_library_click_opens(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    monkeypatch.setattr(desktop, "probe", lambda: desktop.Probe.READY)
    opened = []
    monkeypatch.setattr(desktop, "open_library", lambda: opened.append(True))
    assert desktop.main(["--background"]) == 0 and opened == []
    assert desktop.main(["shortforge://library"]) == 0 and opened == [True]


def test_conflict_and_unknown_links_do_not_start_an_engine_or_open_a_browser(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    monkeypatch.setattr(desktop, "probe", lambda: desktop.Probe.OCCUPIED)
    monkeypatch.setattr(
        desktop, "start_engine", lambda *a: pytest.fail("Started unexpected engine")
    )
    monkeypatch.setattr(
        desktop, "open_library", lambda: pytest.fail("Opened unverified listener")
    )
    messages = []
    monkeypatch.setattr(desktop, "show_error", messages.append)
    assert desktop.main([]) == 1
    assert "port 8787" in messages.pop()
    for args in [
        ["shortforge://open/a-file"],
        ["shortforge://library?q=query"],
        ["shortforge://library", "--background"],
    ]:
        assert desktop.main(args) == 2


@pytest.mark.skipif(sys.platform != "linux", reason="Linux XDG autostart entry")
def test_start_at_login_is_opt_in_and_preserves_other_desktop_entries(
    client, tmp_path, monkeypatch
):
    cmd = tmp_path / "packaged app" / "bin" / "shortforge"
    cmd.parent.mkdir(parents=True)
    cmd.write_text("test")
    cmd.chmod(0o700)
    (tmp_path / "desktop-release.json").write_text("{}")
    monkeypatch.setattr(desktop_settings, "ROOT", tmp_path)
    monkeypatch.setenv("SHORTFORGE_DESKTOP_EXECUTABLE", str(cmd))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    target = desktop_settings.entry_path()
    endpoint = "/api/desktop/start-at-login"
    assert client.get(endpoint).json() == {
        "available": True,
        "enabled": False,
        "platform": sys.platform,
    }
    assert not target.exists()
    assert client.put(endpoint, json={"enabled": True}).json()["enabled"]
    assert f'Exec="{cmd}" --background' in target.read_text()
    assert client.put(endpoint, json={"enabled": True}).is_success
    assert client.get(endpoint).json()["enabled"]
    assert (
        client.put(endpoint, json={"enabled": False}).is_success and not target.exists()
    )
    target.write_text("[Desktop Entry]\nName=Custom login item\n")
    assert client.put(endpoint, json={"enabled": False}).status_code == 409
    assert target.exists()
    assert client.put(endpoint, json={"enabled": "yes"}).status_code == 422


def test_source_checkout_reports_no_installed_autostart_option(
    client, tmp_path, monkeypatch
):
    monkeypatch.setattr(desktop_settings, "ROOT", tmp_path)
    assert client.get("/api/desktop/start-at-login").json() == {
        "available": False,
        "enabled": False,
    }
    assert (
        client.put("/api/desktop/start-at-login", json={"enabled": True}).status_code
        == 404
    )


def test_packaged_upgrade_preserves_running_work_and_explains_next_step(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(desktop, "LOADED_DESKTOP_REVISION", "new-release")
    payload = {
        "application": "shortforge",
        "status": "ok",
        "runtime": {
            "owner_uid": UID,
            "started_at": "now",
            "desktop_revision": "old-release",
        },
    }
    with local_server(payload) as port:
        monkeypatch.setattr(desktop, "PORT", port)
        assert desktop.probe() is desktop.Probe.UPDATE
        with pytest.raises(desktop.StartupError, match="Finish and save"):
            desktop.ensure_ready(tmp_path)


def test_library_chooser_is_a_local_action_and_cancel_keeps_current_selection(
    monkeypatch, tmp_path
):
    selected, opened, messages = [], [], []
    monkeypatch.setattr(desktop, "LOADED_DESKTOP_REVISION", "build")
    monkeypatch.setattr(desktop, "pick_previous_folder", lambda: None)
    monkeypatch.setattr(desktop, "choose_workspace", lambda path: selected.append(path))
    monkeypatch.setattr(
        desktop, "activate", lambda background=False: opened.append(background)
    )
    monkeypatch.setattr(desktop, "show_error", messages.append)
    assert desktop.main(["--choose-library"]) == 0 and not selected and not opened
    monkeypatch.setattr(desktop, "pick_previous_folder", lambda: tmp_path)
    assert desktop.main(["--choose-library"]) == 0
    assert desktop.main(["--default-library"]) == 0
    assert selected == [tmp_path, None] and opened == [False, False]
    for args in [
        ["--choose-library", str(tmp_path)],
        ["shortforge://choose-library"],
        ["shortforge://library?folder=previous"],
    ]:
        assert desktop.main(args) == 2
    assert selected == [tmp_path, None]


def test_switching_a_live_library_reports_how_to_finish_without_stopping_it(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(desktop, "LOADED_DESKTOP_REVISION", "build")
    monkeypatch.delenv("SHORTFORGE_DATA_DIR", raising=False)
    monkeypatch.setattr(desktop, "selected_workspace", lambda: tmp_path / "new")
    payload = {
        "application": "shortforge",
        "status": "ok",
        "runtime": {
            "owner_uid": UID,
            "started_at": "now",
            "desktop_revision": "build",
            "workspace_id": desktop.workspace_id(tmp_path / "old"),
        },
    }
    with local_server(payload) as port:
        monkeypatch.setattr(desktop, "PORT", port)
        assert desktop.probe() is desktop.Probe.DIFFERENT_LIBRARY
        with pytest.raises(
            desktop.StartupError, match="Your library selection has been saved"
        ):
            desktop.ensure_ready(tmp_path)


@pytest.mark.parametrize("interactive", [True, False])
def test_long_migration_extends_readiness_only_while_the_workspace_is_locked(
    tmp_path, monkeypatch, interactive
):
    from types import SimpleNamespace

    now = [0.0]

    def advance(seconds):
        now[0] += seconds

    monkeypatch.setattr(
        desktop, "time", SimpleNamespace(monotonic=lambda: now[0], sleep=advance)
    )
    monkeypatch.setattr(desktop, "START_SECONDS", 1)
    monkeypatch.setattr(desktop, "LOADED_DESKTOP_REVISION", "build")
    monkeypatch.setattr(
        desktop,
        "probe",
        lambda: desktop.Probe.READY if now[0] >= 3 else desktop.Probe.STARTING,
    )
    monkeypatch.setattr(desktop, "workspace_migrating", lambda: now[0] < 2.7)
    notified = []
    monkeypatch.setattr(desktop, "preparing_notice", lambda: notified.append(True))
    desktop.ensure_ready(tmp_path, interactive=interactive)
    assert notified == ([True] if interactive else [])
    monkeypatch.setattr(desktop, "probe", lambda: desktop.Probe.STARTING)
    with pytest.raises(desktop.StartupError, match="still starting"):
        desktop.ensure_ready(tmp_path, interactive=interactive)


def test_missing_native_tool_help_matches_installation(tmp_path, monkeypatch):
    from engine.core import concat

    monkeypatch.setattr(concat, "ROOT", tmp_path)
    assert "npm start" in concat.setup_hint()
    (tmp_path / "desktop-release.json").write_text("{}")
    assert "desktop package" in concat.setup_hint() and "npm" not in concat.setup_hint()


def test_connect_deadline_and_slow_http_listener_have_distinct_startup_states(
    monkeypatch,
):
    class Connection:
        def __init__(self, *args, **kwargs):
            pass

        def connect(self):
            raise TimeoutError()

        def request(self, *a, **kw):
            pass

        def getresponse(self):
            raise TimeoutError()

        def close(self):
            pass

    monkeypatch.setattr(desktop, "HTTPConnection", Connection)
    assert desktop.probe() is desktop.Probe.NO_TCP
    monkeypatch.setattr(Connection, "connect", lambda self: None)
    assert desktop.probe() is desktop.Probe.STARTING

    def denied(self):
        raise PermissionError("fixture")

    monkeypatch.setattr(Connection, "connect", denied)
    assert desktop.probe() is desktop.Probe.DENIED


def test_inconclusive_connect_timeout_starts_one_child_after_checking_kernel_port(
    tmp_path, monkeypatch
):
    from types import SimpleNamespace

    statuses = iter((desktop.Probe.NO_TCP, desktop.Probe.NO_TCP, desktop.Probe.READY))
    monkeypatch.setattr(desktop, "probe", lambda: next(statuses))
    launches = []

    def launch(folder, *, verify_free_port=False):
        launches.append((folder, verify_free_port))
        return SimpleNamespace(poll=lambda: None)

    monkeypatch.setattr(desktop, "start_engine", launch)
    desktop.ensure_ready(tmp_path)
    assert launches == [(tmp_path, True)]


def test_bind_check_never_spawns_over_an_existing_listener(tmp_path, monkeypatch):
    import socket

    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        monkeypatch.setattr(desktop, "PORT", listener.getsockname()[1])
        assert not desktop.can_bind_engine_port()
        monkeypatch.setattr(
            desktop.subprocess, "Popen", lambda *a, **k: pytest.fail("Unexpected child")
        )
        assert desktop.start_engine(tmp_path, verify_free_port=True) is None
    assert desktop.can_bind_engine_port()
