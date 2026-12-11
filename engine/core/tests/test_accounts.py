"""Account sessions and sync regressions at the normal HTTP entry points."""

from uuid import UUID

from fastapi import HTTPException
import httpx
import pytest

from engine.core import accounts, cloud_library, db

ALICE = "11111111-1111-4111-8111-111111111111"
BOB = "22222222-2222-4222-8222-222222222222"


class ProviderFixture:
    """Minimal remote contract shared by two independent local data directories."""

    def __init__(self):
        self.rows = {}
        self.seen = set()
        self.files = {}
        self.calls = []
        self.revision = 0
        self.drop_ack = False

    def __call__(
        self,
        method,
        path,
        *,
        token=None,
        json=None,
        params=None,
        content=None,
        **kwargs,
    ):
        self.calls.append((method, path))
        uid = (
            ALICE if token == "access-alice" else BOB if token == "access-bob" else None
        )
        if path.startswith("/auth/v1/token"):
            if path.endswith("=pkce"):
                assert json["auth_code"] == "good-code" and json["code_verifier"]
                name = "alice"
            elif path.endswith("=refresh_token"):
                name = json["refresh_token"].removeprefix("refresh-")
            else:
                if json["password"] != "correct-password":
                    raise HTTPException(400, "The email or password is incorrect.")
                name = json["email"].split("@")[0]
            return httpx.Response(
                200,
                json={
                    "access_token": "access-" + name,
                    "refresh_token": "refresh-" + name,
                    "expires_in": 3600,
                    "user": {
                        "email": name + "@example.test",
                        "id": ALICE if name == "alice" else BOB,
                    },
                },
            )
        if path == "/auth/v1/settings":
            return httpx.Response(200, json={"external": {"google": True}})
        if path == "/auth/v1/signup":
            return httpx.Response(200, json={"id": ALICE})
        if path.startswith("/auth/v1/"):
            return httpx.Response(200, json={})
        assert uid
        path = path.replace("/object/authenticated/", "/object/")
        if path.startswith(cloud_library.BUCKET):
            if method == "DELETE":
                for name in json["prefixes"]:
                    assert name.startswith(uid + "/")
                    self.files.pop(name, None)
                return httpx.Response(200, json={})
            name = path[len(cloud_library.BUCKET) + 1 :]
            assert name.startswith(uid + "/")
            if method == "POST":
                self.files[name] = content.read()
                return httpx.Response(200, json={})
            return httpx.Response(200, content=self.files[name])
        if path == "/rest/v1/rpc/shortforge_apply":
            for op in json["changes"]:
                assert UUID(op["op"])
                if (uid, op["op"]) in self.seen:
                    continue
                self.seen.add((uid, op["op"]))
                key = uid, op["clip_id"]
                row = self.rows.get(key)
                if op["kind"] == "add":
                    if row and not row["deleted"]:
                        continue
                    row = self.rows[key] = {
                        "clip_id": key[1],
                        "data": {},
                        "deleted": False,
                    }
                if not row or row["deleted"]:
                    continue
                if op["kind"] == "delete":
                    row["deleted"] = True
                    row["data"] = {}
                else:
                    row["data"].update(op["data"])
                self.revision += 1
                row["revision"] = self.revision
            if self.drop_ack:
                self.drop_ack = False
                raise HTTPException(
                    503, "Connection interrupted before acknowledgment."
                )
            return httpx.Response(204)
        assert path == "/rest/v1/shortforge_clips" and params["owner_id"] == "eq." + uid
        cursor = int(params["revision"][3:])
        rows = sorted(
            (
                r
                for (owner, _), r in self.rows.items()
                if owner == uid and r["revision"] > cursor
            ),
            key=lambda r: r["revision"],
        )
        return httpx.Response(200, json=rows[: int(params["limit"])])


@pytest.fixture
def hosted(monkeypatch):
    monkeypatch.setenv("SUPABASE_URL", "https://shortforge-test.supabase.co")
    monkeypatch.setenv("SUPABASE_PUBLISHABLE_KEY", "sb_publishable_test")
    remote = ProviderFixture()
    monkeypatch.setattr(accounts, "provider", remote)
    return remote


