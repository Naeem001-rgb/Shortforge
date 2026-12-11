"""Serve the ShortForge dashboard and API on this computer."""

from pathlib import Path

from .installation import configure
import uvicorn


def main():
    configure(Path(__file__).resolve().parent.parent)
    uvicorn.run(
        "engine.core.app:app",
        host="127.0.0.1",
        port=8787,
        access_log=False,
        proxy_headers=False,
        limit_concurrency=64,
        timeout_keep_alive=5,
        h11_max_incomplete_event_size=16384,
    )


if __name__ == "__main__":
    main()
