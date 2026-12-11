"""Seatbelt policy for the native Mac editor and its subprocesses."""

from pathlib import Path

from engine.installation import (
    MARKER,
    desktop_library_roots,
    user_data_base,
    user_config_base,
)
from . import db
from .private_storage import key_directory


def offline_command(command, app_root):
    workspace = db.workspace_dir().resolve()
    stores, originals = desktop_library_roots(db.DATA_DIR)
    # The source checkout can keep its verified Concat bundle inside its data tree.
    program = (app_root / "data/runtime/concat").resolve()
    parameters = {"workspace": workspace, "program": program}
    rules = ["(version 1)", "(allow default)", "(deny network*)"]
    for n, directory in enumerate(sorted(stores | originals | {db.DATA_DIR})):
        key = f"store{n}"
        parameters[key] = directory
        rules.append(
            f'(deny file-read* file-write* (require-all (subpath (param "{key}")) '
            '(require-not (subpath (param "workspace"))) (require-not (subpath (param "program")))))'
        )
    private = {
        app_root / ".env",
        key_directory(),
        Path.home() / ".local/share/ShortForge/private-keys",
        Path.home() / "Library/Keychains",
        user_data_base() / "desktop",
        user_config_base(),
        db.DATA_DIR / "security",
        db.DATA_DIR / MARKER,
        workspace / "security",
        *(path.parent / ".env" for path in originals),
        *(
            workspace / name
            for name in ("shortforge.db", "shortforge.db-wal", "shortforge.db-shm")
        ),
    }
    if workspace == db.DATA_DIR:
        private.add(workspace / "accounts")
    for n, path in enumerate(sorted(private)):
        key = f"private{n}"
        parameters[key] = path
        rules.append(f'(deny file-read* file-write* (subpath (param "{key}")))')
    # Parameter values stay outside the policy source, including quotes or
    # non-ASCII characters in a customer's home or library folder.
    options = []
    for key, value in parameters.items():
        options.extend(["-D", f"{key}={Path(value).resolve()}"])
    return ["/usr/bin/sandbox-exec", *options, "-p", "\n".join(rules), *command]
