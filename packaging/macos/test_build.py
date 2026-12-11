import gzip
import struct
from xml.etree import ElementTree as ET

from build import HERE, PINS, ROOT, TARGETS, WHEELS, safe_relative
from macho import commands
from package_format import BUNDLE, IDENTIFIER, cpio_payload, distribution
import pytest


def test_wheels_have_exact_lock_versions_and_hashes():
    import re

    lock = (ROOT / "engine/requirements-lock.txt").read_text()
    expected = {
        name.replace("-", "_"): version
        for name, version in re.findall(r"^([\w.-]+)==([^\s;\\]+)", lock, re.MULTILINE)
    }
    for arch in TARGETS:
        wheels = [w for w in WHEELS if arch in w["architectures"]]
        versions = {
            item["file"].split("-")[0]: item["file"].split("-")[1] for item in wheels
        }
        assert all(
            w["sha256"] in lock
            and w["bytes"] > 0
            and w["url"].startswith("https://files.pythonhosted.org/")
            for w in wheels
        )
        if arch == "x86_64":
            assert (
                "cryptography-50.0.2-py311"
                in PINS["intel_abi3"]["cryptography"]["file"]
            )
            versions["cryptography"] = "50.0.2"
        assert versions == expected
        assert PINS["python"][arch]["sha256"] and PINS["ffmpeg"][arch]["sha256"]


def test_distribution_checks_architecture_and_macos_version(tmp_path):
    output = tmp_path / "Distribution"
    distribution(output, "arm64", "0.2.0.2", "15.0")
    root = ET.parse(output).getroot()
    assert root.find("options").attrib == {
        "customize": "never",
        "require-scripts": "false",
        "hostArchitectures": "arm64",
    }
    assert root.find(".//os-version").get("min") == "15.0"
    assert root.find("pkg-ref").get("id") == IDENTIFIER
    assert root.find("pkg-ref").text == "#ShortForge.pkg"
    assert root.find("domains").get("enable_localSystem") == "true"


def test_portable_payload_preserves_modes_links_and_bytes(tmp_path):
    source = tmp_path / "root"
    app = source / "ShortForge.app"
    app.mkdir(parents=True)
    program = app / "ShortForge"
    program.write_bytes(b"program")
    program.chmod(0o755)
    (app / "shortcut").symlink_to(program.name)
    payload = tmp_path / "Payload"
    assert cpio_payload(source, payload) == (3, 1)
    with gzip.open(payload, "rb") as f:
        entries = {}
        while True:
            h = f.read(76)
            assert h[:6] == b"070707"
            name = f.read(int(h[59:65], 8))[:-1].decode()
            if name == "TRAILER!!!":
                break
            entries[name] = (int(h[18:24], 8), f.read(int(h[65:76], 8)))
            assert int(h[24:36], 8) == 0
    assert entries["./ShortForge.app/ShortForge"] == (0o100755, b"program")
    assert entries["./ShortForge.app/shortcut"] == (0o120777, b"ShortForge")


def test_mach_metadata_filters_unsupported_arch_and_checks_minimum(tmp_path):
    exe = tmp_path / "main"
    header = struct.pack("<8I", 0xFEEDFACF, 0x0100000C, 0, 2, 1, 24, 0, 0)
    cmd = struct.pack("<6I", 0x32, 24, 1, 0x000F0000, 0, 0)
    exe.write_bytes(header + cmd)
    assert commands(exe) == {"arm64": ((15, 0), [], [])}
    exe.write_bytes(header + cmd[:7])
    with pytest.raises((ValueError, struct.error)):
        commands(exe)


def test_filtered_archive_members_and_native_artifacts():
    for name in ("/etc/file", "folder/../engine", ".\\outside"):
        with pytest.raises(ValueError):
            safe_relative(name)
    icon = (HERE / "ShortForge.icns").read_bytes()
    assert icon[:4] == b"icns" and struct.unpack_from(">I", icon, 4)[0] == len(icon)
    source = (HERE / "ShortForge.m").read_text()
    assert (
        "application:(NSApplication *)app openURLs:" in source
        and '"shortforge://library"' in source
    )
    assert BUNDLE.endswith(".ShortForge")


