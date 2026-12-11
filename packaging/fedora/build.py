#!/usr/bin/env python3
"""Build the Fedora 45 x86_64 customer package and optional Scout store upload."""

import argparse
import csv
from datetime import datetime, timezone
import io
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import tarfile
import tempfile
from urllib.request import Request, urlopen
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from native_sources import dependency_inventory
from source_archives import add_file, normalize_source_archive, release_epoch, tar_entry

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
PINS = json.loads((HERE / "release-inputs.json").read_text())
PYTHON = "/usr/bin/python3.15"


def run(*args, **kwargs):
    if os.name == "nt" and args[0] == "npm":
        args = (shutil.which("npm.cmd") or "npm.cmd", *args[1:])
    return subprocess.run(args, check=True, **kwargs)


def digest(path):
    with path.open("rb") as reader:
        return hashlib.file_digest(reader, "sha256").hexdigest()


def write_json(path, data):
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def copy(source, target):
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, target)


def configuration(path, release):
    keys = {"SUPABASE_URL", "SUPABASE_PUBLISHABLE_KEY", "SHORTFORGE_SCOUT_EXTENSION_ID"}
    fields = {}
    if path.is_file():
        for line in path.read_text().splitlines():
            key, _, value = line.partition("=")
            if key.strip() in keys:
                fields[key.strip()] = value.strip().strip("\"'")
    fields.update({k: os.environ[k] for k in keys if k in os.environ})
    url = fields.get("SUPABASE_URL", "").rstrip("/")
    key = fields.get("SUPABASE_PUBLISHABLE_KEY", "")
    if not re.fullmatch(r"https://[a-z0-9]{20}\.supabase\.co", url):
        raise ValueError("Set SUPABASE_URL to the HTTPS project URL for this release.")
    if not re.fullmatch(r"sb_publishable_[A-Za-z0-9_-]{15,180}", key):
        raise ValueError(
            "Set SUPABASE_PUBLISHABLE_KEY to the project's public publishable key."
        )
    result = {
        "format": 1,
        "version": PINS["version"],
        "release": release,
        "supabase_url": url,
        "supabase_publishable_key": key,
    }
    extension = fields.get("SHORTFORGE_SCOUT_EXTENSION_ID")
    if extension:
        if not re.fullmatch(r"[a-p]{32}", extension):
            raise ValueError(
                "SHORTFORGE_SCOUT_EXTENSION_ID must be a Chrome extension ID."
            )
        result["scout_extension_id"] = extension
    return result


def verified_asset(cache, name, record, fallback=None):
    path = cache / name
    for candidate in (path, fallback):
        if candidate and candidate.is_file() and digest(candidate) == record["sha256"]:
            return candidate
    print(f"Downloading {name}", flush=True)
    with tempfile.NamedTemporaryFile(dir=cache, delete=False) as tmp:
        partial = Path(tmp.name)
        try:
            with urlopen(
                Request(record["url"], headers={"User-Agent": "ShortForge-release"}),
                timeout=60,
            ) as remote:
                shutil.copyfileobj(remote, tmp)
            tmp.flush()
            if digest(partial) != record["sha256"]:
                raise ValueError(f"Checksum mismatch for {name}")
            partial.replace(path)
        finally:
            partial.unlink(missing_ok=True)
    return path


def stamp_dashboard(path, public):
    attributes = 'data-shortforge-desktop="1"'
    if extension_id := public.get("scout_extension_id"):
        if not re.fullmatch(r"[a-p]{32}", extension_id):
            raise ValueError("Invalid Scout extension ID in release configuration.")
        attributes += f' data-shortforge-scout-id="{extension_id}"'
    page, count = re.subn(
        r"<html(?=[\s>])",
        "<html " + attributes,
        path.read_text(encoding="utf-8"),
        flags=re.I,
    )
    if count != 1:
        raise ValueError("Expected one dashboard HTML root.")
    path.write_text(page, encoding="utf-8")


