"""Remember an explicitly trusted browser using an OS-protected encryption key."""

from contextlib import contextmanager
from dataclasses import dataclass, field, replace
import json
import secrets
import time

from cryptography.fernet import Fernet, InvalidToken

from . import db, private_storage

MAX_AGE = 30 * 86400


@dataclass(frozen=True)
class Device:
    project: str
    # Only the SHA-256 identity of the opaque browser handle reaches disk.
    browser: str
    origin: str
    uid: str
    deadline: int
    generation: str
    encrypted: bytes = field(repr=False, default=b"")

    def binding(self):
        return [
            self.project,
            self.browser,
            self.origin,
            self.uid,
            self.deadline,
            self.generation,
        ]

    def with_refresh(self, refresh: str):
        payload = json.dumps([self.binding(), refresh]).encode()
        return replace(self, encrypted=_cipher().encrypt(payload))

    def refresh_token(self):
        binding, refresh = json.loads(_cipher().decrypt(self.encrypted))
        if binding != self.binding() or not isinstance(refresh, str) or not refresh:
            raise InvalidToken
        return refresh


def _cipher():
    # A copied Library and its public project configuration cannot unlock a login.
    return Fernet(
        private_storage.master_key(str(db.DATA_DIR.resolve()), require_os=True)
    )


@contextmanager
def _database():
    from .security import connect

    with connect() as conn:
        conn.execute("""CREATE TABLE IF NOT EXISTS remembered_browsers (
            project TEXT NOT NULL, browser TEXT NOT NULL, origin TEXT NOT NULL,
            uid TEXT NOT NULL, deadline INTEGER NOT NULL, generation TEXT NOT NULL,
            encrypted BLOB NOT NULL, PRIMARY KEY (project, browser))""")
        yield conn


def existing(project):
    if not (db.DATA_DIR / "security/access.db").is_file():
        return []
    with _database() as conn:
        conn.execute(
            "DELETE FROM remembered_browsers WHERE deadline<=?", (int(time.time()),)
        )
        rows = conn.execute(
            "SELECT project,browser,origin,uid,deadline,generation,encrypted "
            "FROM remembered_browsers WHERE project=?",
            (project,),
        )
        return [Device(*row) for row in rows]


def prepare(project, browser, origin, uid, refresh):
    device = Device(
        project, browser, origin, uid, int(time.time()) + MAX_AGE, secrets.token_hex(16)
    )
    return device.with_refresh(refresh)


def replace_device(previous, device):
    if not previous and not device:
        return
    with _database() as conn:
        if previous:
            conn.execute(
                "DELETE FROM remembered_browsers WHERE project=? AND browser=? AND generation=?",
                (previous.project, previous.browser, previous.generation),
            )
        if device:
            conn.execute(
                "INSERT OR REPLACE INTO remembered_browsers "
                "(project,browser,origin,uid,deadline,generation,encrypted) "
                "VALUES(?,?,?,?,?,?,?)",
                (*device.binding(), device.encrypted),
            )
            conn.execute(
                "INSERT INTO audit(at,event,client_id) VALUES(?,?,?)",
                (time.time(), "Remembered browser sign-in", device.browser),
            )


def rotate(device, refresh):
    updated = replace(device, deadline=int(time.time()) + MAX_AGE).with_refresh(refresh)
    # An older request finishing after sign-out or a new sign-in cannot restore its row.
    with _database() as conn:
        changed = conn.execute(
            "UPDATE remembered_browsers SET encrypted=?, deadline=? "
            "WHERE project=? AND browser=? AND generation=? AND encrypted=?",
            (
                updated.encrypted,
                updated.deadline,
                device.project,
                device.browser,
                device.generation,
                device.encrypted,
            ),
        ).rowcount
    return updated if changed else None


def forget(device):
    # Revocation works even while the keyring is locked or the provider is offline.
    replace_device(device, None)
