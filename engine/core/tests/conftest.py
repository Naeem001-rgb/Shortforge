"""Shared test setup for the core engine tests.

pytest finds fixtures in a `conftest.py` automatically, so every test file in this
folder can ask for `client` without importing anything. Keeping the one copy here
means the three core test files cannot drift apart.
"""

from fastapi.testclient import TestClient
import pytest

from engine.core import accounts, db
from engine.core.app import app


ORIGIN = "http://127.0.0.1:8787"


def unlock_local(client, origin=ORIGIN):
    response = client.post(
        "/api/security/account/local",
        headers={"Origin": origin, accounts.BROWSER_HEADER: ""},
        json={"password": "test-workspace-password"},
    )
    assert response.is_success, response.text
    return {
        accounts.BROWSER_HEADER: response.headers[accounts.BROWSER_HEADER],
        "Origin": origin,
    }


@pytest.fixture
def client(tmp_path, monkeypatch):
    """A throwaway API client with its own empty data folder and no real API keys."""
    monkeypatch.setattr(db, "DATA_DIR", tmp_path)
    for key in db.SECRET_SETTINGS:
        monkeypatch.delenv(key.upper(), raising=False)
    with TestClient(app, base_url=ORIGIN) as session:
        if accounts.local_only():
            session.headers[accounts.BROWSER_HEADER] = unlock_local(session)[
                accounts.BROWSER_HEADER
            ]
        yield session