def build_web(work, app, licenses, public):
    # Build from reviewed source; preexisting dist files and local .env files
    # never become release inputs.
    source = work / "web"
    for name, paths in {
        "dashboard": (
            "src",
            "public",
            "package.json",
            "package-lock.json",
            "tsconfig.json",
            "vite.config.ts",
            "index.html",
            "oauth.html",
        ),
        "extension": (
            "src",
            "static",
            "package.json",
            "package-lock.json",
            "tsconfig.json",
            "build.mjs",
        ),
        "shared": ("engine-client.ts",),
    }.items():
        for item in paths:
            f = ROOT / name / item
            dest = source / name / item
            if f.is_dir():
                shutil.copytree(f, dest)
            else:
                copy(f, dest)
    for name in ("dashboard", "extension"):
        run("npm", "ci", "--include=dev", "--no-audit", "--no-fund", cwd=source / name)
    build_env = {k: v for k, v in os.environ.items() if not k.startswith("VITE_")}
    run("npm", "run", "build", cwd=source / "extension", env=build_env)
    shutil.copytree(source / "extension/dist", app / "extension/dist")
    copy(
        source / "extension/static/manifest.json",
        app / "extension/static/manifest.json",
    )
    stamp_dashboard(app / "extension/dist/dashboard/index.html", public)
    icons = {}
    for size in (16, 32, 48, 128):
        name = f"icons/shortforge-{size}.png"
        target = app / "extension/dist" / name
        target.parent.mkdir(exist_ok=True)
        run(
            "magick",
            "-background",
            "none",
            "-density",
            "288",
            ROOT / "desktop/shortforge.svg",
            "-resize",
            f"{size}x{size}",
            "-strip",
            f"PNG32:{target}",
        )
        icons[str(size)] = name
    manifest = json.loads((app / "extension/dist/manifest.json").read_text())
    manifest["icons"] = icons
    for path in ("extension/dist/manifest.json", "extension/static/manifest.json"):
        write_json(app / path, manifest)
    for dependency in ("react", "react-dom", "scheduler", "lucide-react"):
        copy(
            source / "dashboard/node_modules" / dependency / "LICENSE",
            licenses / (dependency + "-LICENSE.txt"),
        )
    # Include the notices in Scout's standalone distribution too.
    for f in licenses.glob("*-LICENSE.txt"):
        copy(f, app / "extension/dist/dashboard/licenses" / f.name)


def build_python(app, wheelhouse):
    dest = app / ".venv"
    run(PYTHON, "-m", "venv", "--without-pip", str(dest))
    installer = ROOT / ".venv/bin/python"
    if not installer.is_file():
        installer = Path(PYTHON)
    lock = ROOT / "engine/requirements-lock.txt"
    run(
        installer,
        "-m",
        "pip",
        "download",
        "--disable-pip-version-check",
        "--require-hashes",
        "--only-binary=:all:",
        "--no-deps",
        "-d",
        wheelhouse,
        "-r",
        lock,
    )
    run(
        installer,
        "-m",
        "pip",
        "--python",
        str(dest / "bin/python"),
        "install",
        "--disable-pip-version-check",
        "--no-compile",
        "--no-index",
        "--require-hashes",
        "--only-binary=:all:",
        "--no-deps",
        "--find-links",
        wheelhouse,
        "-r",
        lock,
    )
    # Only module entry points are used. Pip console scripts and activation
    # scripts otherwise embed the ephemeral build path.
    for f in (dest / "bin").iterdir():
        f.unlink()
    (dest / "bin/python3.15").symlink_to(PYTHON)
    for name in ("python", "python3"):
        (dest / "bin" / name).symlink_to("python3.15")
    (dest / "pyvenv.cfg").write_text(
        "home = /usr/bin\ninclude-system-site-packages = false\nversion = 3.15\n"
    )
    site = dest / "lib/python3.15/site-packages"
    (site / "shortforge.pth").write_text("../../../..\n")
    # The imageio wheel's legacy standalone FFmpeg is below our version floor.
    # ShortForge already bundles its own verified, supported media executables.
    for f in dest.glob(
        "lib*/python3.15/site-packages/imageio_ffmpeg/binaries/ffmpeg-*"
    ):
        f.unlink()
    for folder in dest.rglob("__pycache__"):
        shutil.rmtree(folder)
    # Pip hashes the generated console scripts, whose absolute shebang includes
    # the staging path. The wheel receipts must describe the files we ship.
    for record in dest.glob("lib*/python3.15/site-packages/*.dist-info/RECORD"):
        site_dir = record.parent.parent
        with record.open(newline="") as contents:
            rows = [
                row for row in csv.reader(contents) if (site_dir / row[0]).is_file()
            ]
        with record.open("w", newline="") as output:
            csv.writer(output, lineterminator="\n").writerows(sorted(rows))
    for f in sorted((ROOT / "engine").rglob("*.py")):
        rel = f.relative_to(ROOT)
        if (
            "tests" not in rel.parts
            and not f.name.startswith("test_")
            and f.name != "conftest.py"
        ):
            copy(f, app / rel)
    for name in (
        "requirements-lock.txt",
        "requirements.txt",
        "requirements-optional.txt",
        "requirements-ocr.txt",
    ):
        copy(ROOT / "engine" / name, app / "engine" / name)


