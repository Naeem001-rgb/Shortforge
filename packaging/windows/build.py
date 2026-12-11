#!/usr/bin/env python3
"""Cross-build the native Windows x64 MSI from a reviewed portable stage."""

import argparse
import json
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import tempfile
import tarfile
from zipfile import ZipFile

from msi import author
from dialogs import install_tables
from runtime import asset, stage_python, sha, write_member

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
NATIVE = json.loads((HERE / "native-lock.json").read_text())


def run(*args, **kwargs):
    return subprocess.run(args, check=True, **kwargs)


def json_file(path, data):
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def pack_icon(root, target):
    files = []
    for size in (16, 32, 48, 128):
        data = (root / f"shortforge-{size}.png").read_bytes()
        if data[:8] != b"\x89PNG\r\n\x1a\n" or struct.unpack(">II", data[16:24]) != (
            size,
            size,
        ):
            raise ValueError("Expected a correctly sized ShortForge icon")
        files.append((size, data))
    offset = 6 + 16 * len(files)
    with target.open("wb") as f:
        f.write(struct.pack("<HHH", 0, 1, len(files)))
        for size, data in files:
            f.write(
                struct.pack("<BBBBHHII", size, size, 0, 0, 1, 32, len(data), offset)
            )
            offset += len(data)
        for _, data in files:
            f.write(data)


def build_exe(work, payload, version, release, app):
    pack_icon(app / "extension/dist/icons", work / "ShortForge.ico")
    shutil.copy2(HERE / "shortforge.manifest", work / "shortforge.manifest")
    numeric = ",".join(version.split(".") + [str(release)])
    resource = f'''1 ICON "ShortForge.ico"
1 24 "shortforge.manifest"
1 VERSIONINFO
FILEVERSION {numeric}
PRODUCTVERSION {numeric}
FILEOS 0x40004L
FILETYPE 1
BEGIN
  BLOCK "StringFileInfo"
  BEGIN
    BLOCK "040904b0"
    BEGIN
      VALUE "CompanyName", "ShortForge"
      VALUE "FileDescription", "ShortForge desktop"
      VALUE "FileVersion", "{version}.{release}"
      VALUE "ProductName", "ShortForge"
      VALUE "ProductVersion", "{version}.{release}"
    END
  END
  BLOCK "VarFileInfo"
  BEGIN
    VALUE "Translation", 0x409, 1200
  END
END
'''
    (work / "shortforge.rc").write_text(resource)
    run(
        "x86_64-w64-mingw32-windres",
        "shortforge.rc",
        "-O",
        "coff",
        "-o",
        "shortforge-res.o",
        cwd=work,
    )
    run(
        "x86_64-w64-mingw32-gcc",
        "-Os",
        "-s",
        "-municode",
        "-mwindows",
        "-static-libgcc",
        "-Wl,--no-insert-timestamp,--nxcompat,--dynamicbase,--high-entropy-va",
        "-o",
        payload / "ShortForge.exe",
        HERE / "shortforge.c",
        "shortforge-res.o",
        "-lshell32",
        cwd=work,
    )


