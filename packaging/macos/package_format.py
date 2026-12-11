"""Flat Installer archives, with native Apple tools for signed distributions."""

import gzip
import os
import platform
import re
from shutil import which
import stat
import subprocess
from xml.etree import ElementTree as ET

from xar_owners import normalize_unsigned

BUNDLE = "io.github.Naeem001-rgb.ShortForge"
IDENTIFIER = BUNDLE + ".pkg"


def bundle_build_version(marketing, release):
    """Encode the marketing train and its revision in Apple's 4.2.2-digit fields."""
    if not re.fullmatch(r"(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)", marketing):
        raise ValueError("Use a numeric major.minor.patch version for a Mac release")
    major, minor, patch = map(int, marketing.split("."))
    train = major * 100 + minor + 1
    if train > 9999 or minor > 99 or patch > 99 or not 1 <= release <= 99:
        raise ValueError(
            "The version does not fit Apple's bundle-build fields (release revisions 1–99)."
        )
    return f"{train}.{patch}.{release}"


def distribution(path, arch, version, minimum, *, embedded=True):
    root = ET.Element("installer-gui-script", minSpecVersion="2")
    ET.SubElement(root, "title").text = "ShortForge"
    ET.SubElement(
        root,
        "options",
        {"customize": "never", "require-scripts": "false", "hostArchitectures": arch},
    )
    ET.SubElement(
        root,
        "domains",
        enable_anywhere="false",
        enable_currentUserHome="false",
        enable_localSystem="true",
    )
    volume = ET.SubElement(root, "volume-check")
    ET.SubElement(
        ET.SubElement(volume, "allowed-os-versions"), "os-version", min=minimum
    )
    line = ET.SubElement(root, "choices-outline")
    ET.SubElement(line, "line", choice="shortforge")
    ET.SubElement(
        ET.SubElement(
            root, "choice", id="shortforge", visible="false", title="ShortForge"
        ),
        "pkg-ref",
        id=IDENTIFIER,
    )
    ET.SubElement(
        root, "pkg-ref", id=IDENTIFIER, version=version, onConclusion="none"
    ).text = "#ShortForge.pkg" if embedded else "ShortForge.pkg"
    ET.indent(root)
    ET.ElementTree(root).write(path, encoding="utf-8", xml_declaration=True)


def cpio_payload(source, output):
    """Installer's standard portable ASCII cpio, owner root and group wheel."""
    files = sorted(source.rglob("*"), key=lambda f: f.relative_to(source).as_posix())
    blocks = 0
    with (
        output.open("wb") as file,
        gzip.GzipFile(fileobj=file, mode="wb", compresslevel=4, mtime=0) as archive,
    ):

        def header(name, ino, mode, size):
            value = os.fsencode(name) + b"\0"
            if size >= 8**11 or len(value) >= 8**6:
                raise ValueError("Item exceeds portable cpio limits")
            archive.write(
                (
                    "070707"
                    + f"{0:06o}{ino:06o}{mode:06o}{0:06o}{0:06o}{1:06o}{0:06o}{0:011o}{len(value):06o}{size:011o}"
                ).encode()
                + value
            )

        for idx, path in enumerate(files, 1):
            name = "./" + path.relative_to(source).as_posix()
            st = path.lstat()
            if path.is_symlink():
                value = os.fsencode(os.readlink(path))
                header(name, idx, stat.S_IFLNK | 0o777, len(value))
                archive.write(value)
            elif path.is_dir():
                header(name, idx, stat.S_IFDIR | 0o755, 0)
            elif path.is_file():
                header(name, idx, stat.S_IFREG | (st.st_mode & 0o777), st.st_size)
                with path.open("rb") as src:
                    import shutil

                    shutil.copyfileobj(src, archive, 1024 * 1024)
                blocks += (st.st_size + 1023) // 1024
            else:
                raise ValueError(f"Unexpected payload entry: {path}")
        header("TRAILER!!!", 0, 0, 0)
    return len(files), blocks