def build_native(cache, app, licenses):
    concat = json.loads((ROOT / "vendor/concat-release.json").read_text())
    pinned = concat["linux"]["x86_64"]
    name = pinned["url"].rsplit("/", 1)[1]
    image = verified_asset(cache, name, pinned, ROOT / "data/runtime/concat" / name)
    dest = app / "data/runtime/concat" / ("v" + concat["version"])
    dest.mkdir(parents=True)
    # Make a private executable copy: the release cache may be read-only.
    local_image = dest / "extract.AppImage"
    shutil.copyfile(image, local_image)
    local_image.chmod(0o700)
    run(local_image, "--appimage-extract", cwd=dest, stdout=subprocess.DEVNULL)
    local_image.unlink()
    copy(ROOT / "vendor/concat-release.json", app / "vendor/concat-release.json")
    ff = PINS["ffmpeg"]
    archive = verified_asset(cache, ff["url"].rsplit("/", 1)[1], ff)
    binaries = {}
    dest = app / "data/runtime/ffmpeg" / ff["release"]
    dest.mkdir(parents=True)
    with tarfile.open(archive, "r|xz") as package:
        for member in package:
            name = Path(member.name).name
            if not member.isfile():
                continue
            if member.name.endswith("/bin/" + name) and name in ("ffmpeg", "ffprobe"):
                target = dest / name
                with target.open("xb") as output:
                    shutil.copyfileobj(package.extractfile(member), output)
                target.chmod(0o755)
                binaries[name] = digest(target)
            elif member.name.endswith("/LICENSE.txt"):
                (licenses / "FFmpeg-LICENSE.txt").write_bytes(
                    package.extractfile(member).read()
                )
    if set(binaries) != {"ffmpeg", "ffprobe"}:
        raise ValueError("Pinned release is missing a media executable")
    write_json(
        dest / "verified.json", {"archive_sha256": ff["sha256"], "binaries": binaries}
    )
    write_json(
        app / "vendor/ffmpeg-release.json",
        {
            "version": ff["version"],
            "release": ff["release"],
            "source": "https://github.com/FFmpeg-Builds/FFmpeg-Builds",
            "platforms": {
                "Linux-x86_64": {k: ff[k] for k in ("url", "bytes", "sha256")}
            },
        },
    )


def source_bundle(cache, licenses, target, epoch):
    checksums = {}
    archives = {}
    with tarfile.open(target, "w") as out:
        for name, record in sorted(PINS["sources"].items()):
            path = verified_asset(cache, name, record)
            archives[name] = path
            with tempfile.NamedTemporaryFile(dir=target.parent) as tmp:
                normalized = Path(tmp.name)
                normalize_source_archive(path, normalized, epoch)
                checksums[name] = {
                    "original_sha256": record["sha256"],
                    "archived_sha256": digest(normalized),
                }
                add_file(out, normalized, name, epoch)
            if name == "concat-source.tar.gz":
                with tarfile.open(path) as src:
                    for item in ("LICENSE", "THIRD_PARTY_NOTICES.md"):
                        archive_name = next(
                            a
                            for a in src.getnames()
                            if a.count("/") == 1 and a.endswith("/" + item)
                        )
                        (licenses / ("Concat-" + item)).write_bytes(
                            src.extractfile(archive_name).read()
                        )
        for origin, name in (
            (HERE / "release-inputs.json", "release-inputs.json"),
            (HERE / "THIRD-PARTY.md", "THIRD-PARTY.md"),
            (HERE / "README.md", "RELEASE-GUIDE.md"),
            (ROOT / "vendor/concat-release.json", "concat-release.json"),
            (ROOT / "engine/requirements-lock.txt", "python-wheel-lock.txt"),
        ):
            add_file(out, origin, name, epoch)
        inventory = (
            json.dumps(dependency_inventory(archives), indent=2, sort_keys=True) + "\n"
        ).encode()
        out.addfile(
            tar_entry("SOURCE-INVENTORY.json", len(inventory), epoch),
            io.BytesIO(inventory),
        )
        for script in ("native_sources.py", "source_archives.py"):
            add_file(out, HERE / script, script, epoch)
        data = (json.dumps(checksums, indent=2, sort_keys=True) + "\n").encode()
        out.addfile(
            tar_entry("SOURCE-CHECKSUMS.json", len(data), epoch), io.BytesIO(data)
        )