def browser_headers():
    origin = "http://127.0.0.1:8787"
    _, handle = accounts.open_browser(origin)
    return {"Origin": origin, accounts.BROWSER_HEADER: handle}


def sign_in(client, name="alice"):
    headers = browser_headers()
    response = client.post(
        "/api/security/account/login",
        json={"email": name + "@example.test", "password": "correct-password"},
        headers=headers,
    )
    assert response.status_code == 200, response.text
    return headers


def test_account_flows_private_routes_and_logout(client, hosted):
    root = "/api/security/account"
    body = {"email": "alice@example.test", "password": "correct-password"}
    other = browser_headers()
    assert client.get("/api/clips", headers=other).status_code == 403
    assert (
        client.post(root + "/signup", json=body, headers=other).json()["user"] is None
    )
    assert (
        client.post(
            root + "/login", json=body | {"password": "wrong"}, headers=other
        ).status_code
        == 400
    )
    start = client.post(root + "/google", headers=other).json()["url"]
    from urllib.parse import parse_qs, urlsplit

    query = parse_qs(urlsplit(start).query)
    assert query["provider"] == ["google"] and query["code_challenge_method"] == [
        "s256"
    ]
    callback = (
        query["redirect_to"][0].replace("http://127.0.0.1:8787", "") + "&code=good-code"
    )
    assert (
        client.get(callback, headers={accounts.BROWSER_HEADER: ""}).status_code == 200
    )
    assert (
        client.get(callback, headers={accounts.BROWSER_HEADER: ""}).status_code == 400
    )
    assert client.get(root, headers=other).json()["user"]["id"] == ALICE
    assert "access-alice" not in client.get(root, headers=other).text
    assert client.post(root + "/logout", headers=other).status_code == 200
    assert client.get("/api/settings", headers=other).status_code == 401


def test_cross_device_catalog_and_account_isolation(
    client, hosted, monkeypatch, tmp_path
):
    first = db.DATA_DIR
    device2 = tmp_path / "device-two"
    a = sign_in(client)
    c = client.post(
        "/api/clips",
        json={
            "clips": [
                {
                    "url": "https://www.youtube.com/shorts/abcdefghijk",
                    "title": "My first edit",
                }
            ]
        },
        headers=a,
    )
    assert c.status_code == 200, c.text
    clip = c.json()["clips"][0]["id"]
    b = sign_in(client, "bob")
    stale = client.post(
        "/api/clips",
        headers={**b, "X-ShortForge-Account": ALICE},
        json={"clips": [{"url": "https://www.youtube.com/shorts/12345678901"}]},
    )
    assert stale.status_code == 403
    assert client.get("/api/clips", headers=b).json()["clips"] == []
    assert client.get("/api/clips/" + clip, headers=b).status_code == 404
    assert (
        client.patch(
            "/api/clips/" + clip, json={"title": "Different account"}, headers=b
        ).status_code
        == 404
    )
    monkeypatch.setattr(db, "DATA_DIR", device2)
    second = sign_in(client)
    assert (
        client.get("/api/clips", headers=second).json()["clips"][0]["title"]
        == "My first edit"
    )
    hosted.drop_ack = True
    assert (
        client.patch(
            "/api/clips/" + clip, headers=second, json={"title": "Revised"}
        ).status_code
        == 503
    )
    assert (
        client.get("/api/clips", headers=second).json()["clips"][0]["title"]
        == "Revised"
    )
    monkeypatch.setattr(db, "DATA_DIR", first)
    assert client.get("/api/clips", headers=a).json()["clips"][0]["title"] == "Revised"
    assert client.delete("/api/clips/" + clip, headers=a).status_code == 200
    monkeypatch.setattr(db, "DATA_DIR", device2)
    assert client.get("/api/clips", headers=second).json()["clips"] == []