def stage_native(work, app, cache):
    record = NATIVE["concat"]
    archive = asset(cache / "inputs", record)
    extracted = work / "editor-msi"
    extracted.mkdir()
    # The official companion MSI is built from the same editor staging tree
    # as upstream's interactive EXE. Extract files without executing setup.
    run("msiextract", "--directory", extracted, archive, stdout=subprocess.DEVNULL)
    choices = [
        p
        for p in extracted.rglob("*")
        if p.name.casefold() == "concat.exe" and p.is_file()
    ]
    if len(choices) != 1:
        raise ValueError("The verified Concat MSI must contain one editor executable.")
    target = app / "data/runtime/concat" / ("v" + record["version"]) / "windows"
    shutil.copytree(choices[0].parent, target)
    original = json.loads((app / "vendor/concat-release.json").read_text())
    json_file(
        app / "vendor/concat-release.json",
        {
            **{
                k: original[k] for k in ("repository", "revision", "license", "version")
            },
            "windows": {"x86_64": {"url": record["url"], "sha256": record["sha256"]}},
        },
    )
    with tarfile.open(asset(cache / "inputs", NATIVE["concat_source"])) as checkout:
        for filename in ("LICENSE", "THIRD_PARTY_NOTICES.md"):
            member = next(
                name
                for name in checkout.getnames()
                if name.partition("/")[2] == filename
            )
            (app / "licenses" / ("Concat-" + filename)).write_bytes(
                checkout.extractfile(member).read()
            )
    json_file(app / "licenses/windows-native-inputs.json", NATIVE)
    ff = NATIVE["ffmpeg"]
    media = asset(cache / "inputs", ff)
    target = app / "data/runtime/ffmpeg" / ff["release"]
    target.mkdir(parents=True)
    binaries = {}
    with ZipFile(media) as z:
        for e in z.infolist():
            name = e.filename.rsplit("/", 1)[-1]
            if e.filename.endswith("/bin/" + name) and name in (
                "ffmpeg.exe",
                "ffprobe.exe",
            ):
                write_member(z, e, target / name)
                binaries[name] = sha(target / name)
            if e.filename.endswith("/LICENSE.txt"):
                (app / "licenses/FFmpeg-LICENSE.txt").write_bytes(z.read(e))
    if set(binaries) != {"ffmpeg.exe", "ffprobe.exe"}:
        raise ValueError("Verified archive is missing media tools.")
    json_file(
        target / "verified.json", {"archive_sha256": ff["sha256"], "binaries": binaries}
    )
    json_file(
        app / "vendor/ffmpeg-release.json",
        {
            "version": ff["version"],
            "release": ff["release"],
            "source": "https://github.com/FFmpeg-Builds/FFmpeg-Builds",
            "platforms": {
                "Windows-x86_64": {k: ff[k] for k in ("bytes", "url", "sha256")}
            },
        },
    )


def verified_stage(src):
    if not src.is_dir():
        raise ValueError("Build the portable stage first.")
    allowed = {"engine", "extension", "vendor", "licenses", "desktop-release.json"}
    if {p.name for p in src.iterdir()} != allowed:
        raise ValueError("Unexpected contents in the portable application stage.")
    secret = re.compile(
        rb"(?:GOCSPX-|sb_secret_)[A-Za-z0-9_-]{16,}|-----BEGIN (?:[A-Z0-9]+ )?PRIVATE KEY-----"
    )
    for p in src.rglob("*"):
        if (
            p.is_symlink()
            or p.name.startswith(".env")
            or p.suffix.lower()
            in {".p12", ".pfx", ".key", ".db", ".sqlite", ".sqlite3"}
        ):
            raise ValueError(f"Refusing private or linked stage input: {p.name}")
        if (
            p.is_file()
            and p.suffix.lower() in {".py", ".html", ".js", ".json", ".txt"}
            and secret.search(p.read_bytes())
        ):
            raise ValueError(f"Refusing credential material in stage file: {p.name}")
    public = json.loads((src / "desktop-release.json").read_text())
    if set(public) - {
        "version",
        "release",
        "format",
        "supabase_url",
        "supabase_publishable_key",
        "scout_extension_id",
    }:
        raise ValueError("Unexpected field in the public release descriptor.")
    if not re.fullmatch(
        r"https://[a-z0-9]{20}\.supabase\.co", public.get("supabase_url", "")
    ) or not re.fullmatch(
        r"sb_publishable_[A-Za-z0-9_-]{15,180}",
        public.get("supabase_publishable_key", ""),
    ):
        raise ValueError("Supply the project's public Supabase defaults.")
    if (
        'data-shortforge-desktop="1"'
        not in (src / "extension/dist/dashboard/index.html").read_text()
    ):
        raise ValueError("Dashboard assets have not been staged for a desktop release.")
    return public