def elf_requires(payload, output):
    provides = set()
    needed = set()
    for path in payload.rglob("*"):
        if path.is_symlink() or not path.is_file():
            continue
        with path.open("rb") as f:
            if f.read(4) != b"\x7fELF":
                continue
        dynamic = subprocess.check_output(["readelf", "-d", path], text=True)
        provides.update(re.findall(r"\(SONAME\).*?\[([^]]+)\]", dynamic))
        needed.update(re.findall(r"\(NEEDED\).*?\[([^]]+)\]", dynamic))
    output.write_text(
        "".join(f"Requires: {name}()(64bit)\n" for name in sorted(needed - provides))
    )


def scout_zip(extension, target, epoch):
    # DOS format starts in 1980.
    stamp = datetime.fromtimestamp(max(epoch, 315532800), timezone.utc).timetuple()[:6]
    with ZipFile(target, "w", compression=ZIP_DEFLATED) as z:
        for f in sorted(extension.rglob("*")):
            if f.is_file():
                member = ZipInfo(f.relative_to(extension).as_posix(), stamp)
                member.external_attr = 0o100644 << 16
                z.writestr(member, f.read_bytes(), compress_type=ZIP_DEFLATED)


def audit_payload(app, public):
    # Only immutable program resources may ship. The release is built in a
    # clean directory and this check also catches accidental static-file leaks.
    if set(p.name for p in app.iterdir()) != {
        ".venv",
        "engine",
        "extension",
        "vendor",
        "data",
        "desktop-release.json",
    }:
        raise ValueError("Unexpected top-level package content.")
    if set(p.name for p in (app / "data").iterdir()) != {"runtime"}:
        raise ValueError("A writable workspace was included in the application bundle.")
    if set(p.name for p in (app / "data/runtime").iterdir()) != {"ffmpeg", "concat"}:
        raise ValueError("Unexpected native runtime directory.")
    if json.loads((app / "desktop-release.json").read_text()) != public:
        raise ValueError("Unexpected release defaults.")
    sensitive = re.compile(
        rb"(?:"
        + rb"GOCSPX-"
        + rb"|sb_secret_)[A-Za-z0-9_-]{15,}|-----BEGIN (?:[A-Z0-9]+ )?PRIVATE KEY-----"
    )
    for tree in ("engine", "extension"):
        for f in (app / tree).rglob("*"):
            if f.is_symlink():
                raise ValueError(f"Unexpected symlink in {tree}: {f.name}")
            if f.name.startswith(".env") or f.suffix.lower() in {
                ".db",
                ".sqlite",
                ".sqlite3",
                ".key",
                ".pem",
                ".p12",
            }:
                raise ValueError(f"Private data file in {tree}: {f.name}")
            if f.is_file() and sensitive.search(f.read_bytes()):
                raise ValueError(f"Secret material in {tree}: {f.name}")
    # Prove that the shipped interpreter resolves ShortForge and binary wheels
    # from outside the source/build tree with user settings disabled.
    run(
        app / ".venv/bin/python",
        "-I",
        "-B",
        "-c",
        "import engine, fastapi, httpx, cryptography, PIL, yt_dlp; "
        "from pathlib import Path; import sys; "
        "assert Path(engine.__file__).resolve().parents[1] == Path(sys.prefix).parent",
        cwd="/",
    )


def sign_release(rpm, fingerprint, work):
    if not re.fullmatch(r"(?:[0-9A-Fa-f]{40}|[0-9A-Fa-f]{64})", fingerprint):
        raise ValueError(
            "Use the complete fingerprint of the publisher's existing signing key."
        )
    key = work / "shortforge-signing-key.asc"
    with key.open("wb") as f:
        run("gpg", "--batch", "--armor", "--export", fingerprint, stdout=f)
    if not key.stat().st_size:
        raise ValueError("The publisher's public signing key is unavailable.")
    run("rpmsign", "--define", f"_openpgp_sign_id {fingerprint}", "--addsign", rpm)
    # Verify using only this release key. Do not alter the desktop's trust store.
    db = work / "rpm-keyring"
    db.mkdir()
    run("rpmkeys", "--dbpath", str(db), "--import", key)
    run(
        "rpmkeys",
        "--dbpath",
        str(db),
        "--define",
        "_pkgverify_level all",
        "--checksig",
        rpm,
    )
    return key