def test_synced_source_and_scoped_media_links(client, hosted, monkeypatch, tmp_path):
    from engine.core import media
    import engine.studio.editor_media as editor

    monkeypatch.setattr(editor, "probe_media", lambda *a, **k: {"media_type": "video"})
    monkeypatch.setattr(editor, "normalize_browser_video", lambda path, *a, **k: path)
    first = sign_in(client)
    data = b"\x00\x00\x00\x18ftypisom" + b"\x00" * 80
    response = client.post(
        "/api/upload", headers=first, files={"file": ("test.mp4", data, "video/mp4")}
    )
    assert response.status_code == 200, response.text
    clip = response.json()["id"]
    asset = response.json()["assets"][0]["url"]
    assert client.get(asset, headers={accounts.BROWSER_HEADER: ""}).content == data
    assert client.get(
        asset.replace(ALICE, BOB), headers={accounts.BROWSER_HEADER: ""}
    ).status_code in {401, 403}
    monkeypatch.setattr(db, "DATA_DIR", tmp_path / "other-computer")
    second = sign_in(client)
    assert client.get("/api/clips", headers=second).json()["clips"][0]["id"] == clip
    # Native media consumers use this same resolver before launching an edit.
    identity = accounts.for_client(
        accounts.browser_client(second[accounts.BROWSER_HEADER], second["Origin"])
    )
    t = accounts.current.set(identity)
    s = accounts.subject.set(ALICE)
    try:
        _, path = media.get_source(clip)
        assert path.read_bytes() == data and path.is_relative_to(db.workspace_dir())
    finally:
        accounts.subject.reset(s)
        accounts.current.reset(t)
    assert client.delete("/api/clips/" + clip, headers=second).status_code == 200
    assert not hosted.files


def test_recovery_is_limited_to_changing_the_password(client, hosted):
    from urllib.parse import parse_qs, urlsplit

    root = "/api/security/account"
    headers = browser_headers()
    # Capture one real initiation response's redirect parameters at the provider boundary.
    original = accounts.provider
    deliveries = []

    def delivered(method, path, **kwargs):
        if path == "/auth/v1/recover":
            deliveries.append(kwargs["params"]["redirect_to"])
        return original(method, path, **kwargs)

    from unittest.mock import patch

    with patch.object(accounts, "provider", delivered):
        result = client.post(
            root + "/recover", headers=headers, json={"email": "alice@example.test"}
        )
    assert result.status_code == 200
    redirect = urlsplit(deliveries[0])
    flow = parse_qs(redirect.query)["flow"][0]
    assert (
        client.get(
            accounts.CALLBACK, params={"flow": flow, "code": "good-code"}
        ).status_code
        == 200
    )
    assert client.get(root, headers=headers).json()["recovery"]
    assert client.get("/api/clips", headers=headers).status_code == 403
    assert (
        client.post(
            root + "/password", headers=headers, json={"password": "new-password"}
        ).json()["user"]["id"]
        == ALICE
    )
    assert client.get("/api/clips", headers=headers).status_code == 200


def test_fresh_browser_can_sign_up_and_use_only_its_account_library(client, hosted):
    root = "/api/security/account"
    fresh = {"Origin": "http://127.0.0.1:8787", accounts.BROWSER_HEADER: ""}
    body = {"email": "alice@example.test", "password": "correct-password"}
    signup = client.post(root + "/signup", json=body, headers=fresh)
    assert signup.status_code == 200
    assert signup.json()["user"] is None
    session = signup.headers[accounts.BROWSER_HEADER]
    browser = {**fresh, accounts.BROWSER_HEADER: session}
    assert client.get("/api/clips", headers=browser).status_code == 403
    login = client.post(root + "/login", json=body, headers=browser)
    assert login.json()["user"]["id"] == ALICE
    assert client.get(root, headers=browser).json()["user"]["id"] == ALICE
    assert client.get("/api/clips", headers=browser).json()["clips"] == []
    assert (
        client.get(
            "/api/settings",
            headers={**fresh, "Authorization": "Bearer " + session},
        ).status_code
        == 401
    )

    added = client.post(
        "/api/clips",
        headers=browser,
        json={
            "clips": [
                {
                    "url": "https://www.youtube.com/shorts/abcdefghijk",
                    "title": "My browser library",
                }
            ]
        },
    )
    assert added.status_code == 200
    clip_id = added.json()["clips"][0]["id"]
    assert (
        client.get("/api/clips/" + clip_id, headers=browser).json()["title"]
        == "My browser library"
    )
    assert client.get("/api/settings", headers=browser).is_success
    assert (
        client.post(root + "/scout-session", headers=browser).json()["account_id"]
        == ALICE
    )

    bob = client.post(
        root + "/login", headers=fresh, json={**body, "email": "bob@example.test"}
    )
    other = {**fresh, accounts.BROWSER_HEADER: bob.headers[accounts.BROWSER_HEADER]}
    assert client.get("/api/clips", headers=other).json()["clips"] == []
    assert client.get("/api/clips/" + clip_id, headers=other).status_code == 404
    assert (
        client.get(
            "/api/clips", headers={**browser, "Origin": "http://localhost:8787"}
        ).status_code
        == 401
    )
    assert client.post(root + "/logout", headers=browser).status_code == 200
    assert client.get(root, headers=browser).json()["user"] is None
    assert client.get("/api/clips", headers=browser).status_code == 401
    assert client.get(root, headers=other).json()["user"]["id"] == BOB


