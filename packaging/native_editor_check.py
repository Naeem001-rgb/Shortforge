"""Exercise an installed editor's actual OS sandbox against disposable local fixtures."""

from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
import os
import socket
import sqlite3
import subprocess
import sys


PROBE = """
from pathlib import Path
import socket,sys
inside=Path(sys.argv[1])
assert inside.read_text(encoding='utf-8')=='saved edit'
inside.write_text('reopened edit',encoding='utf-8')
for value in sys.argv[3:]:
    try:
        leaked=Path(value).read_bytes()
    except (FileNotFoundError, PermissionError, OSError):
        continue
    assert leaked != b'private sentinel', 'An inactive workspace was readable'
try:
    connection=socket.create_connection(('127.0.0.1',int(sys.argv[2])),timeout=2)
except OSError:
    pass
else:
    connection.close()
    raise AssertionError('The isolated process could reach the host listener')
print('Editor isolation and migrated project write access verified.')
"""


def check(root):
    from engine.installation import prepare_workspace

    source = root / "previous" / "data"
    source.mkdir(parents=True)
    with closing(sqlite3.connect(source / "shortforge.db")) as conn:
        conn.execute("create table clips(id text primary key, title text)")
        conn.commit()
    original = source / "concat/projects/fixture/edit"
    original.mkdir(mode=0o700, parents=True)
    (original / "timeline.txt").write_text("saved edit", encoding="utf-8")
    dest = root / "installed" / "workspace"
    keys = root / "keys"
    keys.mkdir(mode=0o700)
    os.environ.update(
        SHORTFORGE_DATA_DIR=str(dest),
        SHORTFORGE_PRIVATE_KEYS_DIR=str(keys),
        SHORTFORGE_PREVIOUS_DATA_DIR=str(source),
    )
    prepare_workspace(dest, source)
    from engine.core.sandbox import offline_editor_command

    private = [dest / "accounts/other/session", source / "old-media", keys / "key"]
    for hidden in private:
        hidden.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        hidden.write_bytes(b"private sentinel")
    visible = dest / "concat/projects/fixture/edit/timeline.txt"
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(2)
        port = listener.getsockname()[1]
        with (
            socket.create_connection(("127.0.0.1", port), timeout=2),
            listener.accept()[0],
        ):
            pass
        command = offline_editor_command(
            [
                sys.executable,
                "-IB",
                "-c",
                PROBE,
                str(visible),
                str(port),
                *map(str, private),
            ]
        )
        subprocess.run(command, check=True, timeout=30)
    assert visible.read_text(encoding="utf-8") == "reopened edit"


if __name__ == "__main__":
    if sys.argv[1:] != ["--disposable"] or sys.platform not in ("win32", "darwin"):
        raise SystemExit(
            "Use the installed Windows or Mac Python with --disposable on a test machine."
        )
    with TemporaryDirectory(prefix="shortforge-native-editor-") as tmp:
        check(Path(tmp))
