#!/usr/bin/env python3
"""Stage the same reviewed dashboard, engine and public settings for desktop builders."""

import argparse
import json
from pathlib import Path
import re
import sys
import tempfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE / "fedora"))
from build import build_web, configuration, copy, stamp_dashboard, write_json  # noqa: E402


def _cached_web(source, app, licenses, public):
    """Accept only the distribution layout produced by build_web."""
    source = source.resolve(strict=True)
    version = json.loads((ROOT / "extension/static/manifest.json").read_text())[
        "version"
    ]
    manifest = json.loads((source / "manifest.json").read_text())
    if manifest.get("name") != "ShortForge Scout" or manifest.get("version") != version:
        raise ValueError(
            "The cached dashboard must match the Scout version in this checkout."
        )
    layout = re.compile(
        r"(?:manifest\.json|(?:background|content|popup)\.js|popup\.(?:html|css)|"
        r"icons/shortforge-(?:16|32|48|128)\.png|fonts/[\w.-]+\.(?:woff2|txt)|"
        r"dashboard/(?:index\.html|oauth\.html|theme\.js|favicon\.svg|"
        r"licenses/[\w.-]+\.txt|assets/[\w.-]+\.(?:js|css|png|webp|svg|woff2)))"
    )
    for path in sorted(source.rglob("*")):
        if path.is_symlink():
            raise ValueError("A cached dashboard cannot contain symbolic links.")
        if path.is_file():
            relative = path.relative_to(source)
            if not layout.fullmatch(relative.as_posix()):
                raise ValueError(f"Unexpected file in cached dashboard: {relative}")
            copy(path, app / "extension/dist" / relative)
    for dependency in ("react", "react-dom", "scheduler", "lucide-react"):
        name = dependency + "-LICENSE.txt"
        copy(source / "dashboard/licenses" / name, licenses / name)
    copy(source / "manifest.json", app / "extension/static/manifest.json")
    index = app / "extension/dist/dashboard/index.html"
    html = re.sub(
        r'(<html\b[^>]*?) data-shortforge-desktop="1"',
        r"\1",
        index.read_text(encoding="utf-8"),
        count=1,
    )
    html = re.sub(
        r'(<html\b[^>]*?) data-shortforge-scout-id="[a-p]{32}"', r"\1", html, count=1
    )
    index.write_text(html, encoding="utf-8")
    stamp_dashboard(index, public)


def stage(destination, settings, release, web_dist=None):
    if release < 1:
        raise ValueError("Release number must be positive.")
    destination = destination.absolute()
    if destination.exists() and (
        not destination.is_dir() or any(destination.iterdir())
    ):
        raise ValueError("The portable stage requires a new or empty destination.")
    if destination.is_symlink():
        raise ValueError("The portable stage cannot replace a symbolic link.")
    public = configuration(settings, release)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(
        prefix=".shortforge-portable-", dir=destination.parent
    ) as tmp:
        work = Path(tmp)
        app = work / "app"
        licenses = app / "licenses"
        licenses.mkdir(parents=True)
        for path in sorted((ROOT / "engine").rglob("*.py")):
            parts = path.relative_to(ROOT).parts
            if (
                "tests" in parts
                or "__pycache__" in parts
                or path.name.startswith("test_")
                or path.name == "conftest.py"
            ):
                continue
            if path.is_symlink():
                raise ValueError("Engine source cannot be a symbolic link.")
            copy(path, app.joinpath(*parts))
        for name in ("ffmpeg-release.json", "concat-release.json"):
            copy(ROOT / "vendor" / name, app / "vendor" / name)
        if web_dist:
            _cached_web(web_dist, app, licenses, public)
        else:
            build_web(work, app, licenses, public)
        write_json(app / "desktop-release.json", public)
        if destination.exists():
            destination.rmdir()
        app.replace(destination)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--destination", type=Path, required=True)
    parser.add_argument("--settings", type=Path, default=ROOT / ".env")
    parser.add_argument("--release", type=int, default=1)
    parser.add_argument(
        "--web-dist",
        type=Path,
        help="A matching clean release stage's extension/dist folder.",
    )
    args = parser.parse_args()
    stage(args.destination, args.settings, args.release, args.web_dist)
