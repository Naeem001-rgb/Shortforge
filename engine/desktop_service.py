"""Keep the Windows engine's kernel startup lease through migration and serving."""

import os
import sys

from . import file_lock
from .desktop_platform import open_state_file, state_dir

ALREADY_STARTING = 75


def main():
    print(
        "ShortForge engine: acquiring the startup lease.", file=sys.stderr, flush=True
    )
    lease = open_state_file(state_dir() / "engine.lock", os.O_CREAT | os.O_RDWR)
    with os.fdopen(lease, "r+b") as file:
        if not file_lock.try_lock(file):
            return ALREADY_STARTING
        print(
            "ShortForge engine: loading the installed application.",
            file=sys.stderr,
            flush=True,
        )
        from .__main__ import main as serve

        serve()
    return 0


if __name__ == "__main__":
    sys.exit(main())
