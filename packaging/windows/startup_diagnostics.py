"""Report fixed startup stages and socket error codes, with no account or library data."""

import argparse
import importlib.util
from pathlib import Path
import socket
import sys
import time


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--cold-check", action="store_true")
    cold = parser.parse_args().cold_check
    print(
        f"Installed Python {sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}; platform {sys.platform}",
        flush=True,
    )
    for package in (
        "engine.desktop",
        "engine.desktop_service",
        "uvicorn",
        "pydantic_core",
        "cryptography",
    ):
        print(
            f"Installed module {package}: {importlib.util.find_spec(package) is not None}"
        )
    print(
        f"Desktop pythonw present: {Path(sys.executable).with_name('pythonw.exe').is_file()}"
    )
    from engine import desktop

    started = time.monotonic()
    try:
        with socket.create_connection((desktop.HOST, desktop.PORT), timeout=4):
            print("TCP connection accepted")
    except OSError as exc:
        print(
            f"TCP connection result: {type(exc).__name__}, winerror={getattr(exc, 'winerror', None)}, errno={exc.errno}"
        )
    print(f"TCP connection time: {time.monotonic() - started:.2f}s")
    state = desktop.probe()
    free = desktop.can_bind_engine_port()
    print(f"Desktop probe: {state.name}; exclusive bind available: {free}", flush=True)
    # This runs between known stopped versions on the isolated Windows runner.
    if cold and (
        state not in (desktop.Probe.STOPPED, desktop.Probe.NO_TCP) or not free
    ):
        raise RuntimeError("The free port did not qualify for desktop cold start.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