def test_browser_oauth_and_recovery_use_the_initiating_tab(client, hosted, monkeypatch):
    from urllib.parse import parse_qs, urlsplit

    root = "/api/security/account"
    fresh = {accounts.BROWSER_HEADER: "", "Origin": "http://127.0.0.1:8787"}
    started = client.post(root + "/google", headers=fresh)
    assert started.status_code == 200
    google_session = {
        **fresh,
        accounts.BROWSER_HEADER: started.headers[accounts.BROWSER_HEADER],
    }
    redirect = parse_qs(urlsplit(started.json()["url"]).query)["redirect_to"][0]
    google_flow = parse_qs(urlsplit(redirect).query)["flow"][0]
    assert client.get(
        accounts.CALLBACK,
        params={"flow": google_flow, "code": "good-code"},
        headers={accounts.BROWSER_HEADER: ""},
    ).is_success
    assert client.get(root, headers=google_session).json()["user"]["id"] == ALICE
    assert client.get(root, headers=fresh).json()["user"] is None

    delivered = []

    def provider(method, path, **kwargs):
        if path == "/auth/v1/recover":
            delivered.append(kwargs["params"]["redirect_to"])
        return hosted(method, path, **kwargs)

    monkeypatch.setattr(accounts, "provider", provider)
    recovery = client.post(
        root + "/recover", headers=fresh, json={"email": "alice@example.test"}
    )
    recovery_session = {
        **fresh,
        accounts.BROWSER_HEADER: recovery.headers[accounts.BROWSER_HEADER],
    }
    flow = parse_qs(urlsplit(delivered[0]).query)["flow"][0]
    assert client.get(
        accounts.CALLBACK,
        params={"flow": flow, "code": "good-code"},
        headers={accounts.BROWSER_HEADER: ""},
    ).is_success
    assert client.get("/api/clips", headers=recovery_session).status_code == 403
    assert (
        client.post(
            root + "/password",
            headers=recovery_session,
            json={"password": "new-password"},
        ).json()["user"]["id"]
        == ALICE
    )
    assert client.get("/api/clips", headers=recovery_session).status_code == 200


def test_account_entry_requires_dashboard_origin_and_real_provider_login(
    client, hosted
):
    path = "/api/security/account/login"
    body = {"email": "alice@example.test", "password": "correct-password"}
    for origin in ("https://another.example", "null"):
        response = client.post(
            path, headers={"Origin": origin, accounts.BROWSER_HEADER: ""}, json=body
        )
        assert (
            response.status_code == 403
            and accounts.BROWSER_HEADER not in response.headers
        )
    assert (
        client.post(path, headers={accounts.BROWSER_HEADER: ""}, json=body).status_code
        == 401
    )
    result = client.post(
        path,
        headers={"Origin": "http://127.0.0.1:8787", accounts.BROWSER_HEADER: ""},
        json={**body, "password": "wrong"},
    )
    assert result.status_code == 400 and accounts.BROWSER_HEADER not in result.headers
    assert not hosted.rows


