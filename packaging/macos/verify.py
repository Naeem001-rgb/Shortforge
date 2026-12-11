#!/usr/bin/env python3
"""Inspect an unsigned portable PKG independently of its build directory."""

import argparse
import gzip
import hashlib
import io
import json
import posixpath
from pathlib import Path
import plistlib
import stat
import struct
from xml.etree import ElementTree as ET
import zlib

from package_format import BUNDLE, IDENTIFIER, bundle_build_version
from xar_owners import noncanonical_owners


def bill_of_materials(raw):
    """Read the BOMStore Paths tree and resolve each record's parent ID."""
    magic, version, _, index_start, index_length, vars_start, vars_length = (
        struct.unpack_from(">8s6I", raw)
    )
    if (
        magic != b"BOMStore"
        or version != 1
        or index_start + index_length > len(raw)
        or vars_start + vars_length > len(raw)
    ):
        raise ValueError("Invalid bill of materials header")
    pointers = struct.unpack_from(">I", raw, index_start)[0]
    if 4 + pointers * 8 > index_length:
        raise ValueError("Invalid bill of materials index")

    def block(number):
        if not 0 < number < pointers:
            raise ValueError("Invalid bill of materials block")
        start, length = struct.unpack_from(">II", raw, index_start + 4 + number * 8)
        if start + length > len(raw):
            raise ValueError("Truncated bill of materials block")
        return raw[start : start + length]

    count = struct.unpack_from(">I", raw, vars_start)[0]
    pos = vars_start + 4
    roots = {}
    for _ in range(count):
        idx, size = struct.unpack_from(">IB", raw, pos)
        pos += 5
        roots[raw[pos : pos + size].decode()] = idx
        pos += size
    tree = block(roots["Paths"])
    marker, version, node, _, entries = struct.unpack_from(">4s4I", tree)
    if marker != b"tree" or version != 1 or entries > 200000:
        raise ValueError("Unexpected bill of materials Paths tree")
    records = {}
    seen = set()
    while node:
        if node in seen:
            raise ValueError("Cyclic bill of materials tree")
        seen.add(node)
        data = block(node)
        leaf, n, next_leaf, _ = struct.unpack_from(">HHII", data)
        if not leaf:
            node = struct.unpack_from(">I", data, 12)[0]
            continue
        for i in range(n):
            inf, name = struct.unpack_from(">II", data, 12 + i * 8)
            uid, info = struct.unpack_from(">II", block(inf))
            text = block(name)
            parent = struct.unpack_from(">I", text)[0]
            name = text[4:].split(b"\x00")[0].decode()
            info = block(info)
            mode, user, group, _, length = struct.unpack_from(">H4I", info, 4)
            if user or group or "/" in name or uid in records:
                raise ValueError("Invalid BOM file entry")
            records[uid] = (parent, name, mode, length)
        node = next_leaf
    if len(records) != entries:
        raise ValueError("BOM path count mismatch")

    def filename(uid):
        parts = []
        visited = set()
        while uid:
            if uid in visited:
                raise ValueError("Cyclic BOM file name")
            visited.add(uid)
            uid, name, _, _ = records[uid]
            parts.append(name)
        return "/".join(reversed(parts))

    return {filename(uid): (mode, size) for uid, (_, _, mode, size) in records.items()}


def cpu_slices(header):
    if header.startswith(b"\xcf\xfa\xed\xfe"):
        numbers = [struct.unpack_from("<I", header, 4)[0]]
    elif header[:4] in {b"\xca\xfe\xba\xbe", b"\xca\xfe\xba\xbf"}:
        count = struct.unpack_from(">I", header, 4)[0]
        if count > 32:
            return set()
        width = 32 if header[3] == 191 else 20
        numbers = [
            struct.unpack_from(">I", header, 8 + i * width)[0] for i in range(count)
        ]
    else:
        return set()
    return {
        {0x0100000C: "arm64", 0x01000007: "x86_64"}.get(cpu, str(cpu))
        for cpu in numbers
    }


