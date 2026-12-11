"""Prepare the current user's writable workspace before importing the engine."""

from contextlib import ExitStack, closing
import hashlib
import hmac
import json
import os
import re
from pathlib import Path
import shutil
import sqlite3
import sys
from tempfile import NamedTemporaryFile, TemporaryDirectory
from urllib.parse import urlsplit, urlunsplit

from dotenv import dotenv_values, load_dotenv

from . import file_lock


MARKER = ".shortforge-desktop.json"
DESKTOP_FILES = {".directory", ".DS_Store"}
ACCOUNT_ENV = (
    "SUPABASE_URL",
    "SUPABASE_PUBLISHABLE_KEY",
    "SHORTFORGE_LOCAL_ONLY",
)


def _password_digest(password, salt):
    return hashlib.scrypt(
        password.encode(), salt=salt, n=2**15, r=8, p=1, maxmem=64 * 1024**2
    )


def matches_imported_password(password, verifier):
    try:
        salt, digest = (bytes.fromhex(part) for part in verifier.split("."))
        return (
            len(salt) == 16
            and len(digest) == 64
            and hmac.compare_digest(_password_digest(password, salt), digest)
        )
    except (ValueError, TypeError):
        return False


def user_data_base() -> Path:
    if os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData/Local")
    elif sys.platform == "darwin":
        base = Path.home() / "Library/Application Support"
    else:
        base = Path(os.getenv("XDG_DATA_HOME") or Path.home() / ".local/share")
    return base / "ShortForge"


def user_config_base() -> Path:
    if os.name == "nt" or sys.platform == "darwin":
        return user_data_base() / "config"
    return Path(os.getenv("XDG_CONFIG_HOME") or Path.home() / ".config") / "ShortForge"


def _config_dir():
    return user_config_base()


def _installed_workspace():
    return user_data_base().resolve() / "workspace"


def _legacy_folder():
    explicit = os.environ.get("SHORTFORGE_LEGACY_DATA_DIR")
    if explicit:
        source = Path(explicit).expanduser().resolve()
        if not _is_library(source):
            raise RuntimeError(
                "The selected previous ShortForge library could not be found."
            )
        return source
    pointer = _config_dir() / "development-workspace"
    candidates = []
    if pointer.is_file() and not pointer.is_symlink():
        candidates.append(Path(pointer.read_text(encoding="utf-8").strip()))
    # A new Mac installation should not request access to Documents just to
    # look for a checkout. Existing users can choose it through the native picker.
    if sys.platform != "darwin":
        candidates.append(Path.home() / "Documents" / "ShortForge" / "data")
    for folder in candidates:
        if (
            folder.is_absolute()
            and _is_library(folder)
            and (folder.parent / "engine/core/db.py").is_file()
        ):
            return folder.resolve()
    return None


def _is_library(path):
    """Recognise ShortForge's catalog, including an account-only installation."""
    if not path.is_dir():
        return False
    for database in (
        path / "shortforge.db",
        *(path / "accounts").glob("*/*/shortforge.db"),
    ):
        if not database.is_file() or database.is_symlink():
            continue
        try:
            with closing(
                sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)
            ) as conn:
                clips = {row[1] for row in conn.execute("PRAGMA table_info(clips)")}
                assets = {row[1] for row in conn.execute("PRAGMA table_info(assets)")}
                if {"id", "video_id", "title", "url", "created_at"} <= clips and {
                    "id",
                    "clip_id",
                    "path",
                } <= assets:
                    return True
        except sqlite3.DatabaseError:
            continue
    return False


def _atomic_setting(path, value):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=path.parent, delete=False
    ) as stream:
        temp = Path(stream.name)
        try:
            stream.write(value)
            stream.flush()
            os.fsync(stream.fileno())
        except BaseException:
            temp.unlink(missing_ok=True)
            raise
    try:
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def selected_workspace():
    """Read a previous OS-owner choice under the fixed application data root."""
    standard = _installed_workspace()
    choice = _config_dir() / "active-workspace"
    if not choice.exists():
        return standard
    if choice.is_symlink() or not choice.is_file():
        raise RuntimeError(
            "Choose your ShortForge library again from the application menu."
        )
    key = choice.read_text().strip()
    if key == "default":
        return standard
    if not re.fullmatch("[0-9a-f]{64}", key):
        raise RuntimeError(
            "Choose your ShortForge library again from the application menu."
        )
    path = standard.parent / "imports" / key / "workspace"
    if (
        path.resolve() != path.absolute()
        or not (path / MARKER).is_file()
        or not _is_library(path)
    ):
        raise RuntimeError(
            "The selected library has moved. Choose a previous library or return to the default library from the application menu."
        )
    return path