@pytest.fixture
def system_keyring(monkeypatch):
    """Exercise the real encrypted vault through an isolated Secret Service contract."""
    from engine.core import private_storage
    from subprocess import CompletedProcess, CalledProcessError
    import os

    if os.name == "nt":
        pytest.skip("This contract exercises the Linux OS keyring.")
    monkeypatch.setenv("SHORTFORGE_KEY_STORAGE", "secret-service")
    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", "unix:path=/test-keyring")
    which, run = private_storage.shutil.which, private_storage.subprocess.run
    monkeypatch.setattr(
        private_storage.shutil,
        "which",
        lambda name, *args, **kwargs: (
            "/usr/bin/secret-tool"
            if name == "secret-tool"
            else which(name, *args, **kwargs)
        ),
    )
    items = {}

    def secret_tool(cmd, **kwargs):
        if cmd[0] != "secret-tool":
            return run(cmd, **kwargs)
        vault = cmd[-1]
        if cmd[1] == "store":
            items[vault] = kwargs["input"]
            return CompletedProcess(cmd, 0, b"", b"")
        if vault not in items:
            raise CalledProcessError(1, cmd)
        return CompletedProcess(cmd, 0, items[vault], b"")

    monkeypatch.setattr(private_storage.subprocess, "run", secret_tool)
    private_storage.master_key.cache_clear()
    yield items
    private_storage.master_key.cache_clear()


ACCOUNT = "/api/security/account"
BROWSER = "http://127.0.0.1:8787"
FRESH = {"Origin": BROWSER, accounts.BROWSER_HEADER: ""}


def browser_signin(client, *, remember, user="alice", headers=FRESH):
    reply = client.post(
        ACCOUNT + "/login",
        headers=headers,
        json={
            "email": user + "@example.test",
            "password": "correct-password",
            "remember": remember,
        },
    )
    assert reply.is_success, reply.text
    return {
        "Origin": BROWSER,
        accounts.BROWSER_HEADER: reply.headers[accounts.BROWSER_HEADER],
    }, reply.json()


def saved_devices():
    from engine.core import remembered

    return remembered.existing(accounts.settings()[0])


def restart():
    from engine.core import private_storage, security

    private_storage.master_key.cache_clear()
    security.start_session()


def test_trusted_browser_restores_and_rotates_and_logout_revokes(
    client, hosted, system_keyring, monkeypatch
):
    browser, result = browser_signin(client, remember=True)
    assert (
        result["remembered"] and len(saved_devices()) == 1 and len(system_keyring) == 1
    )
    raw = (db.DATA_DIR / "security/access.db").read_bytes()
    for secret in ("access-alice", "refresh-alice", browser[accounts.BROWSER_HEADER]):
        assert secret.encode() not in raw
    assert list(system_keyring.values())[0] not in raw

    refreshes = []

    def rotate(method, path, **kwargs):
        if path.endswith("grant_type=refresh_token"):
            token = kwargs["json"]["refresh_token"]
            assert token == (
                "refresh-alice" if not refreshes else "rotated-" + str(len(refreshes))
            )
            refreshes.append(token)
            data = hosted(
                "POST",
                "/auth/v1/token?grant_type=refresh_token",
                json={"refresh_token": "refresh-alice"},
            ).json()
            data["refresh_token"] = "rotated-" + str(len(refreshes))
            return httpx.Response(200, json=data)
        return hosted(method, path, **kwargs)

    monkeypatch.setattr(accounts, "provider", rotate)
    restart()
    assert client.get(ACCOUNT, headers=FRESH).json()["user"] is None
    assert (
        client.get(
            ACCOUNT, headers={**browser, "Origin": "http://localhost:8787"}
        ).json()["user"]
        is None
    )
    assert not refreshes
    assert client.get("/api/settings", headers=browser).is_success
    assert client.get(ACCOUNT, headers=browser).json()["user"]["id"] == ALICE
    restart()
    assert client.get(ACCOUNT, headers=browser).json()["remembered"]
    assert refreshes == ["refresh-alice", "rotated-1"]
    scout = client.post(ACCOUNT + "/scout-session", headers=browser).json()
    assert client.post(ACCOUNT + "/logout", headers=browser).is_success
    assert not saved_devices()
    restart()
    assert client.get(ACCOUNT, headers=browser).json()["user"] is None
    assert (
        client.get(
            ACCOUNT,
            headers={
                "Origin": "chrome-extension://" + scout["extension_id"],
                accounts.BROWSER_HEADER: scout["session"],
            },
        ).json()["user"]
        is None
    )