@pytest.mark.skipif(
    __import__("sys").platform != "linux",
    reason="Linux cross-builder manifest uses GNU cksum.",
)
def test_cross_bom_lists_hidden_dependencies_and_exact_file_checksums(tmp_path):
    from package_format import bom_input
    import subprocess

    root = tmp_path / "root"
    hidden = root / "ShortForge.app/.dylibs"
    hidden.mkdir(parents=True)
    native = hidden / "media.dylib"
    native.write_bytes(b"fixture-native-module")
    (root / "ShortForge.app/linked").symlink_to(".dylibs/media.dylib")
    target = tmp_path / "bom.paths"
    bom_input(root, target)
    entries = {
        line.split("\t", 1)[0]: line.split("\t")[1:]
        for line in target.read_text().splitlines()
    }
    checksum = (
        subprocess.check_output(["cksum"], input=native.read_bytes())
        .split()[0]
        .decode()
    )
    assert entries["./ShortForge.app/.dylibs"][:2] == ["40755", "0/0"]
    assert entries["./ShortForge.app/.dylibs/media.dylib"][-2:] == [
        str(native.stat().st_size),
        checksum,
    ]
    assert entries["./ShortForge.app/linked"][-1] == ".dylibs/media.dylib"


def test_apple_build_numbers_order_marketing_and_revisions():
    from package_format import bundle_build_version

    builds = [
        ("0.2.0", 1),
        ("0.2.0", 99),
        ("0.2.1", 1),
        ("0.3.0", 1),
        ("0.99.99", 99),
        ("1.0.0", 1),
    ]
    numbers = [
        tuple(map(int, bundle_build_version(ver, rev).split(".")))
        for ver, rev in builds
    ]
    assert numbers == sorted(set(numbers))
    assert all(1 <= a <= 9999 and b <= 99 and c <= 99 for a, b, c in numbers)
    for ver, rev in [
        ("0.2.0", 100),
        ("0.100.0", 1),
        ("0.2.0-preview", 1),
        ("1.2.3", 0),
    ]:
        with pytest.raises(ValueError):
            bundle_build_version(ver, rev)


def test_xar_ownership_normalized_without_changing_payload(tmp_path):
    import hashlib
    import zlib
    from xar_owners import HEADER, normalize_unsigned, require_clean_owners

    payload = b"component payload proof"
    tree = ET.fromstring(
        '<xar><toc><checksum style="sha1"><offset>0</offset><size>20</size></checksum><file><name>ShortForge.pkg</name><uid>1234</uid><gid>1234</gid><user>fixture-builder</user><group>fixture-builders</group><uname>fixture-builder</uname><gname>fixture-builders</gname><type>directory</type><file><name>Payload</name><uid>1234</uid><data><offset>20</offset></data></file></file></toc></xar>'
    )
    xml = ET.tostring(tree, encoding="utf-8", xml_declaration=True)
    packed = zlib.compress(xml)
    path = tmp_path / "fixture.xar"
    path.write_bytes(
        HEADER.pack(b"xar!", HEADER.size, 1, len(packed), len(xml), 1)
        + packed
        + hashlib.sha1(packed).digest()
        + payload
    )
    with pytest.raises(ValueError, match="ownership"):
        require_clean_owners(path)
    normalize_unsigned(path)
    require_clean_owners(path)
    final = path.read_bytes()
    magic, head, ver, packed_size, xml_size, algorithm = HEADER.unpack_from(final)
    rebuilt = final[head : head + packed_size]
    assert len(zlib.decompress(rebuilt)) == xml_size
    assert b"fixture-build" not in zlib.decompress(rebuilt)
    assert final[head + packed_size :] == hashlib.sha1(rebuilt).digest() + payload
    normalize_unsigned(path)
    assert path.read_bytes() == final


def test_native_productbuild_resolves_external_component_before_embedding(tmp_path):
    spec = tmp_path / "Distribution"
    distribution(spec, "x86_64", "0.2.0.2", "15.0", embedded=False)
    assert ET.parse(spec).getroot().find("pkg-ref").text == "ShortForge.pkg"
