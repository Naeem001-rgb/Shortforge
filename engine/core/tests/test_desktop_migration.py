"""Snapshot and selection checks with real SQLite files and disposable XDG directories."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
from urllib.parse import quote

import pytest

from engine import installation as install
from engine.core import db


def files(path):
    path.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path / "shortforge.db")) as conn:
        conn.executescript(db.SCHEMA)
        conn.execute(
            "INSERT INTO clips(id,video_id,title,url,created_at,permission_note) VALUES ('clip','one','Title','https://example.test/clip','now',?)",
            (str(path) + "/creator note",),
        )
        conn.commit()
    return path


def read(path, statement, params=()):
    with closing(sqlite3.connect(path / "shortforge.db")) as conn:
        return conn.execute(statement, params).fetchall()


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg-data"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg-config"))
    for key in (
        "SHORTFORGE_DATA_DIR",
        "SHORTFORGE_LEGACY_DATA_DIR",
        "SHORTFORGE_LOCAL_ONLY",
        "SHORTFORGE_LOCAL_PASSWORD",
        "SUPABASE_URL",
        "SUPABASE_PUBLISHABLE_KEY",
    ):
        monkeypatch.delenv(key, raising=False)
    return tmp_path


def test_paths_verified_snapshots_wal_and_secrets(home):
    source = home / "Björk Library" / "data"
    account = files(source / "accounts" / "project" / "alice")
    original = account / "media" / "café clip.mp4"
    original.parent.mkdir()
    original.write_bytes(b"source bytes")
    # URI percent-escapes are case-insensitive. Also preserve the optional fragment.
    uri = "file://localhost" + quote(str(original)).replace("%C3", "%c3") + "#seconds=2"
    doc = {
        "media": [{"path": str(original)}, {"url": uri}],
        "notes": "a note about " + str(original),
    }
    raw = json.dumps(doc, ensure_ascii=True, indent=2).encode()
    project = account / "concat/projects/clip/edit/concat.json"
    project.parent.mkdir(parents=True)
    project.write_bytes(raw)
    digest = hashlib.sha256(raw).hexdigest()
    for pub in ("verified", "modified"):
        snapshot = account / "concat/publishing" / pub / "project/concat.json"
        snapshot.parent.mkdir(parents=True)
        snapshot.write_bytes(raw if pub == "verified" else b'{"tampered":true}')
    environment = source.parent / ".env"
    environment.write_text(
        "SHORTFORGE_LOCAL_ONLY=1\nSHORTFORGE_LOCAL_PASSWORD=fixture-passphrase\nSOME_PRIVATE_KEY=must-stay-out\n"
    )
    dest = home / "App Folder" / "workspace"
    with closing(sqlite3.connect(account / "shortforge.db")) as writer:
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("PRAGMA wal_autocheckpoint=0")
        writer.execute(
            "INSERT INTO assets(id,clip_id,kind,path,created_at) VALUES ('abc','clip','source',?,'now')",
            (str(original),),
        )
        writer.execute(
            "INSERT INTO jobs(id,type,clip_id,status,result) VALUES ('job','studio','clip','completed',?)",
            (json.dumps(doc, ensure_ascii=True),),
        )
        writer.execute(
            "INSERT INTO editor_projects VALUES ('clip',?,'now')",
            (json.dumps(doc, ensure_ascii=True),),
        )
        writer.execute(
            "INSERT INTO settings VALUES ('clone_model_path',?)", (json.dumps(uri),)
        )
        writer.execute("INSERT INTO settings VALUES ('unrelated',?)", (str(original),))
        writer.execute(
            "CREATE TABLE studio_publications(id TEXT PRIMARY KEY,project_revision TEXT NOT NULL)"
        )
        writer.executemany(
            "INSERT INTO studio_publications VALUES (?,?)",
            [(i, digest) for i in ("verified", "modified")],
        )
        writer.commit()
        assert (account / "shortforge.db-wal").stat().st_size
        install.prepare_workspace(dest, source)
    copied = dest / account.relative_to(source)
    new_media = dest / original.relative_to(source)
    assert new_media.read_bytes() == original.read_bytes()
    new_doc = json.loads((dest / project.relative_to(source)).read_text())
    assert new_doc["media"] == [
        {"path": str(new_media)},
        {"url": "file://localhost" + quote(str(new_media)) + "#seconds=2"},
    ]
    assert new_doc["notes"] == doc["notes"]
    assert read(copied, "SELECT permission_note FROM clips") == [
        (str(account) + "/creator note",)
    ]
    assert read(copied, "SELECT path FROM assets") == [(str(new_media),)]
    assert json.loads(read(copied, "SELECT result FROM jobs")[0][0]) == new_doc
    assert (
        json.loads(read(copied, "SELECT project FROM editor_projects")[0][0]) == new_doc
    )
    assert dict(read(copied, "SELECT key,value FROM settings")) == {
        "clone_model_path": json.dumps(new_doc["media"][1]["url"]),
        "unrelated": str(original),
    }
    verified = (copied / "concat/publishing/verified/project/concat.json").read_bytes()
    assert verified == (dest / project.relative_to(source)).read_bytes()
    revisions = dict(
        read(copied, "SELECT id,project_revision FROM studio_publications")
    )
    assert revisions == {
        "verified": hashlib.sha256(verified).hexdigest(),
        "modified": digest,
    }
    assert (
        hashlib.sha256(
            (copied / "concat/publishing/modified/project/concat.json").read_bytes()
        ).hexdigest()
        != digest
    )
    assert project.read_bytes() == raw
    assert read(account, "SELECT project_revision FROM studio_publications") == [
        (digest,),
        (digest,),
    ]
    marker = (dest / install.MARKER).read_text()
    assert "fixture-passphrase" not in marker and "must-stay-out" not in marker
    assert install.matches_imported_password(
        "fixture-passphrase", json.loads(marker)["local_password_verifier"]
    )


def test_empty_metadata_concurrent_import_and_repeat(home):
    old = files(home / "old" / "data")
    dest = install._installed_workspace()
    dest.mkdir(parents=True)
    (dest / ".directory").write_bytes(b"original desktop preferences")
    (old / ".directory").write_bytes(b"legacy preferences")
    with ThreadPoolExecutor(max_workers=3) as pool:
        assert (
            list(pool.map(lambda _: install.choose_workspace(old.parent), range(3)))
            == [dest] * 3
        )
    assert (dest / ".directory").read_bytes() == b"original desktop preferences"
    with closing(sqlite3.connect(dest / "shortforge.db")) as c:
        c.execute("UPDATE clips SET title='Edited after upgrade'")
        c.commit()
    install.prepare_workspace(dest, old)
    assert install.choose_workspace(old) == dest
    assert read(dest, "SELECT title FROM clips") == [("Edited after upgrade",)]
    assert read(old, "SELECT title FROM clips") == [("Title",)]


def test_switching_and_invalid_selection_preserve_both_libraries(home, monkeypatch):
    standard = files(install._installed_workspace())
    older = files(home / "nonstandard" / "data")
    chosen = install.choose_workspace(older.parent)
    assert chosen != standard and chosen == install.selected_workspace()
    assert chosen.parent.parent.name == "imports" and chosen.name == "workspace"
    assert (
        install.choose_workspace(chosen) == chosen
        and install.choose_workspace(older) == chosen
    )
    assert (install._config_dir() / "active-workspace").stat().st_mode & 0o777 == 0o600
    fake = home / "other"
    fake.mkdir()
    with closing(sqlite3.connect(fake / "shortforge.db")) as c:
        c.execute("CREATE TABLE clips(id INTEGER, title TEXT)")
    with pytest.raises(ValueError, match="must contain"):
        install.choose_workspace(fake)
    assert install.selected_workspace() == chosen
    root = home / "pkg"
    root.mkdir()
    (root / "desktop-release.json").write_text(
        json.dumps(
            {
                "format": 1,
                "supabase_url": "https://example.supabase.co",
                "supabase_publishable_key": "sb_publishable_test",
            }
        )
    )
    install.configure(root)
    assert Path(install.os.environ["SHORTFORGE_DATA_DIR"]) == chosen
    custom = home / "custom"
    monkeypatch.setenv("SHORTFORGE_DATA_DIR", str(custom))
    install.configure(root)
    assert custom.is_dir() and not (custom / "shortforge.db").exists()
    assert install.choose_workspace(None) == standard
    assert install.selected_workspace() == standard
    assert (
        standard.joinpath("shortforge.db").is_file()
        and chosen.joinpath("shortforge.db").is_file()
    )


def test_interrupted_snapshot_preserves_original_dest_and_retry(home, monkeypatch):
    source = files(home / "data")
    (source / "media.mp4").write_bytes(b"source")
    standard = install._installed_workspace()
    standard.mkdir(parents=True)
    (standard / ".DS_Store").write_bytes(b"settings")
    real = install.shutil.copy2

    def interrupted(src, dst, *args, **kwargs):
        if Path(src).name == "media.mp4":
            raise OSError("disk full")
        return real(src, dst, *args, **kwargs)

    with monkeypatch.context() as m:
        m.setattr(install.shutil, "copy2", interrupted)
        with pytest.raises(OSError, match="disk full"):
            install.choose_workspace(source)
    assert list(standard.iterdir()) == [standard / ".DS_Store"]
    assert source.joinpath("media.mp4").read_bytes() == b"source"
    assert install.choose_workspace(source) == standard
    assert standard.joinpath("media.mp4").read_bytes() == b"source"


def test_confined_links_and_active_lease(home):
    import fcntl

    source = files(home / "old")
    (source / "notes").symlink_to(home / "outside")
    new = install._installed_workspace()
    with pytest.raises(RuntimeError, match="library link"):
        install.prepare_workspace(new, source)
    assert not new.exists()
    lease = new.parent / ".workspace-install.lock"
    with lease.open("rb") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        assert install.workspace_migrating()
    assert not install.workspace_migrating()


@pytest.mark.parametrize("active_import", [False, True])
def test_editor_can_only_read_active_account_in_all_workspace_selections(
    home, monkeypatch, active_import
):
    import subprocess
    from engine.core import accounts, db, sandbox

    if not sandbox.network_isolation_available():
        pytest.skip("Native editor isolation requires Bubblewrap")
    standard = install._installed_workspace()
    inactive = standard.parent / "imports" / ("c" * 64) / "workspace"
    active, other = (inactive, standard) if active_import else (standard, inactive)
    private_paths = []
    for n, store in enumerate((active, other)):
        old = standard.parent.parent / ("previous-" + str(n)) / "data"
        old.mkdir(parents=True)
        (old / "old-media").write_text("private")
        (old.parent / ".env").write_text("private")
        store.mkdir(parents=True)
        (store / install.MARKER).write_text(json.dumps({"previous_data": str(old)}))
        private_paths.extend((old / "old-media", old.parent / ".env"))
    monkeypatch.setattr(db, "DATA_DIR", active)
    token = accounts.subject.set("11111111-1111-4111-8111-111111111111")
    try:
        owner = db.workspace_dir()
        owner.mkdir(parents=True)
        media = owner / "own-footage"
        media.write_text("allowed")
        for path in (owner.parent / "other-user" / "footage", other / "footage"):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("private")
            private_paths.append(path)
        # The editor sees its own footage. Inactive copies and preserved originals are masked.
        args = [
            "/usr/bin/python3",
            "-c",
            """import pathlib, sys
assert pathlib.Path(sys.argv[1]).read_text() == "allowed"
for path in map(pathlib.Path, sys.argv[2:]):
    try:
        assert not path.read_bytes()
    except (FileNotFoundError, PermissionError):
        pass
""",
            str(media),
            *map(str, private_paths),
        ]
        subprocess.run(sandbox.offline_editor_command(args), check=True, timeout=8)
    finally:
        accounts.subject.reset(token)