def _desktop_metadata(path):
    """Return harmless desktop metadata, or None for an occupied destination."""
    if not path.exists():
        return []
    if path.is_symlink() or not path.is_dir():
        return None
    entries = list(path.iterdir())
    if all(
        e.name in DESKTOP_FILES and e.is_file() and not e.is_symlink() for e in entries
    ):
        return entries
    return None


def _import_source(path):
    marker = path / MARKER
    if marker.is_file() and not marker.is_symlink():
        try:
            return json.loads(marker.read_text()).get("previous_data")
        except (ValueError, AttributeError):
            pass
    return None


def desktop_library_roots(active):
    """Locations containing private desktop libraries and their preserved originals."""
    standard = _installed_workspace()
    imports = standard.parent / "imports"
    installed = [standard, active]
    if imports.is_dir() and not imports.is_symlink():
        installed.extend(
            p
            for p in imports.glob("*/workspace")
            if not p.is_symlink() and re.fullmatch("[0-9a-f]{64}", p.parent.name)
        )
    previous = {_import_source(folder) for folder in installed}
    previous.add(os.getenv("SHORTFORGE_PREVIOUS_DATA_DIR"))
    originals = {
        Path(name).resolve()
        for name in previous
        if isinstance(name, str)
        and Path(name).is_absolute()
        and Path(name).is_dir()
        and Path(name).resolve() not in (Path("/"), Path.home(), standard.parent)
    }
    return {p for p in (standard, imports) if p.is_dir()}, originals


def choose_workspace(selected):
    """Import an owner-selected installation, or restore the default selection."""
    standard = _installed_workspace().absolute()
    standard.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    setting = _config_dir() / "active-workspace"
    with (standard.parent / ".workspace-selection.lock").open("a") as selection:
        file_lock.lock(selection)
        if selected is None or Path(selected).expanduser().resolve() == standard:
            _atomic_setting(setting, "default")
            return standard
        source = Path(selected).expanduser().resolve()
        if not _is_library(source):
            source = source / "data"
        if not _is_library(source):
            raise ValueError(
                "Choose the previous ShortForge project folder or its data folder. It must contain a ShortForge library."
            )
        if source.parent.parent.name == "accounts":
            raise ValueError(
                "Choose the full ShortForge data folder, including its accounts folder."
            )
        imports = standard.parent / "imports"
        if source.is_relative_to(standard.parent):
            if (
                source.name == "workspace"
                and source.parent.parent == imports
                and re.fullmatch("[0-9a-f]{64}", source.parent.name)
                and _import_source(source)
            ):
                _atomic_setting(setting, source.parent.name)
                return source
            raise ValueError(
                "Choose a complete ShortForge workspace, rather than a folder inside it."
            )
        if _desktop_metadata(standard) is not None:
            prepare_workspace(standard, source)
        if _import_source(standard) == str(source):
            _atomic_setting(setting, "default")
            return standard
        key = hashlib.sha256(os.fsencode(source)).hexdigest()
        destination = imports / key / "workspace"
        prepare_workspace(destination, source)
        if _import_source(destination) != str(source) or not _is_library(destination):
            raise RuntimeError(
                "A different library already exists at this import location. Existing data was kept."
            )
        _atomic_setting(setting, key)
        return destination


def workspace_migrating():
    """A running import holds an exclusive lease for this specific workspace."""
    explicit = os.getenv("SHORTFORGE_DATA_DIR")
    dest = Path(explicit).expanduser() if explicit else selected_workspace()
    try:
        with (dest.parent / ".workspace-install.lock").open("rb") as lock:
            if not file_lock.try_lock(lock, shared=True):
                return True
    except FileNotFoundError:
        pass
    return False


def _linked(path):
    return path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction())


def _inventory(root):
    files = {}
    folders = []

    def abort(error):
        raise error

    for base, dirs, names in os.walk(root, onerror=abort):
        base = Path(base)
        dirs.sort()
        if base == root:
            # Binaries are delivered with the application. Models and original
            # media live outside runtime and are part of the user's workspace.
            dirs[:] = [name for name in dirs if name != "runtime"]
        for name in dirs[:]:
            if _linked(base / name):
                dirs.remove(name)
                names.append(name)
        folders.append(base.relative_to(root))
        for name in names:
            path = base / name
            if name.endswith((".db-wal", ".db-shm", ".db-journal")):
                continue
            if path == root / MARKER:
                continue
            stat = path.lstat()
            files[path.relative_to(root)] = (
                stat.st_mode,
                stat.st_size,
                stat.st_mtime_ns,
            )
    return folders, files


