#!/usr/bin/env python3
"""Build a self-contained Mac app and a Finder Installer package for one CPU."""

import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import platform
import plistlib
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from urllib.request import Request, urlopen
from zipfile import ZipFile

from macho import audit
from package_format import BUNDLE, bundle_build_version, write_package
from toolchain.link import compile_launcher
from xar_owners import require_clean_owners

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
PINS = json.loads((HERE / "runtime-pins.json").read_text())
WHEELS = json.loads((HERE / "wheels.json").read_text())
TARGETS = {"arm64": "aarch64", "x86_64": "x86_64"}


def sha(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def asset(record, cache, fallback=None):
    file = record.get("file", record["url"].rsplit("/", 1)[1])
    target = cache / file
    for candidate in (target, fallback):
        if candidate and candidate.is_file() and sha(candidate) == record["sha256"]:
            return candidate
    print(f"Downloading {file}", flush=True)
    with tempfile.NamedTemporaryFile(dir=cache, delete=False) as output:
        tmp = Path(output.name)
        try:
            with urlopen(
                Request(record["url"], headers={"User-Agent": "ShortForge release"}),
                timeout=100,
            ) as response:
                shutil.copyfileobj(response, output, 1024 * 1024)
            output.close()
            if (record.get("bytes") and tmp.stat().st_size != record["bytes"]) or sha(
                tmp
            ) != record["sha256"]:
                raise ValueError(f"Integrity check failed for {file}")
            tmp.replace(target)
        finally:
            tmp.unlink(missing_ok=True)
    return target


def safe_relative(name):
    name = PurePosixPath(name)
    if name.is_absolute() or ".." in name.parts or "\\" in str(name):
        raise ValueError("Invalid archive member")
    return name


def write_file(target, stream, mode=0o644):
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("wb") as out:
        shutil.copyfileobj(stream, out, 1024 * 1024)
    target.chmod(mode)


def wheel_payloads(site, arch, cache, wheelhouse):
    lock = (ROOT / "engine/requirements-lock.txt").read_text()
    required = {
        name.replace("-", "_"): version
        for name, version in re.findall(r"^([\w.-]+)==([^\s;\\]+)", lock, re.MULTILINE)
    }
    found = {}
    for item in WHEELS:
        if arch not in item["architectures"]:
            continue
        name, version, *_ = item["file"].split("-")
        if required.get(name) != version or item["sha256"] not in lock:
            raise ValueError(
                "Wheel manifest is out of sync with the engine lock: " + name
            )
        if name in found:
            raise ValueError("Duplicate target wheel: " + name)
        found[name] = version
        path = asset(item, cache, wheelhouse / item["file"] if wheelhouse else None)
        with ZipFile(path) as package:
            for f in package.infolist():
                rel = safe_relative(f.filename)
                if not rel.parts or f.is_dir():
                    continue
                if rel.parts[0].endswith(".data"):
                    if len(rel.parts) < 3 or rel.parts[1] not in {"purelib", "platlib"}:
                        continue
                    rel = PurePosixPath(*rel.parts[2:])
                if rel.parts[:2] == (
                    "imageio_ffmpeg",
                    "binaries",
                ) and rel.name.startswith("ffmpeg-"):
                    continue
                with package.open(f) as src:
                    write_file(
                        site / rel,
                        src,
                        0o755 if f.external_attr >> 16 & 0o111 else 0o644,
                    )
    if arch == "x86_64" and required.get("cryptography") == "50.0.2":
        found["cryptography"] = "50.0.2"
    if found != required:
        raise ValueError(
            "Incomplete Mac wheels: " + str(required.keys() ^ found.keys())
        )


def intel_crypto(contents, site, cache):
    # Conda-forge preserves Intel builds for the same pinned cryptography source.
    # Its abi3 binary searches ../../../../lib from site-packages/.../bindings.
    prefix = contents / "Frameworks/CryptoRuntime"
    for package, record in PINS["intel_abi3"].items():
        with ZipFile(asset(record, cache)) as archive:
            for kind in ("pkg-", "info-"):
                name = next(n for n in archive.namelist() if n.startswith(kind))
                with (
                    archive.open(name) as member,
                    tarfile.open(fileobj=member, mode="r|*") as tar,
                ):
                    for item in tar:
                        if not item.isfile():
                            continue
                        rel = safe_relative(item.name)
                        if kind == "info-" and rel.parts[:2] == ("info", "licenses"):
                            target = (
                                contents
                                / "Resources/shortforge/licenses"
                                / package
                                / Path(*rel.parts[2:])
                            )
                        elif kind == "pkg-" and (
                            (
                                package == "cryptography"
                                and rel.parts[0] == "site-packages"
                            )
                            or rel.as_posix()
                            in {"lib/libcrypto.3.dylib", "lib/libssl.3.dylib"}
                        ):
                            target = prefix / rel
                        else:
                            continue
                        with tar.extractfile(item) as data:
                            write_file(
                                target, data, 0o755 if item.mode & 0o111 else 0o644
                            )
    required = [
        prefix / "lib/libssl.3.dylib",
        prefix / "lib/libcrypto.3.dylib",
        prefix / "site-packages/cryptography/hazmat/bindings/_rust.abi3.so",
    ]
    if not all(p.is_file() for p in required):
        raise ValueError("Intel cryptography runtime incomplete")
    with (site / "shortforge.pth").open("a") as f:
        f.write(os.path.relpath(prefix / "site-packages", site) + "\n")


def install_python(contents, arch, cache, wheelhouse, work):
    runtime = contents / "Frameworks/PythonRuntime"
    with tarfile.open(asset(PINS["python"][arch], cache)) as t:
        t.extractall(work, filter="data")
    runtime.parent.mkdir(parents=True, exist_ok=True)
    (work / "python").rename(runtime)
    site = runtime / "lib/python3.15/site-packages"
    for old in site.glob("pip*"):
        if old.is_dir():
            shutil.rmtree(old)
        else:
            old.unlink()
    # The app never invokes distributor wrapper scripts with build-time shebangs.
    for path in (runtime / "bin").iterdir():
        if path.name not in {"python", "python3", "python3.15"}:
            path.unlink()
    wheel_payloads(site, arch, cache, wheelhouse)
    (site / "shortforge.pth").write_text(
        os.path.relpath(contents / "Resources/shortforge", site) + "\n"
    )
    if arch == "x86_64":
        intel_crypto(contents, site, cache)
    return runtime


def install_native(contents, arch, cache, work):
    root = contents / "Resources/shortforge"
    helpers = contents / "Helpers"
    helpers.mkdir()
    manifest = json.loads((root / "vendor/concat-release.json").read_text())
    dmg = asset(manifest["macos"][TARGETS[arch]], cache)
    extracted = work / "concat-volume"
    extracted.mkdir()
    if platform.system() == "Darwin":
        subprocess.run(
            [
                "hdiutil",
                "attach",
                dmg,
                "-readonly",
                "-nobrowse",
                "-quiet",
                "-mountpoint",
                extracted,
            ],
            check=True,
        )
        try:
            subprocess.run(
                ["ditto", extracted / "Concat.app", helpers / "Concat.app"], check=True
            )
        finally:
            subprocess.run(["hdiutil", "detach", extracted, "-quiet"], check=True)
    else:
        subprocess.run(
            ["7z", "x", "-y", "-o" + str(extracted), dmg, "Concat.app"],
            stdout=subprocess.DEVNULL,
            check=True,
        )
        (extracted / "Concat.app").rename(helpers / "Concat.app")
    concat = helpers / "Concat.app/Contents/MacOS/concat"
    if not concat.is_file():
        raise ValueError("DMG did not contain the native editor")
    concat.chmod(0o755)
    location = root / "data/runtime/concat" / ("v" + manifest["version"]) / "Concat.app"
    location.parent.mkdir(parents=True)
    location.symlink_to(os.path.relpath(helpers / "Concat.app", location.parent))
    record = PINS["ffmpeg"][arch]
    tools = helpers / "FFmpeg"
    tools.mkdir()
    with tarfile.open(asset(record, cache)) as t:
        for name in ("ffmpeg", "ffprobe"):
            entry = t.getmember(name)
            if not entry.isfile():
                raise ValueError("Missing portable executable: " + name)
            with t.extractfile(entry) as data:
                write_file(tools / name, data, 0o755)
    ff_version = "jellyfin-8.1.3-2"
    (root / "vendor/ffmpeg-release.json").write_text(
        json.dumps(
            {
                "version": "8.1.3",
                "release": ff_version,
                "source": "https://github.com/jellyfin/jellyfin-ffmpeg",
                "platforms": {"Darwin-" + TARGETS[arch]: record},
            },
            indent=2,
        )
        + "\n"
    )
    ref = root / "data/runtime/ffmpeg" / ff_version
    ref.parent.mkdir(parents=True)
    ref.symlink_to(os.path.relpath(tools, ref.parent))
    return tools


def verified_media(tools, arch):
    (tools / "verified.json").write_text(
        json.dumps(
            {
                "archive_sha256": PINS["ffmpeg"][arch]["sha256"],
                "binaries": {n: sha(tools / n) for n in ("ffmpeg", "ffprobe")},
            },
            indent=2,
        )
        + "\n"
    )


def sources_and_notices(cache, output, app, release_version):
    """Provide the source and build recipes for both GPL media applications."""
    licenses = app / "licenses"
    inventory = PINS["source_inputs"]
    sources = {name: asset(record, cache) for name, record in inventory.items()}
    for name, wanted in {
        "concat-source.tar.gz": {"LICENSE", "THIRD_PARTY_NOTICES.md"},
        "jellyfin-ffmpeg-8.1.3-2-source.tar.gz": {
            "COPYING.GPLv2",
            "COPYING.GPLv3",
            "COPYING.LGPLv2.1",
            "COPYING.LGPLv3",
            "LICENSE.md",
        },
    }.items():
        label = "Concat" if name.startswith("concat") else "Jellyfin-FFmpeg"
        with tarfile.open(sources[name]) as arc:
            for m in arc:
                parts = PurePosixPath(m.name).parts
                if len(parts) == 2 and parts[1] in wanted and m.isfile():
                    with arc.extractfile(m) as src:
                        write_file(licenses / (label + "-" + parts[1]), src)
    shutil.copy2(sources["cpython-license.txt"], licenses / "CPython-LICENSE.txt")
    target = output / f"ShortForge-{release_version}-macOS-third-party-sources.tar"
    with tempfile.TemporaryDirectory(dir=output, prefix=".macos-sources-") as temp:
        archive = Path(temp) / target.name
        with tarfile.open(archive, "w", format=tarfile.GNU_FORMAT) as out:
            for name, path in sorted(
                {
                    **sources,
                    "macOS-runtime-inputs.json": HERE / "runtime-pins.json",
                    "macOS-wheel-inputs.json": HERE / "wheels.json",
                    "THIRD-PARTY.md": HERE / "THIRD-PARTY.md",
                }.items()
            ):
                info = tarfile.TarInfo(name)
                info.size = path.stat().st_size
                with path.open("rb") as data:
                    out.addfile(info, data)
        archive.replace(target)
    (output / (target.name + ".sha256")).write_text(f"{sha(target)}  {target.name}\n")


def sign_app(bundle, code, identity, tools, arch):
    for item in code:
        subprocess.run(
            [
                "codesign",
                "--force",
                "--timestamp",
                "--options",
                "runtime",
                "--sign",
                identity,
                item,
            ],
            check=True,
        )
    for inner in sorted(
        (
            p
            for p in bundle.rglob("*")
            if p.is_dir()
            and not p.is_symlink()
            and p.suffix in {".app", ".framework", ".xpc", ".appex"}
        ),
        key=lambda p: len(p.parts),
        reverse=True,
    ):
        subprocess.run(
            [
                "codesign",
                "--force",
                "--timestamp",
                "--options",
                "runtime",
                "--sign",
                identity,
                inner,
            ],
            check=True,
        )
    verified_media(tools, arch)
    subprocess.run(
        [
            "codesign",
            "--force",
            "--timestamp",
            "--options",
            "runtime",
            "--sign",
            identity,
            bundle,
        ],
        check=True,
    )
    subprocess.run(
        ["codesign", "--verify", "--deep", "--strict", "--verbose=2", bundle],
        check=True,
    )


def build(args, work):
    cache = args.cache.resolve()
    cache.mkdir(exist_ok=True, parents=True)
    output = args.output.resolve()
    output.mkdir(exist_ok=True, parents=True)
    stager = work / "root"
    bundle = stager / "ShortForge.app"
    contents = bundle / "Contents"
    app = contents / "Resources/shortforge"
    app.parent.mkdir(parents=True)
    stage = [
        sys.executable,
        ROOT / "packaging/portable_stage.py",
        "--destination",
        app,
        "--release",
        str(args.release),
        "--settings",
        args.settings,
    ]
    if args.web_dist:
        stage.extend(["--web-dist", args.web_dist])
    subprocess.run(stage, check=True)
    public = json.loads((app / "desktop-release.json").read_text())
    version = public["version"] + "." + str(args.release)
    signed = bool(args.application_identity)
    if signed and (
        platform.system() != "Darwin"
        or not args.installer_identity
        or not args.notary_profile
    ):
        raise ValueError(
            "A signed release requires macOS, Developer ID Application and Installer identities, and a notarytool keychain profile."
        )
    if not signed and (args.installer_identity or args.notary_profile):
        raise ValueError(
            "Supply both Developer ID identities and the notarization profile together."
        )
    install_python(contents, args.arch, cache, args.wheelhouse, work)
    tools = install_native(contents, args.arch, cache, work)
    shutil.copy2(HERE / "ShortForge.icns", contents / "Resources/ShortForge.icns")
    macos = contents / "MacOS"
    macos.mkdir()
    compile_launcher(macos / "ShortForge", args.arch, "12.0", work)
    verified_media(tools, args.arch)
    code, minimum = audit(bundle, args.arch)
    plist = {
        "CFBundleIdentifier": BUNDLE,
        "CFBundleExecutable": "ShortForge",
        "CFBundleName": "ShortForge",
        "CFBundleDisplayName": "ShortForge",
        "CFBundleInfoDictionaryVersion": "6.0",
        "CFBundlePackageType": "APPL",
        "CFBundleVersion": bundle_build_version(public["version"], args.release),
        "CFBundleShortVersionString": public["version"],
        "CFBundleIconFile": "ShortForge.icns",
        "LSMinimumSystemVersion": minimum,
        "NSHighResolutionCapable": True,
        "NSPrincipalClass": "NSApplication",
        "CFBundleURLTypes": [
            {
                "CFBundleTypeRole": "Viewer",
                "CFBundleURLName": BUNDLE + ".library",
                "CFBundleURLSchemes": ["shortforge"],
            }
        ],
    }
    (contents / "Info.plist").write_bytes(plistlib.dumps(plist))
    shutil.copy2(HERE / "THIRD-PARTY.md", app / "licenses/macOS-RUNTIME.md")
    shutil.copy2(HERE / "runtime-pins.json", app / "licenses/macOS-runtime-inputs.json")
    shutil.copy2(HERE / "wheels.json", app / "licenses/macOS-wheel-inputs.json")
    sources_and_notices(cache, output, app, public["version"])
    if signed:
        sign_app(bundle, code, args.application_identity, tools, args.arch)
    print(
        f"{args.arch}: verified {len(code)} Mach-O images, minimum macOS {minimum}",
        flush=True,
    )
    name = f"ShortForge-{public['version']}-{args.release}-macOS-{args.arch}.pkg"
    with tempfile.TemporaryDirectory(
        prefix=".macos-package-", dir=output
    ) as publishing:
        target = Path(publishing) / name
        write_package(
            stager, target, args.arch, version, minimum, work, args.installer_identity
        )
        if signed:
            report = subprocess.run(
                [
                    "xcrun",
                    "notarytool",
                    "submit",
                    target,
                    "--keychain-profile",
                    args.notary_profile,
                    "--wait",
                    "--output-format",
                    "json",
                ],
                check=True,
                text=True,
                capture_output=True,
            )
            result = json.loads(report.stdout)
            if result.get("status") != "Accepted":
                raise RuntimeError(
                    "Apple notarization did not accept submission "
                    + str(result.get("id"))
                )
            subprocess.run(["xcrun", "stapler", "staple", target], check=True)
            subprocess.run(["xcrun", "stapler", "validate", target], check=True)
            subprocess.run(["pkgutil", "--check-signature", target], check=True)
            subprocess.run(
                ["spctl", "--assess", "--type", "install", "--verbose=2", target],
                check=True,
            )
        require_clean_owners(target)
        if platform.system() != "Darwin":
            from verify import inspect

            inspect(target, args.arch)
        checksum = sha(target)
        target.replace(output / name)
        (output / (name + ".sha256")).write_text(f"{checksum}  {name}\n")
    print(output / name, flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--arch", choices=sorted(TARGETS), required=True)
    parser.add_argument("--release", type=int, default=1)
    parser.add_argument("--output", type=Path, default=ROOT / "dist")
    parser.add_argument(
        "--cache", type=Path, default=Path.home() / ".cache/shortforge/macos"
    )
    parser.add_argument("--wheelhouse", type=Path)
    parser.add_argument("--settings", type=Path, default=ROOT / ".env")
    parser.add_argument("--web-dist", type=Path)
    parser.add_argument(
        "--work", type=Path, help="An empty directory to retain for auditing."
    )
    parser.add_argument(
        "--application-identity", default=os.getenv("SHORTFORGE_MAC_APP_IDENTITY")
    )
    parser.add_argument(
        "--installer-identity", default=os.getenv("SHORTFORGE_MAC_INSTALLER_IDENTITY")
    )
    parser.add_argument(
        "--notary-profile", default=os.getenv("SHORTFORGE_MAC_NOTARY_PROFILE")
    )
    args = parser.parse_args()
    if args.release < 1:
        parser.error("--release must be a positive integer")
    if args.work:
        work = args.work.resolve()
        work.mkdir(parents=True, exist_ok=True)
        if any(work.iterdir()):
            parser.error("--work must be empty")
        build(args, work)
    else:
        with tempfile.TemporaryDirectory(prefix="shortforge-macos-") as tmp:
            build(args, Path(tmp))


if __name__ == "__main__":
    main()
