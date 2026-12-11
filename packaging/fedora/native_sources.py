"""Record, fetch and verify the source inputs for the two FFmpeg builds and Concat."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
import tempfile
import tomllib
from urllib.request import urlopen

from source_archives import normalize_source_archive, release_epoch


def member(archive, relative):
    name = next(m for m in archive.getnames() if m.partition("/")[2] == relative)
    return archive.extractfile(name).read()


def dependency_inventory(archives):
    """Derive the list from the verified upstream sources, independently of the host."""
    with tarfile.open(archives["concat-source.tar.gz"]) as src:
        cargo = tomllib.loads(member(src, "src/Cargo.lock").decode())["package"]
        native = member(src, "scripts/ci/deps.lock").decode()
    crates = {}
    for item in cargo:
        if "source" not in item:
            continue  # Workspace/path dependency included in Concat's own source tree.
        if item["source"] != "registry+https://github.com/rust-lang/crates.io-index":
            raise ValueError(f"New Cargo source requires review: {item['name']}")
        name, version = item["name"], item["version"]
        file = f"{name}-{version}.crate"
        crates[file] = {
            "sha256": item["checksum"],
            "url": f"https://static.crates.io/crates/{name}/{file}",
        }

    variants = {}
    for kind in ("ffmpeg", "concat-ffmpeg"):
        with (
            tempfile.TemporaryDirectory() as td,
            tarfile.open(archives[kind + "-build-scripts.tar.gz"]) as src,
        ):
            src.extractall(td, filter="data")
            (recipe,) = Path(td).iterdir()
            stages = {}
            for stage in sorted((recipe / "scripts.d").rglob("*.sh")):
                # Upstream download.sh uses exactly the SHA-256 of the emitted
                # shell recipe + one LF as its cache key. Only render it here.
                cmd = subprocess.check_output(
                    [
                        "bash",
                        "-ec",
                        'source "$1"; source "$2"; ffbuild_dockerdl',
                        "render",
                        recipe / "util/dl_functions.sh",
                        stage,
                    ],
                    cwd=recipe,
                    env={"PATH": "/usr/bin:/bin", "LC_ALL": "C", "HOME": td},
                ).rstrip(b"\n")
                if cmd:
                    digest = hashlib.sha256(cmd + b"\n").hexdigest()
                    stages[f"{stage.stem}_{digest}.tar.xz"] = {
                        "recipe": stage.relative_to(recipe).as_posix(),
                        "checkout": cmd.decode(),
                    }
            variants[kind] = stages
    native_inputs = {}
    for line in native.splitlines():
        if line.startswith(
            ("onnxruntime-linux-x64 ", "sherpa-onnx-linux-x64-static-lib ")
        ):
            name, url, artifact_sha = line.split()
            native_inputs[name] = {"binary_url": url, "binary_sha256": artifact_sha}
    native_inputs["skia-build-dependencies"] = {
        "source": "Concat Rust lock and patched Skia renderer; include the native Skia version and its nested dependencies used by the upstream Linux build."
    }
    return {
        "format": 1,
        "cargo": crates,
        "ffmpeg_source_caches": variants,
        "native_supplements": native_inputs,
    }


def checksum(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def fetch_crate(args):
    root, name, info = args
    path = root / name
    if path.is_file() and checksum(path) == info["sha256"]:
        return
    with tempfile.NamedTemporaryFile(dir=root, delete=False) as tmp:
        partial = Path(tmp.name)
    try:
        with urlopen(info["url"], timeout=60) as response, partial.open("wb") as out:
            shutil.copyfileobj(response, out)
        if checksum(partial) != info["sha256"]:
            raise ValueError(f"Cargo checksum mismatch for {name}")
        os.replace(partial, path)
    finally:
        partial.unlink(missing_ok=True)


def cache_path(root, name):
    if not re.fullmatch(r"[A-Za-z0-9_-]+_[0-9a-f]{64}\.tar\.xz", name):
        raise ValueError("Invalid source recipe key")
    return root / (name.removesuffix(".tar.xz") + ".tar.gz")


def import_ffmpeg(upstream, mirror, stages):
    mirror.mkdir(parents=True, exist_ok=True)
    epoch = release_epoch()
    for name in sorted(stages):
        output = cache_path(mirror, name)
        src = upstream / name
        if src.is_symlink() or not src.is_file():
            raise ValueError(f"Missing original cache from the pinned recipe: {name}")
        with tempfile.NamedTemporaryFile(dir=mirror, delete=False) as f:
            tmp = Path(f.name)
        try:
            normalize_source_archive(src, tmp, epoch)
            tmp.chmod(0o644)
            tmp.replace(output)
        finally:
            tmp.unlink(missing_ok=True)


def capture(mirror, inventory, supplied):
    """Record cache payload digests after verifying every recipe key and Cargo checksum."""
    receipts = {}
    for name, info in sorted(inventory["cargo"].items()):
        if not re.fullmatch(r"[A-Za-z0-9_.+-]+\.crate", name):
            raise ValueError("Invalid crate name")
        path = mirror / "cargo" / name
        if path.is_symlink() or not path.is_file() or checksum(path) != info["sha256"]:
            raise ValueError(f"Missing or incorrect pinned crate: {name}")
        receipts["cargo/" + name] = info["sha256"]
    for kind, stages in sorted(inventory["ffmpeg_source_caches"].items()):
        if kind not in {"ffmpeg", "concat-ffmpeg"}:
            raise ValueError("Unknown FFmpeg variant")
        for name in sorted(stages):
            path = cache_path(mirror / kind, name)
            if path.is_symlink() or not path.is_file() or not path.stat().st_size:
                raise ValueError(
                    f"Missing cached source from the pinned recipe: {kind}/{name}"
                )
            # Also reject an error page renamed to the expected archive name.
            with tarfile.open(path, "r:gz") as src:
                if src.next() is None:
                    raise ValueError(f"Empty source archive: {kind}/{name}")
            receipts[kind + "/" + path.name] = checksum(path)
    if set(inventory["native_supplements"]) - set(supplied):
        raise ValueError(
            "Provide reviewed native supplement records for every entry in SOURCE-INVENTORY.json"
        )
    for key, source in supplied.items():
        path = (mirror / source["file"]).resolve()
        if (
            not path.is_relative_to(mirror.resolve())
            or not source.get("revision")
            or not path.is_file()
        ):
            raise ValueError(f"Missing native source or pinned revision for {key}")
        actual = checksum(path)
        if (
            not re.fullmatch("[0-9a-f]{64}", source["sha256"])
            or actual != source["sha256"]
        ):
            raise ValueError(f"Native source digest mismatch for {key}")
        receipts[path.relative_to(mirror.resolve()).as_posix()] = actual
    return receipts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "action", choices=("fetch-crates", "import-ffmpeg", "record", "verify")
    )
    parser.add_argument(
        "sources", type=Path, help="The ShortForge source TAR matching this release."
    )
    parser.add_argument("mirror", type=Path)
    parser.add_argument(
        "--supplements",
        type=Path,
        help="JSON records with file, revision and sha256 for additional native sources.",
    )
    parser.add_argument(
        "--variant",
        choices=("ffmpeg", "concat-ffmpeg"),
        help="Which upstream recipes produced the cache.",
    )
    parser.add_argument(
        "--from-cache",
        type=Path,
        help="Upstream download.sh .cache/downloads directory.",
    )
    args = parser.parse_args()
    with tarfile.open(args.sources) as source:
        inv = json.load(source.extractfile("SOURCE-INVENTORY.json"))
    folder = args.mirror / "cargo"
    if args.action == "fetch-crates":
        folder.mkdir(parents=True, exist_ok=True)
        for name, entry in inv["cargo"].items():
            if not re.fullmatch(r"[a-zA-Z0-9_.+-]+\.crate", name) or not entry[
                "url"
            ].startswith("https://static.crates.io/crates/"):
                raise ValueError("Unexpected crate record")
        with ThreadPoolExecutor(max_workers=8) as pool:
            list(
                pool.map(fetch_crate, ((folder, n, e) for n, e in inv["cargo"].items()))
            )
        print(f"Verified {len(inv['cargo'])} Cargo source archives.")
        return
    if args.action == "import-ffmpeg":
        if not args.variant or not args.from_cache:
            parser.error("import-ffmpeg requires --variant and --from-cache")
        stages = inv["ffmpeg_source_caches"][args.variant]
        import_ffmpeg(args.from_cache, args.mirror / args.variant, stages)
        print(
            f"Imported {len(stages)} source caches from the pinned {args.variant} recipes."
        )
        return
    if not args.supplements:
        parser.error("--supplements is required for the native source mirror")
    receipts = capture(args.mirror, inv, json.loads(args.supplements.read_text()))
    record = args.mirror / "source-mirror.json"
    index = {"release_source_sha256": checksum(args.sources), "files": receipts}
    if args.action == "record":
        if record.exists():
            raise ValueError(
                "A receipt exists. Verify it or use a new versioned mirror."
            )
        record.write_text(json.dumps(index, sort_keys=True, indent=2) + "\n")
    elif index != json.loads(record.read_text()):
        raise ValueError("The mirrored source archive contents changed.")
    print(f"Verified {len(receipts)} source files against the release inventory.")


if __name__ == "__main__":
    main()