def _moved_path(value, old, new):
    if isinstance(value, str):
        if value.lower().startswith("file:"):
            uri = urlsplit(value)
            # url2pathname handles percent escapes, Windows drive prefixes and UNC paths.
            from urllib.request import url2pathname

            authority = (
                uri.netloc if uri.netloc.lower() not in {"", "localhost"} else ""
            )
            if authority and os.name != "nt":
                return value
            decoded = url2pathname(("//" + authority if authority else "") + uri.path)
            path = Path(decoded)
            if path.is_relative_to(old):
                moved = urlsplit((new / path.relative_to(old)).as_uri())
                return urlunsplit(
                    (
                        "file",
                        moved.netloc or (uri.netloc if not authority else ""),
                        moved.path,
                        uri.query,
                        uri.fragment,
                    )
                )
        elif value.startswith(str(old) + os.sep) or value == str(old):
            return str(new) + value[len(str(old)) :]
        elif os.name == "nt":
            path = Path(value)
            if path.is_absolute() and path.is_relative_to(old):
                moved = new / path.relative_to(old)
                return (
                    moved.as_posix()
                    if "/" in value and "\\" not in value
                    else str(moved)
                )
    elif isinstance(value, list):
        return [_moved_path(entry, old, new) for entry in value]
    elif isinstance(value, dict):
        return {key: _moved_path(entry, old, new) for key, entry in value.items()}
    return value


def _repair_db(conn, source, destination):
    # Only fields that store paths or structured project/job data are translated.
    for table, column, structured in (
        ("assets", "path", False),
        ("jobs", "result", True),
        ("editor_projects", "project", True),
        ("settings", "value", True),
    ):
        if column not in {r[1] for r in conn.execute(f'PRAGMA table_info("{table}")')}:
            continue
        where = (
            " WHERE key IN ('piper_model','whisper_model','clone_model_path','clone_vocab_path','clone_config_path')"
            if table == "settings"
            else ""
        )
        # URI escaping and JSON Unicode escaping both change the stored bytes.
        # Compare decoded fields and stream rows; a SQL substring filter can miss them.
        rows = conn.execute(f'SELECT rowid,"{column}" FROM "{table}"{where}')
        for row, stored in rows:
            encoded = structured
            if structured:
                try:
                    value = json.loads(stored)
                except (ValueError, TypeError):
                    if table != "settings":
                        continue
                    # Some early local settings stored a plain path.
                    encoded = False
                    value = stored
            else:
                value = stored
            moved = _moved_path(value, source, destination)
            if moved != value:
                conn.execute(
                    f'UPDATE "{table}" SET "{column}"=? WHERE rowid=?',
                    (
                        json.dumps(moved, ensure_ascii=False) if encoded else moved,
                        row,
                    ),
                )


def _rebase_manifest(copied, raw, source, destination):
    try:
        content = json.loads(raw)
    except (ValueError, UnicodeError):
        # Preserve an already damaged optional edit or publishing snapshot verbatim.
        return None
    updated = _moved_path(content, source, destination)
    if updated == content:
        return None
    encoded = json.dumps(updated, ensure_ascii=False).encode()
    copied.write_bytes(encoded)
    return hashlib.sha256(encoded).hexdigest()


def _repair_publications(database, files, relative_db, source, destination, stage):
    columns = {r[1] for r in database.execute("PRAGMA table_info(studio_publications)")}
    if not {"id", "project_revision"} <= columns:
        return
    for identity, revision in database.execute(
        "SELECT id,project_revision FROM studio_publications"
    ):
        if not identity or Path(identity).name != identity:
            continue
        relative = (
            relative_db.parent / "concat/publishing" / identity / "project/concat.json"
        )
        # Only regular snapshotted files may acquire a replacement review digest.
        if relative not in files or (source / relative).is_symlink():
            continue
        copied = stage / relative
        raw = copied.read_bytes()
        if hashlib.sha256(raw).hexdigest() != revision:
            continue
        new_revision = _rebase_manifest(copied, raw, source, destination)
        if new_revision:
            database.execute(
                "UPDATE studio_publications SET project_revision=? WHERE id=? AND project_revision=?",
                (new_revision, identity, revision),
            )
            shutil.copystat(source / relative, copied)