def sign(path, args):
    if not args.sign_pfx:
        return
    if (
        args.password_file
        and os.name == "posix"
        and args.password_file.stat().st_mode & 0o077
    ):
        raise ValueError("Restrict access to the signing password file.")
    if not args.timestamp_url or not re.fullmatch(
        r"https?://[^/\s@]+(?:/[^\s]*)?", args.timestamp_url
    ):
        raise ValueError("Supply the signing provider's RFC 3161 timestamp URL.")
    temp = path.with_name("signed-" + path.name)
    options = ["-readpass", args.password_file] if args.password_file else []
    run(
        "osslsigncode",
        "sign",
        "-pkcs12",
        args.sign_pfx,
        *options,
        "-n",
        "ShortForge",
        "-h",
        "sha256",
        "-ts",
        args.timestamp_url,
        "-in",
        path,
        "-out",
        temp,
    )
    trust = ["-CAfile", args.trust_ca] if args.trust_ca else []
    run("osslsigncode", "verify", *trust, "-in", temp)
    temp.replace(path)


def build(args):
    public = verified_stage(args.stage)
    if not args.sign_pfx and (
        args.password_file or args.trust_ca or args.timestamp_url
    ):
        raise ValueError("Signing options require the publisher's PFX.")
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    stage = args.stage.resolve()
    cache = args.cache.resolve()
    name = f"ShortForge-{public['version']}-{public['release']}-Windows-x64.msi"
    with tempfile.TemporaryDirectory(dir=output, prefix=".windows-build-") as tmp:
        work = Path(tmp)
        payload = work / "payload"
        app = payload / "app"
        shutil.copytree(stage, app)
        stage_python(app, cache)
        stage_native(work, app, cache)
        shutil.copy2(HERE / "THIRD-PARTY.md", app / "licenses/Windows-NOTICES.md")
        build_exe(work, payload, public["version"], public["release"], app)
        sign(payload / "ShortForge.exe", args)
        author(payload, work / "ShortForge.wxs", public["version"], public["release"])
        epoch = int(os.environ.get("SOURCE_DATE_EPOCH", "1767225600"))
        if not 315532800 <= epoch <= 4354819199:
            raise ValueError("SOURCE_DATE_EPOCH must fit a Windows cabinet timestamp.")
        for path in payload.rglob("*"):
            os.utime(path, (epoch, epoch), follow_symlinks=False)
        msi = work / name
        run(
            "wixl",
            "--arch",
            "x64",
            "-o",
            msi,
            "ShortForge.wxs",
            cwd=work,
            env={
                **os.environ,
                "TZ": "UTC",
                "LC_ALL": "C",
                "SOURCE_DATE_EPOCH": str(epoch),
            },
        )
        install_tables(msi, work, epoch)
        sign(msi, args)
        for table in ("File", "Shortcut", "Registry", "Upgrade", "Dialog"):
            text = subprocess.check_output(["msiinfo", "export", msi, table], text=True)
            if len(text.splitlines()) <= 3:
                raise ValueError(f"Installer is missing its {table} records")
        data = sha(msi) + "  " + name + "\n"
        checksum = work / (name + ".sha256")
        checksum.write_text(data)
        msi.replace(output / name)
        checksum.replace(output / checksum.name)
        print(data.strip(), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--stage",
        type=Path,
        required=True,
        help="Fresh release stage produced by packaging/portable_stage.py.",
    )
    parser.add_argument("--output", type=Path, default=ROOT / "dist/windows")
    parser.add_argument(
        "--cache",
        type=Path,
        default=Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache"))
        / "shortforge-windows",
    )
    parser.add_argument("--sign-pfx", type=Path)
    parser.add_argument("--password-file", type=Path)
    parser.add_argument("--trust-ca", type=Path)
    parser.add_argument("--timestamp-url")
    try:
        build(parser.parse_args())
    except (ValueError, OSError, subprocess.CalledProcessError) as error:
        raise SystemExit(str(error)) from None