def inspect(path, arch):
    with path.open("rb") as package:
        magic, header, ver, compressed, raw_size, algorithm = struct.unpack(
            ">4sHHQQI", package.read(28)
        )
        if magic != b"xar!" or ver != 1 or header != 28 or raw_size > 8 * 1024 * 1024:
            raise ValueError("Invalid XAR header")
        compressed_toc = package.read(compressed)
        raw = zlib.decompress(compressed_toc)
        if len(raw) != raw_size:
            raise ValueError("Invalid XAR contents")
        toc = ET.fromstring(raw).find("toc")
        if noncanonical_owners(toc):
            raise ValueError(
                "Build-machine ownership is present in the Installer envelope"
            )
        base = header + compressed
        checksum = toc.find("checksum")
        if checksum is not None:
            package.seek(base + int(checksum.findtext("offset")))
            stored = package.read(int(checksum.findtext("size")))
            if (
                stored
                != hashlib.new(
                    checksum.get("style").lower().replace("-", ""), compressed_toc
                ).digest()
            ):
                raise ValueError("XAR table checksum mismatch")

        def visit(el, prefix=""):
            for f in el.findall("file"):
                name = f.findtext("name")
                key = prefix + name
                if f.findtext("type") == "directory":
                    yield from visit(f, key + "/")
                else:
                    yield key, f

        files = dict(visit(toc))

        def member(name):
            d = files[name].find("data")
            p = base + int(d.findtext("offset"))
            package.seek(p)
            b = package.read(int(d.findtext("length")))
            ms = d.find("archived-checksum")
            if (
                ms is not None
                and hashlib.new(ms.get("style").lower().replace("-", ""), b).hexdigest()
                != ms.text
            ):
                raise ValueError("Damaged XAR member: " + name)
            enc = d.find("encoding")
            style = enc.get("style") if enc is not None else "application/octet-stream"
            if style == "application/x-gzip":
                b = zlib.decompress(b)
            elif style != "application/octet-stream":
                raise ValueError("Unexpected XAR compression " + style)
            if len(b) != int(d.findtext("size")):
                raise ValueError("Invalid member length")
            return b

        display = ET.fromstring(member("Distribution"))
        info = ET.fromstring(member("ShortForge.pkg/PackageInfo"))
        if (
            display.find("options").get("hostArchitectures") != arch
            or info.get("identifier") != IDENTIFIER
            or info.get("install-location") != "/Applications"
        ):
            raise ValueError("Package platform or install location mismatch")
        bom = bill_of_materials(member("ShortForge.pkg/Bom"))
        minimum = display.find("volume-check/allowed-os-versions/os-version").get("min")
        payload = member("ShortForge.pkg/Payload")
    filesizes = {}
    modes = {}
    details = {}
    machine_images = set()
    media_hashes = {}
    with gzip.GzipFile(fileobj=io.BytesIO(payload)) as cpio:
        while True:
            h = cpio.read(76)
            if h[:6] != b"070707" or len(h) != 76:
                raise ValueError("Invalid cpio entry")
            mode = int(h[18:24], 8)
            size = int(h[65:76], 8)
            namesize = int(h[59:65], 8)
            name = cpio.read(namesize).rstrip(b"\0").decode()
            if name == "TRAILER!!!":
                break
            if (
                (
                    name != "./ShortForge.app"
                    and not name.startswith("./ShortForge.app/")
                )
                or ".." in Path(name).parts
                or name in filesizes
            ):
                raise ValueError("Unexpected payload path")
            if int(h[24:30], 8) or int(h[30:36], 8) or mode & 0o6000:
                raise ValueError("Unexpected owner or mode")
            filesizes[name] = size
            modes[name] = mode
            if name.endswith(
                (
                    ".app/Contents/Info.plist",
                    "shortforge/desktop-release.json",
                    "Helpers/FFmpeg/verified.json",
                )
            ) or stat.S_ISLNK(mode):
                if size > 1024 * 1024:
                    raise ValueError("Unbounded payload metadata")
                details[name] = cpio.read(size)
            else:
                first = cpio.read(min(size, 4096))
                if stat.S_ISREG(mode):
                    cpus = cpu_slices(first)
                    if cpus:
                        if arch not in cpus:
                            raise ValueError("CPU mismatch inside payload: " + name)
                        machine_images.add(name)
                media = name in {
                    "./ShortForge.app/Contents/Helpers/FFmpeg/ffmpeg",
                    "./ShortForge.app/Contents/Helpers/FFmpeg/ffprobe",
                }
                hasher = hashlib.sha256(first) if media else None
                remaining = size - len(first)
                while remaining:
                    b = cpio.read(min(remaining, 1024 * 1024))
                    if not b:
                        raise ValueError("Truncated payload")
                    if hasher is not None:
                        hasher.update(b)
                    remaining -= len(b)
                if hasher is not None:
                    media_hashes[Path(name).name] = hasher.hexdigest()
    bom.pop(".", None)
    if bom.keys() != filesizes.keys():
        raise ValueError("BOM and payload paths differ")
    for name, (record_mode, record_size) in bom.items():
        if record_mode != modes[name] or (
            stat.S_ISREG(record_mode) and record_size != filesizes[name]
        ):
            raise ValueError("BOM and payload attributes differ: " + name)
    start = "./ShortForge.app/Contents/"
    plist = plistlib.loads(details[start + "Info.plist"])
    app = start + "Resources/shortforge/"
    if (
        plist["CFBundleIdentifier"] != BUNDLE
        or plist["LSMinimumSystemVersion"] != minimum
        or plist["CFBundleURLTypes"][0]["CFBundleURLSchemes"] != ["shortforge"]
    ):
        raise ValueError("Finder registration does not match package")
    for name in (
        "MacOS/ShortForge",
        "Frameworks/PythonRuntime/bin/python3.15",
        "Helpers/FFmpeg/ffmpeg",
        "Helpers/FFmpeg/ffprobe",
        "Helpers/Concat.app/Contents/MacOS/concat",
    ):
        n = start + name
        if n not in machine_images or not filesizes.get(n) or not modes[n] & 0o111:
            raise ValueError("Missing executable " + name)
    for name in (
        app + "engine/__main__.py",
        app + "engine/desktop.py",
        app + "extension/dist/dashboard/index.html",
    ):
        if not filesizes.get(name):
            raise ValueError("Missing packaged application file")
    for name, value in details.items():
        if stat.S_ISLNK(modes[name]):
            link = value.decode()
            dest = "./" + posixpath.normpath(
                posixpath.join(posixpath.dirname(name), link)
            )
            if link.startswith("/") or dest not in filesizes:
                raise ValueError("Broken or external payload link: " + name)
    verified = json.loads(details[start + "Helpers/FFmpeg/verified.json"])
    if verified["binaries"] != media_hashes:
        raise ValueError("Packaged FFmpeg verification hashes are stale")
    public = json.loads(details[app + "desktop-release.json"])
    if set(public) - {
        "format",
        "version",
        "release",
        "supabase_url",
        "supabase_publishable_key",
        "scout_extension_id",
    } or not public["supabase_publishable_key"].startswith("sb_publishable_"):
        raise ValueError("Unexpected release configuration")
    expected_build = bundle_build_version(public["version"], int(public["release"]))
    receipt_bundle = info.find("bundle-version/bundle")
    if (
        plist["CFBundleVersion"] != expected_build
        or receipt_bundle.get("CFBundleVersion") != expected_build
        or plist["CFBundleShortVersionString"] != public["version"]
    ):
        raise ValueError("App and package receipt build versions disagree")
    if any(
        name.endswith(("/.env", "/shortforge.db"))
        or name.startswith(app + "data/accounts/")
        for name in filesizes
    ):
        raise ValueError("Private data was packaged")
    if len(filesizes) != int(info.find("payload").get("numberOfFiles")):
        raise ValueError("Receipt/file count mismatch")
    return {
        "architecture": arch,
        "minimum_macos": minimum,
        "files": len(filesizes),
        "version": info.get("version"),
        "bom_paths_verified": len(bom),
        "public_configuration": True,
        "builder_ownership_clean": True,
        "bundle_build": expected_build,
        "critical_executables": 5,
        "macho_images_in_archive": len(machine_images),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("package", type=Path)
    parser.add_argument("arch", choices=("arm64", "x86_64"))
    a = parser.parse_args()
    print(json.dumps(inspect(a.package, a.arch), indent=2))