def test_signup_confirmation_uses_registered_callback_without_signing_in(
    client, hosted, monkeypatch
):
    from urllib.parse import urlsplit

    target = []

    def provider(method, path, **kwargs):
        if path == "/auth/v1/signup":
            target.append(kwargs["params"]["redirect_to"])
        return hosted(method, path, **kwargs)

    monkeypatch.setattr(accounts, "provider", provider)
    result = client.post(
        ACCOUNT + "/signup",
        headers=FRESH,
        json={"email": "alice@example.test", "password": "correct-password"},
    )
    assert result.is_success and result.json()["user"] is None
    url = urlsplit(target[0])
    assert url.path == accounts.CALLBACK
    landing = client.get(target[0], headers=FRESH, follow_redirects=False)
    assert landing.status_code == 303 and landing.headers["location"].endswith(
        "#confirmed"
    )
    assert client.get(landing.headers["location"], headers=FRESH).is_success
    assert client.get(ACCOUNT, headers=FRESH).json()["user"] is None


def test_nonremembered_and_unavailable_keyring_allow_session_only(client, hosted):
    for opt_in in [False, True]:  # Test fixture disables the OS keyring.
        browser, result = browser_signin(client, remember=opt_in)
        assert result["user"]["id"] == ALICE and not result["remembered"]
        assert result["remember_unavailable"] == opt_in
        assert not saved_devices()
        restart()
        assert client.get(ACCOUNT, headers=browser).json()["user"] is None


@pytest.mark.parametrize("raw", ["{", "[]", '{"id": 17}'])
def test_damaged_key_record_preserves_the_session_and_original_file(
    client, hosted, raw
):
    from engine.core import private_storage

    metadata = db.DATA_DIR / "security" / "signin-vault.json"
    metadata.parent.mkdir(parents=True, exist_ok=True)
    metadata.write_text(raw)
    private_storage.master_key.cache_clear()
    _, result = browser_signin(client, remember=True)
    assert result["user"]["id"] == ALICE
    assert result["remember_unavailable"] and not result["remembered"]
    assert metadata.read_text() == raw


def test_keyring_locked_or_provider_offline_preserves_login_until_forgotten(
    client, hosted, system_keyring, monkeypatch
):
    browser, _ = browser_signin(client, remember=True)
    keys = system_keyring.copy()
    system_keyring.clear()
    restart()
    locked = client.get(ACCOUNT, headers=browser).json()
    assert (
        locked["user"] is None
        and "keyring" in locked["restore_error"]
        and len(saved_devices()) == 1
    )
    system_keyring.update(keys)

    def offline(*args, **kwargs):
        raise HTTPException(503, "Check your connection and try again.")

    with monkeypatch.context() as m:
        m.setattr(accounts, "provider", offline)
        assert (
            "connection" in client.get(ACCOUNT, headers=browser).json()["restore_error"]
        )
    assert client.get(ACCOUNT, headers=browser).json()["user"]["id"] == ALICE
    system_keyring.clear()
    restart()
    assert (
        client.post(ACCOUNT + "/logout", headers=browser).is_success
        and not saved_devices()
    )
    system_keyring.update(keys)
    restart()
    assert client.get(ACCOUNT, headers=browser).json()["user"] is None


@pytest.mark.parametrize("reason", ["revoked", "wrong-user"])
def test_invalid_restores_forget_saved_grant(
    client, hosted, system_keyring, monkeypatch, reason
):
    browser, _ = browser_signin(client, remember=True)

    def rejected(method, path, **kwargs):
        if reason == "revoked":
            raise HTTPException(400, "The refresh grant has expired.")
        return hosted(method, path, json={"refresh_token": "refresh-bob"})

    monkeypatch.setattr(accounts, "provider", rejected)
    restart()
    assert client.get(ACCOUNT, headers=browser).json()["user"] is None
    assert not saved_devices()
    restart()
    assert client.get("/api/settings", headers=browser).status_code == 401