def _snapshot(source, destination, stage):
    folders, files = _inventory(source)
    for folder in folders:
        # The outer staging root is private. On Windows, inner directories
        # must inherit its DACL so future editor grants reach restored projects.
        (stage / folder).mkdir(
            mode=0o777 if os.name == "nt" else 0o700, parents=True, exist_ok=True
        )
    with ExitStack() as opened:
        databases = []
        libraries = []
        for relative in files:
            original, copied = source / relative, stage / relative
            if _linked(original):
                link = original.resolve()
                if not link.is_relative_to(source) or link.is_relative_to(
                    source / "runtime"
                ):
                    raise RuntimeError(
                        f"ShortForge could not migrate the library link {relative}. The original library is intact."
                    )
                try:
                    copied.symlink_to(
                        os.path.relpath(
                            stage / link.relative_to(source), copied.parent
                        ),
                        target_is_directory=link.is_dir(),
                    )
                except OSError as exc:
                    if os.name != "nt" or getattr(exc, "winerror", None) != 1314:
                        raise
                    # Standard Windows accounts can copy a verified internal
                    # file or create a directory junction without symlink rights.
                    if link.is_file():
                        shutil.copy2(link, copied)
                    elif link.is_dir():
                        import _winapi

                        _winapi.CreateJunction(
                            str(destination / link.relative_to(source)), str(copied)
                        )
                    else:
                        raise RuntimeError(
                            f"Could not restore a missing library link: {relative}"
                        ) from exc
            elif original.suffix == ".db":
                reader = opened.enter_context(
                    closing(sqlite3.connect(original.as_uri() + "?mode=ro", uri=True))
                )
                version = reader.execute("PRAGMA data_version").fetchone()[0]
                databases.append((reader, version))
                with closing(sqlite3.connect(copied)) as database:
                    reader.backup(database)
                    if original.name == "shortforge.db":
                        libraries.append(relative)
                        with database:
                            _repair_db(database, source, destination)
                    if database.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                        raise RuntimeError(
                            "ShortForge could not verify the copied library database."
                        )
                copied.chmod(0o600)
            elif original.is_file():
                if os.name == "nt":
                    # Avoid importing an owner-protected Windows source DACL.
                    with original.open("rb") as src, copied.open("xb") as dst:
                        shutil.copyfileobj(src, dst, 1024 * 1024)
                    shutil.copystat(original, copied)
                else:
                    shutil.copy2(original, copied)
                if original.name == "concat.json" and ("concat", "projects") in zip(
                    relative.parts, relative.parts[1:]
                ):
                    if _rebase_manifest(
                        copied, copied.read_bytes(), source, destination
                    ):
                        shutil.copystat(original, copied)
            else:
                raise RuntimeError(
                    f"Unsupported item in the previous library: {relative}"
                )
        for relative in libraries:
            with closing(sqlite3.connect(stage / relative)) as database, database:
                _repair_publications(
                    database, files, relative, source, destination, stage
                )
        if any(
            c.execute("PRAGMA data_version").fetchone()[0] != version
            for c, version in databases
        ) or _inventory(source) != (folders, files):
            raise RuntimeError(
                "The previous library changed during migration. Finish your edit and open ShortForge again."
            )