def bom_input(source, output):
    """List every item explicitly; the portable mkbom directory walker skips hidden files."""
    entries = sorted(
        source.rglob("*"), key=lambda path: path.relative_to(source).as_posix()
    )
    filenames = [
        "./" + p.relative_to(source).as_posix()
        for p in entries
        if not p.is_symlink() and p.is_file()
    ]
    checksums = {}
    for index in range(0, len(filenames), 128):
        result = subprocess.run(
            ["cksum", "--zero", *filenames[index : index + 128]],
            cwd=source,
            check=True,
            capture_output=True,
        ).stdout
        for record in result.rstrip(b"\0").split(b"\0"):
            checksum, size, name = record.split(b" ", 2)
            checksums[os.fsdecode(name)] = (int(size), int(checksum))
    with output.open("w") as listing:
        listing.write(".\t40755\t0/0\t0\n")
        for path in entries:
            name = "./" + path.relative_to(source).as_posix()
            if any(c in name for c in "\n\t\r"):
                raise ValueError("Unsupported control character in a release filename")
            if path.is_symlink():
                link = os.readlink(path)
                if any(c.isspace() for c in link):
                    raise ValueError(
                        "Portable mkbom cannot encode whitespace in a link target"
                    )
                data = os.fsencode(link)
                checksum = (
                    subprocess.run(
                        ["cksum"], input=data, check=True, capture_output=True
                    )
                    .stdout.split()[0]
                    .decode()
                )
                fields = f"120777\t0/0\t0\t{len(data)}\t{checksum}\t{link}"
            elif path.is_dir():
                fields = "40755\t0/0\t0"
            else:
                size, checksum = checksums[name]
                fields = f"{stat.S_IFREG | (path.stat().st_mode & 0o777):o}\t0/0\t0\t{size}\t{checksum}"
            listing.write(f"{name}\t{fields}\n")


def write_package(
    source, target, arch, version, minimum, work, installer_identity=None
):
    manifest = work / "Distribution"
    distribution(
        manifest, arch, version, minimum, embedded=platform.system() != "Darwin"
    )
    component = work / "ShortForge.pkg"
    if platform.system() == "Darwin":
        import plistlib

        options = work / "bundles.plist"
        subprocess.run(["pkgbuild", "--analyze", "--root", source, options], check=True)
        config = plistlib.loads(options.read_bytes())

        def pin_location(items):
            for item in items:
                item["BundleIsRelocatable"] = False
                item["BundleOverwriteAction"] = "upgrade"
                pin_location(item.get("ChildBundles", []))

        pin_location(config)
        options.write_bytes(plistlib.dumps(config))
        subprocess.run(
            [
                "pkgbuild",
                "--root",
                source,
                "--component-plist",
                options,
                "--identifier",
                IDENTIFIER,
                "--version",
                version,
                "--ownership",
                "recommended",
                "--install-location",
                "/Applications",
                component,
            ],
            check=True,
        )
        cmd = ["productbuild", "--distribution", manifest, "--package-path", work]
        unsigned = target.with_suffix(".unsigned.pkg") if installer_identity else target
        try:
            subprocess.run([*cmd, unsigned], check=True)
            normalize_unsigned(unsigned)
            if installer_identity:
                subprocess.run(
                    [
                        "productsign",
                        "--sign",
                        installer_identity,
                        "--timestamp",
                        unsigned,
                        target,
                    ],
                    check=True,
                )
        finally:
            if installer_identity:
                unsigned.unlink(missing_ok=True)
        return
    if installer_identity:
        raise RuntimeError("Developer ID signing requires a native macOS build.")
    for name in ("mkbom", "xar"):
        if not which(name):
            raise RuntimeError(f"The cross builder requires {name}.")
    component.mkdir()
    n, kb = cpio_payload(source, component / "Payload")
    listing = work / "bom-input.tsv"
    bom_input(source, listing)
    subprocess.run(["mkbom", "-i", listing, component / "Bom"], check=True)
    info = ET.Element(
        "pkg-info",
        {
            "format-version": "2",
            "identifier": IDENTIFIER,
            "version": version,
            "install-location": "/Applications",
            "auth": "root",
            "relocatable": "false",
            "overwrite-permissions": "true",
        },
    )
    ET.SubElement(info, "payload", installKBytes=str(kb), numberOfFiles=str(n))
    ET.SubElement(
        ET.SubElement(info, "bundle-version"),
        "bundle",
        id=BUNDLE,
        path="./ShortForge.app",
        CFBundleVersion=bundle_build_version(
            version.rsplit(".", 1)[0], int(version.rsplit(".", 1)[1])
        ),
        CFBundleShortVersionString=version.rsplit(".", 1)[0],
    )
    ET.SubElement(ET.SubElement(info, "upgrade-bundle"), "bundle", id=BUNDLE)
    ET.indent(info)
    ET.ElementTree(info).write(
        component / "PackageInfo", encoding="utf-8", xml_declaration=True
    )
    subprocess.run(
        [
            "xar",
            "--distribution",
            "--compression=none",
            "-cf",
            target,
            "Distribution",
            "ShortForge.pkg",
        ],
        cwd=work,
        check=True,
    )