def test_google_opt_in_and_recovery_belong_to_one_browser(
    client, hosted, system_keyring, monkeypatch
):
    from urllib.parse import parse_qs, urlsplit

    def finish(redirect):
        flow = parse_qs(urlsplit(redirect).query)["flow"][0]
        return client.get(
            accounts.CALLBACK, params={"flow": flow, "code": "good-code"}, headers=FRESH
        )

    start = client.post(ACCOUNT + "/google", headers=FRESH, json={"remember": True})
    browser = {**FRESH, accounts.BROWSER_HEADER: start.headers[accounts.BROWSER_HEADER]}
    assert start.json()["remember_requested"] and not saved_devices()
    assert finish(
        parse_qs(urlsplit(start.json()["url"]).query)["redirect_to"][0]
    ).is_success
    restart()
    assert client.get(ACCOUNT, headers=browser).json()["user"]["id"] == ALICE
    recovery = []

    def capture(method, path, **kwargs):
        if path == "/auth/v1/recover":
            recovery.append(kwargs["params"]["redirect_to"])
        return hosted(method, path, **kwargs)

    monkeypatch.setattr(accounts, "provider", capture)
    initiated = client.post(
        ACCOUNT + "/recover",
        headers=browser,
        json={"email": "alice@example.test", "remember": True},
    )
    reset = {
        **FRESH,
        accounts.BROWSER_HEADER: initiated.headers[accounts.BROWSER_HEADER],
    }
    assert reset != browser and finish(recovery[0]).is_success
    assert client.get(ACCOUNT, headers=reset).json()["recovery"] and not saved_devices()
    assert client.get("/api/settings", headers=reset).status_code == 403
    assert client.post(
        ACCOUNT + "/password", headers=reset, json={"password": "new-password-test"}
    ).is_success
    restart()
    assert client.get(ACCOUNT, headers=reset).json()["user"] is None
    assert client.get(ACCOUNT, headers=browser).json()["user"] is None


@pytest.mark.parametrize("remember_new", [False, True])
def test_switching_accounts_replaces_old_browser_proof(
    client, hosted, system_keyring, remember_new
):
    alice, _ = browser_signin(client, remember=True)
    before = client.post(ACCOUNT + "/scout-session", headers=alice).json()
    bob, res = browser_signin(client, headers=alice, remember=remember_new, user="bob")
    assert alice != bob and res["user"]["id"] == BOB
    assert client.get(ACCOUNT, headers=alice).json()["user"] is None
    assert (
        client.get(
            ACCOUNT,
            headers={
                "Origin": "chrome-extension://" + before["extension_id"],
                accounts.BROWSER_HEADER: before["session"],
            },
        ).json()["user"]
        is None
    )
    restart()
    saved = client.get(ACCOUNT, headers=bob).json()["user"]
    assert (saved["id"] if saved else None) == (BOB if remember_new else None)
    assert client.get(ACCOUNT, headers=alice).json()["user"] is None


def test_restore_is_project_scoped(client, hosted, system_keyring, monkeypatch):
    a, _ = browser_signin(client, remember=True)
    with monkeypatch.context() as m:
        m.setenv("SUPABASE_URL", "https://another-workspace.supabase.co")
        restart()
        assert client.get(ACCOUNT, headers=a).json()["user"] is None
    restart()
    assert client.get(ACCOUNT, headers=a).json()["user"]["id"] == ALICE


def test_concurrent_cold_restore_uses_one_exchange_and_cannot_reverse_logout(
    client, hosted, system_keyring, monkeypatch
):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    browser, _ = browser_signin(client, remember=True)
    started, proceed = Event(), Event()
    exchanges = []

    def slow(method, path, **kwargs):
        if path.endswith("grant_type=refresh_token"):
            exchanges.append(1)
            started.set()
            assert proceed.wait(4)
        return hosted(method, path, **kwargs)

    monkeypatch.setattr(accounts, "provider", slow)
    restart()
    with ThreadPoolExecutor(3) as pool:
        first = pool.submit(client.get, ACCOUNT, headers=browser)
        assert started.wait(3)
        second = pool.submit(client.get, ACCOUNT, headers=browser)
        proceed.set()
        assert (
            first.result().json()["user"]["id"] == ALICE
            and second.result().json()["user"]["id"] == ALICE
        )
    assert len(exchanges) == 1
    restart()
    started.clear()
    proceed.clear()
    with ThreadPoolExecutor(2) as pool:
        pending = pool.submit(client.get, ACCOUNT, headers=browser)
        assert started.wait(3)
        assert client.post(ACCOUNT + "/logout", headers=browser).is_success
        proceed.set()
        assert pending.result().json()["user"] is None
    assert not saved_devices()
    restart()
    assert client.get(ACCOUNT, headers=browser).json()["user"] is None
