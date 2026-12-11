#!/usr/bin/env python3
"""Check remembered sign-in in three fresh installed processes on a disposable native runner."""

from contextlib import contextmanager
import os
from pathlib import Path
import secrets
import shlex
import subprocess
import sys
from tempfile import TemporaryDirectory


@contextmanager
def ephemeral_keychain(root):
    if sys.platform != "darwin":
        yield
        return
    security = "/usr/bin/security"
    previous = shlex.split(
        subprocess.check_output([security, "list-keychains", "-d", "user"], text=True)
    )
    default = shlex.split(
        subprocess.check_output([security, "default-keychain", "-d", "user"], text=True)
    )
    test = str(root / "qa.keychain-db")
    password = secrets.token_urlsafe(30)
    subprocess.run([security, "create-keychain", "-p", password, test], check=True)
    try:
        subprocess.run([security, "unlock-keychain", "-p", password, test], check=True)
        subprocess.run(
            [security, "list-keychains", "-d", "user", "-s", test, *previous],
            check=True,
        )
        subprocess.run(
            [security, "default-keychain", "-d", "user", "-s", test], check=True
        )
        yield
    finally:
        if default:
            subprocess.run(
                [security, "default-keychain", "-d", "user", "-s", default[0]],
                check=True,
            )
        subprocess.run(
            [security, "list-keychains", "-d", "user", "-s", *previous], check=True
        )
        subprocess.run([security, "delete-keychain", test], check=True)


def exercise(stage, root):
    from fastapi.testclient import TestClient
    import httpx
    from engine.core import accounts
    from engine.core.app import app

    uid = "920cf567-8dd8-445d-9bf7-536aec78a3c0"
    counter = root / "issuer-generation"

    def provider(method, path, **kwargs):
        if path == "/auth/v1/logout?scope=local":
            return httpx.Response(204)
        assert method == "POST" and path.startswith("/auth/v1/token?")
        generation = int(counter.read_text()) if counter.exists() else 0
        if path.endswith("grant_type=refresh_token"):
            assert kwargs["json"]["refresh_token"] == f"test-renew-{generation}"
        else:
            assert stage == "signin" and path.endswith("grant_type=password")
        counter.write_text(str(generation + 1))
        return httpx.Response(
            200,
            json={
                "access_token": f"test-access-{generation + 1}",
                "refresh_token": f"test-renew-{generation + 1}",
                "expires_in": 3600,
                "user": {"id": uid, "email": "native@example.test"},
            },
        )

    accounts.provider = provider
    origin = "http://127.0.0.1:8787"
    headers = {"Origin": origin}
    proof = root / "test-browser"
    entry = "/api/security/account"
    with TestClient(app, base_url=origin) as client:
        if stage == "signin":
            response = client.post(
                entry + "/login",
                headers=headers,
                json={
                    "email": "native@example.test",
                    "password": "local-test-only",
                    "remember": True,
                },
            )
            response.raise_for_status()
            assert response.json()["remembered"], (
                "OS credential store did not save the session"
            )
            proof.write_text(response.headers[accounts.BROWSER_HEADER])
        else:
            headers[accounts.BROWSER_HEADER] = proof.read_text()
            result = client.get(entry, headers=headers).json()
            if stage == "signed-out":
                assert result["user"] is None
            else:
                assert result["remembered"] and result["user"]["id"] == uid
                assert client.post(entry + "/logout", headers=headers).is_success
    print(
        "Verified", stage, "using the installed runtime and this OS's credential store."
    )


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "--stage":
        exercise(sys.argv[2], Path(sys.argv[3]))
    elif sys.argv[1:] == ["--disposable"]:
        with TemporaryDirectory(prefix="shortforge-os-account-") as folder:
            root = Path(folder)
            env = os.environ.copy()
            for name in (
                "SHORTFORGE_KEY_STORAGE",
                "SHORTFORGE_LOCAL_ONLY",
                "SHORTFORGE_LOCAL_PASSWORD",
            ):
                env.pop(name, None)
            env.update(
                SUPABASE_URL="https://shortforgereleaseqa1.supabase.co",
                SUPABASE_PUBLISHABLE_KEY="sb_publishable_synthetic_native_test",
                SHORTFORGE_DATA_DIR=str(root / "data"),
                SHORTFORGE_PRIVATE_KEYS_DIR=str(root / "keys"),
            )
            with ephemeral_keychain(root):
                for step in ("signin", "restart-and-signout", "signed-out"):
                    subprocess.run(
                        [sys.executable, "-IB", __file__, "--stage", step, str(root)],
                        env=env,
                        timeout=35,
                        check=True,
                    )
    else:
        raise SystemExit(
            "Run the packaged Python with this script and --disposable in a disposable Windows/Mac test account."
        )