def prepare_workspace(destination, source=None):
    """Publish a verified snapshot once. Subsequent installs reuse it."""
    if destination.is_symlink():
        raise RuntimeError("The installed workspace cannot be a symbolic link.")
    destination = destination.resolve()
    parent = destination.parent
    parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (parent / ".workspace-install.lock").open("a") as lock:
        file_lock.lock(lock)
        if _desktop_metadata(destination) is None:
            return
        if not source:
            destination.mkdir(mode=0o700, exist_ok=True)
            return
        source = source.resolve()
        if destination.is_relative_to(source) or source.is_relative_to(destination):
            raise ValueError("The old and new library folders must be separate.")
        with TemporaryDirectory(prefix=".shortforge-upgrade-", dir=parent) as temporary:
            stage = Path(temporary) / "snapshot"
            stage.mkdir(mode=0o700)
            try:
                _snapshot(source, destination, stage)
            except sqlite3.DatabaseError as exc:
                raise RuntimeError(
                    "ShortForge could not verify a database in the previous library. The original library is intact."
                ) from exc
            record = {"format": 1, "previous_data": str(source)}
            # Preserve a customer's configured account project and explicitly
            # chosen local-only mode. These settings stay on this computer.
            env = source.parent / ".env"
            if env.is_file() and not env.is_symlink():
                old = dotenv_values(env, interpolate=False)
                record["account_settings"] = {
                    k: old[k] for k in ACCOUNT_ENV if old.get(k)
                }
                if old.get("SHORTFORGE_LOCAL_ONLY") == "1" and old.get(
                    "SHORTFORGE_LOCAL_PASSWORD"
                ):
                    salt = os.urandom(16)
                    record["local_password_verifier"] = (
                        salt.hex()
                        + "."
                        + _password_digest(old["SHORTFORGE_LOCAL_PASSWORD"], salt).hex()
                    )
            marker = stage / MARKER
            marker.write_text(json.dumps(record))
            marker.chmod(0o600)
            metadata = _desktop_metadata(destination)
            if metadata is None:
                raise RuntimeError(
                    "The destination library changed while importing. Both originals were kept."
                )
            if not metadata:
                # Windows cannot replace an existing directory, even an empty one.
                if os.name == "nt" and destination.is_dir():
                    destination.rmdir()
                stage.replace(destination)
                return
            for item in metadata:
                saved = stage / item.name
                if saved.is_symlink():
                    saved.unlink()
                if saved.is_dir():
                    raise RuntimeError(
                        "The previous and current folders use conflicting desktop metadata. Existing libraries were kept."
                    )
                shutil.copy2(item, saved)
            # Retain the desktop's metadata even if publishing the snapshot fails.
            previous = Path(temporary) / "previous"
            destination.rename(previous)
            try:
                stage.replace(destination)
            except BaseException:
                previous.replace(destination)
                raise


def configure(root):
    """Select the release's assets and user data; keep source entry points working."""
    package = root / "desktop-release.json"
    destination = _installed_workspace()
    marker = destination / MARKER
    if not package.is_file():
        env = root / ".env"
        if env.is_file() and not env.is_symlink() and os.name != "nt":
            env.chmod(0o600)
        load_dotenv(env)
        source = (root / "data").resolve()
        if "SHORTFORGE_DATA_DIR" not in os.environ and _is_library(source):
            if marker.is_file() and json.loads(marker.read_text()).get(
                "previous_data"
            ) == str(source):
                os.environ["SHORTFORGE_DATA_DIR"] = str(destination)
                os.environ["SHORTFORGE_PREVIOUS_DATA_DIR"] = str(source)
            else:
                config = _config_dir()
                config.mkdir(mode=0o700, parents=True, exist_ok=True)
                _atomic_setting(config / "development-workspace", str(source))
        return

    release = json.loads(package.read_text())
    if release.get("format") != 1:
        raise RuntimeError("ShortForge could not read its installed release settings.")
    explicit_data = os.environ.get("SHORTFORGE_DATA_DIR")
    if explicit_data:
        destination = Path(explicit_data).expanduser().absolute()
        source = (
            _legacy_folder() if os.environ.get("SHORTFORGE_LEGACY_DATA_DIR") else None
        )
    else:
        destination = selected_workspace()
        source = (
            _legacy_folder() if _desktop_metadata(destination) is not None else None
        )
    prepare_workspace(destination, source)
    os.environ["SHORTFORGE_DATA_DIR"] = str(destination)
    marker = destination / MARKER
    if marker.is_file():
        record = json.loads(marker.read_text())
        for key, value in record.get("account_settings", {}).items():
            if key in ACCOUNT_ENV and isinstance(value, str):
                os.environ.setdefault(key, value)
        if "local_password_verifier" in record:
            os.environ["SHORTFORGE_LOCAL_PASSWORD_VERIFIER"] = record[
                "local_password_verifier"
            ]
        previous = Path(record["previous_data"])
        if previous.is_absolute():
            os.environ["SHORTFORGE_PREVIOUS_DATA_DIR"] = str(previous)
            # The old unpacked extension keeps its original ID and trusted queue.
            os.environ["SHORTFORGE_PREVIOUS_SCOUT_PATH"] = str(
                previous.parent / "extension/dist"
            )
    if os.environ.get("SHORTFORGE_LOCAL_ONLY") != "1":
        os.environ.setdefault("SUPABASE_URL", release["supabase_url"])
        os.environ.setdefault(
            "SUPABASE_PUBLISHABLE_KEY", release["supabase_publishable_key"]
        )
    if release.get("scout_extension_id"):
        os.environ["SHORTFORGE_SCOUT_EXTENSION_ID"] = release["scout_extension_id"]
