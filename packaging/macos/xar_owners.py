"""Keep release-builder accounts out of unsigned and signed Installer envelopes."""

import hashlib
import os
from pathlib import Path
import shutil
import struct
from tempfile import NamedTemporaryFile
from xml.etree import ElementTree as ET
import zlib

CANONICAL = {
    "uid": "0",
    "gid": "0",
    "user": "root",
    "group": "wheel",
    "uname": "root",
    "gname": "wheel",
}
HEADER = struct.Struct(">4sHHQQI")


def noncanonical_owners(toc):
    return [
        field
        for f in toc.iter("file")
        for field in f
        if field.tag in CANONICAL and field.text != CANONICAL[field.tag]
    ]


def require_clean_owners(path):
    with path.open("rb") as package:
        magic, header, version, packed_size, size, _ = HEADER.unpack(
            package.read(HEADER.size)
        )
        if (magic, header, version) != (
            b"xar!",
            HEADER.size,
            1,
        ) or size > 8 * 1024 * 1024:
            raise ValueError("Unsupported Installer envelope")
        toc = ET.fromstring(zlib.decompress(package.read(packed_size))).find("toc")
        if noncanonical_owners(toc):
            raise ValueError(
                "Build-machine ownership is present in the Installer envelope"
            )


def normalize_unsigned(path):
    """Preserve every payload byte and offset. Rebuild only the unsigned TOC."""
    with path.open("rb") as original:
        magic, header, version, length, size, algorithm = HEADER.unpack(
            original.read(HEADER.size)
        )
        if (magic, header, version) != (
            b"xar!",
            HEADER.size,
            1,
        ) or size > 8 * 1024 * 1024:
            raise ValueError("Unsupported Installer envelope")
        toc_bytes = original.read(length)
        root = ET.fromstring(zlib.decompress(toc_bytes))
        toc = root.find("toc")
        fields = noncanonical_owners(toc)
        if not fields:
            return
        if any(
            e.tag.split("}")[-1] in {"signature", "x-signature"} for e in toc.iter()
        ):
            raise ValueError("A signed Installer envelope cannot be normalized")
        for field in fields:
            field.text = CANONICAL[field.tag]
        record = toc.find("checksum")
        if record is None:
            raise ValueError("The unsigned Installer table has no checksum")
        offset = int(record.findtext("offset"))
        old_size = int(record.findtext("size"))
        digest = record.get("style").lower().replace("-", "")
        xml = ET.tostring(root, encoding="utf-8", xml_declaration=True)
        new_toc = zlib.compress(xml)
        new_sum = hashlib.new(digest, new_toc).digest()
        if old_size != len(new_sum) or offset < 0:
            raise ValueError("Invalid table checksum record")
        with NamedTemporaryFile(dir=path.parent, delete=False) as out:
            temp = Path(out.name)
            try:
                out.write(
                    HEADER.pack(
                        magic, header, version, len(new_toc), len(xml), algorithm
                    )
                )
                out.write(new_toc)
                remaining = offset
                while remaining:
                    block = original.read(min(remaining, 1024 * 1024))
                    if not block:
                        raise ValueError("Truncated Installer heap")
                    out.write(block)
                    remaining -= len(block)
                if original.read(old_size) != hashlib.new(digest, toc_bytes).digest():
                    raise ValueError("Original table checksum mismatch")
                out.write(new_sum)
                shutil.copyfileobj(original, out, 1024 * 1024)
                out.flush()
                os.fsync(out.fileno())
                shutil.copymode(path, temp)
                temp.replace(path)
            finally:
                temp.unlink(missing_ok=True)
