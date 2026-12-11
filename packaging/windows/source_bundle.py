"""Build the Windows release's third-party source companion from verified inputs."""

import argparse
import json
from pathlib import Path
import sys
import tarfile
import tempfile

from runtime import HERE, ROOT, PINS, asset, sha

sys.path.insert(0, str(ROOT / "packaging/fedora"))
from source_archives import add_file, normalize_source_archive, release_epoch, tar_entry  # noqa: E402
import io

CPYTHON_SOURCE = {
    "file": "Python-3.15.2.tar.xz",
    "url": "https://www.python.org/ftp/python/3.15.2/Python-3.15.2.tar.xz",
    # Published by the PSF in Python-3.15.2.tar.xz.sigstore.
    "sha256": "8b5536d280142ecf6cdfe15d12a21ba1c65e300bbf7b28a8d0cdb849575797de",
}


def build_source(cache, output):
    common = json.loads((ROOT / "packaging/fedora/release-inputs.json").read_text())
    native = json.loads((HERE / "native-lock.json").read_text())
    concat = json.loads((ROOT / "vendor/concat-release.json").read_text())
    if (
        native["ffmpeg"]["release"] != common["ffmpeg"]["release"]
        or native["concat"]["version"] != concat["version"]
        or native["concat_source"]["sha256"]
        != common["sources"]["concat-source.tar.gz"]["sha256"]
        or PINS["python"]["version"] not in CPYTHON_SOURCE["file"]
    ):
        raise ValueError("Check the source revisions for the chosen desktop binaries.")
    inputs = {
        "cpython-source.tar.gz": CPYTHON_SOURCE,
        **{
            name: {**record, "file": name} for name, record in common["sources"].items()
        },
    }
    epoch = release_epoch()
    output.mkdir(parents=True, exist_ok=True)
    target = output / f"ShortForge-{common['version']}-Windows-third-party-sources.tar"
    with tempfile.TemporaryDirectory(dir=output, prefix=".windows-sources-") as temp:
        work = Path(temp)
        result = work / target.name
        receipts = {}
        with tarfile.open(result, "w") as out:
            for name, record in sorted(inputs.items()):
                raw = asset(cache, record)
                archived = work / name
                normalize_source_archive(raw, archived, epoch)
                add_file(out, archived, name, epoch)
                receipts[name] = {
                    "upstream": record["url"],
                    "upstream_sha256": record["sha256"],
                    "included_sha256": sha(archived),
                }
                archived.unlink()
            for name in ("THIRD-PARTY.md", "native-lock.json", "runtime-lock.json"):
                add_file(out, HERE / name, name, epoch)
            add_file(
                out,
                ROOT / "engine/requirements-lock.txt",
                "engine-wheel-lock.txt",
                epoch,
            )
            add_file(
                out, ROOT / "vendor/concat-release.json", "concat-release.json", epoch
            )
            content = (json.dumps(receipts, indent=2, sort_keys=True) + "\n").encode()
            out.addfile(
                tar_entry("SOURCE-CHECKSUMS.json", len(content), epoch),
                io.BytesIO(content),
            )
        checksum = work / (target.name + ".sha256")
        checksum.write_text(f"{sha(result)}  {target.name}\n")
        result.replace(target)
        checksum.replace(output / checksum.name)
    return target


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--cache", type=Path, default=Path.home() / ".cache/shortforge-release/native"
    )
    parser.add_argument("--output", type=Path, default=ROOT / "dist")
    args = parser.parse_args()
    print(build_source(args.cache.resolve(), args.output.resolve()))
