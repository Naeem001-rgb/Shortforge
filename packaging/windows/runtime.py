"""Stage pinned Windows x64 CPython and wheel contents without running the target."""

import csv
import hashlib
import json
from pathlib import Path, PurePosixPath
import shutil
import tempfile
from urllib.request import Request, urlopen
from zipfile import ZipFile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
PINS = json.loads((HERE / "runtime-lock.json").read_text())


def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def asset(folder, record):
    folder.mkdir(parents=True, exist_ok=True)
    filename = record["file"]
    if Path(filename).name != filename or not record["url"].startswith("https://"):
        raise ValueError("Invalid release asset")
    target = folder / filename
    if target.is_file() and sha(target) == record["sha256"]:
        return target
    print("Fetching", filename, flush=True)
    with tempfile.NamedTemporaryFile(dir=folder, delete=False) as tmp:
        partial = Path(tmp.name)
    try:
        with (
            urlopen(
                Request(record["url"], headers={"User-Agent": "ShortForge release"}),
                timeout=90,
            ) as request,
            partial.open("wb") as output,
        ):
            shutil.copyfileobj(request, output, length=1024 * 1024)
        if sha(partial) != record["sha256"]:
            raise ValueError(f"Release checksum mismatch: {filename}")
        partial.replace(target)
    finally:
        partial.unlink(missing_ok=True)
    return target


def safe_name(raw):
    path = PurePosixPath(raw)
    if (
        not path.parts
        or path.is_absolute()
        or ".." in path.parts
        or ":" in raw
        or "\\" in raw
    ):
        raise ValueError("Unexpected archived path")
    return path


def write_member(source, entry, destination):
    destination.parent.mkdir(parents=True, exist_ok=True)
    with source.open(entry) as reader, destination.open("xb") as writer:
        shutil.copyfileobj(reader, writer, 1024 * 1024)


def stage_python(app, cache):
    py = app / "python"
    py.mkdir(parents=True, exist_ok=False)
    with ZipFile(asset(cache / "inputs", PINS["python"])) as z:
        for entry in z.infolist():
            if not entry.is_dir():
                write_member(z, entry, py / safe_name(entry.filename))
    (py / "python315._pth").write_text(
        "python315.zip\n.\nLib/site-packages\n..\nimport site\n", encoding="ascii"
    )
    site = py / "Lib/site-packages"
    site.mkdir(parents=True)
    reviewed_lock = (ROOT / "engine/requirements-lock.txt").read_text()
    for item in PINS["wheels"]:
        if "--hash=sha256:" + item["sha256"] not in reviewed_lock:
            raise ValueError(
                "Update the reviewed engine wheel lock before packaging " + item["name"]
            )
        with ZipFile(asset(cache / "wheels", item)) as wheel:
            for entry in wheel.infolist():
                if entry.is_dir():
                    continue
                path = safe_name(entry.filename)
                parts = path.parts
                if parts[0].endswith(".data"):
                    if len(parts) < 3 or parts[1] not in {"purelib", "platlib"}:
                        continue
                    path = PurePosixPath(*parts[2:])
                if path.as_posix().startswith("imageio_ffmpeg/binaries/ffmpeg-"):
                    continue  # A supported FFmpeg and ffprobe are supplied together.
                write_member(wheel, entry, site / path)
    for record in site.glob("*.dist-info/RECORD"):
        with record.open(newline="", encoding="utf-8") as f:
            rows = [row for row in csv.reader(f) if (site / row[0]).is_file()]
        with record.open("w", newline="", encoding="utf-8") as f:
            csv.writer(f, lineterminator="\n").writerows(sorted(rows))
    return py