def build(args):
    if (
        platform.machine() != "x86_64"
        or platform.freedesktop_os_release().get("VERSION_ID") != "45"
        or platform.freedesktop_os_release().get("ID") != "fedora"
    ):
        raise ValueError("Build on Fedora 45 x86_64 to match the binary runtime ABI.")
    if not args.release or args.release < 1:
        raise ValueError("The RPM release number must be positive.")
    public = configuration(args.settings, args.release)
    epoch = release_epoch()
    args.output.mkdir(parents=True, exist_ok=True)
    args.cache.mkdir(parents=True, exist_ok=True)
    args.wheelhouse.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(
        prefix=".shortforge-release-", dir=args.output
    ) as tmp:
        work = Path(tmp)
        buildroot = work / "payload"
        app = buildroot / "usr/libexec/shortforge"
        licenses = buildroot / "usr/share/licenses/shortforge"
        licenses.mkdir(parents=True)
        app.mkdir(parents=True)
        build_web(work, app, licenses, public)
        build_python(app, args.wheelhouse)
        build_native(args.cache, app, licenses)
        write_json(app / "desktop-release.json", public)
        copy(HERE / "shortforge", buildroot / "usr/bin/shortforge")
        copy(
            ROOT / "desktop/shortforge.desktop",
            buildroot / "usr/share/applications/shortforge.desktop",
        )
        copy(
            ROOT / "desktop/shortforge.svg",
            buildroot / "usr/share/icons/hicolor/scalable/apps/shortforge.svg",
        )
        copy(
            HERE / "io.github.Naeem001_rgb.ShortForge.metainfo.xml",
            buildroot
            / "usr/share/metainfo/io.github.Naeem001_rgb.ShortForge.metainfo.xml",
        )
        copy(HERE / "THIRD-PARTY.md", licenses / "THIRD-PARTY.md")
        run(
            "desktop-file-validate",
            buildroot / "usr/share/applications/shortforge.desktop",
        )
        run(
            "appstreamcli",
            "validate",
            "--no-net",
            buildroot
            / "usr/share/metainfo/io.github.Naeem001_rgb.ShortForge.metainfo.xml",
        )
        sources = work / (
            "shortforge-" + public["version"] + "-third-party-sources.tar"
        )
        source_bundle(args.cache, licenses, sources, epoch)
        audit_payload(app, public)
        archive = work / (
            "ShortForge-Scout-"
            + json.loads((app / "extension/dist/manifest.json").read_text())["version"]
            + ".zip"
        )
        scout_zip(app / "extension/dist", archive, epoch)
        req = work / "elf-requires.spec"
        elf_requires(buildroot, req)
        top = work / "rpmbuild"
        for path in buildroot.rglob("*"):
            os.utime(path, (epoch, epoch), follow_symlinks=False)
        env = {
            **os.environ,
            "SHORTFORGE_BUILD_PAYLOAD": str(buildroot),
            "SOURCE_DATE_EPOCH": str(epoch),
        }
        run(
            args.rpmbuild,
            "-bb",
            "--define",
            f"_topdir {top}",
            "--define",
            "_buildhost shortforge-builder",
            "--define",
            "use_source_date_epoch_as_buildtime 1",
            "--define",
            "clamp_mtime_to_source_date_epoch 1",
            "--define",
            f"sf_version {public['version']}",
            "--define",
            f"sf_release {args.release}",
            "--define",
            f"sf_requires {req}",
            "--define",
            "_binary_payload w9T4.zstdio",
            HERE / "shortforge.spec",
            env=env,
        )
        (rpm,) = (top / "RPMS/x86_64").glob("*.rpm")
        run("rpm", "-K", "--nosignature", rpm)
        outputs = [rpm, archive, sources]
        if args.sign_with:
            outputs.append(sign_release(rpm, args.sign_with, work))
        sums = work / f"{rpm.stem}.sha256"
        sums.write_text("".join(f"{digest(f)}  {f.name}\n" for f in outputs))
        outputs.append(sums)
        for f in outputs:
            target = args.output / f.name
            with tempfile.NamedTemporaryFile(dir=args.output, delete=False) as staging:
                temp = Path(staging.name)
            try:
                shutil.copyfile(f, temp)
                temp.chmod(0o644)
                temp.replace(target)
            finally:
                temp.unlink(missing_ok=True)
        print("\n".join(str(args.output / f.name) for f in outputs))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    cache = (
        Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache"))
        / "shortforge-release"
    )
    parser.add_argument(
        "--settings",
        type=Path,
        default=ROOT / ".env",
        help="Read only the public project configuration.",
    )
    parser.add_argument("--cache", type=Path, default=cache / "native")
    parser.add_argument("--wheelhouse", type=Path, default=cache / "wheels")
    parser.add_argument("--output", type=Path, default=ROOT / "dist")
    parser.add_argument("--release", type=int, default=PINS["release"])
    parser.add_argument("--rpmbuild", default="rpmbuild")
    parser.add_argument(
        "--sign-with",
        metavar="FINGERPRINT",
        help="Sign and verify the RPM with an existing publisher key.",
    )
    try:
        build(parser.parse_args())
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        raise SystemExit(str(exc)) from None
