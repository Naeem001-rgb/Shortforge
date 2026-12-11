"""Read the load commands needed to qualify the shipped macOS executables."""

from pathlib import Path
import struct

CPUS = {0x01000007: "x86_64", 0x0100000C: "arm64"}


def commands(path: Path):
    with path.open("rb") as f:
        magic = f.read(4)
        if magic == b"\xcf\xfa\xed\xfe":
            offsets = [0]
        elif magic in {b"\xca\xfe\xba\xbe", b"\xca\xfe\xba\xbf"}:
            n = struct.unpack(">I", f.read(4))[0]
            if n > 32:
                return {}
            wide = magic[-1] == 191
            fmt = ">IIQQII" if wide else ">IIIII"
            offsets = [
                struct.unpack(fmt, f.read(struct.calcsize(fmt)))[2] for _ in range(n)
            ]
        else:
            return {}
        result = {}
        for offset in offsets:
            f.seek(offset)
            h = f.read(32)
            if len(h) != 32 or h[:4] != b"\xcf\xfa\xed\xfe":
                continue
            _, cpu, _, _, nc, size, _, _ = struct.unpack("<8I", h)
            if cpu not in CPUS:
                continue
            if size > 8 * 1024 * 1024:
                raise ValueError(f"Invalid Mach-O commands: {path.name}")
            raw = f.read(size)
            pos = 0
            deps = []
            rpaths = []
            minimum = (0, 0)
            for _ in range(nc):
                cmd, length = struct.unpack_from("<II", raw, pos)
                if length < 8 or pos + length > len(raw):
                    raise ValueError(f"Truncated Mach-O: {path.name}")
                if cmd in (0x32, 0x24):
                    v = struct.unpack_from("<I", raw, pos + (12 if cmd == 0x32 else 8))[
                        0
                    ]
                    minimum = max(minimum, (v >> 16, (v >> 8) & 255))
                if cmd in (12, 0x80000018, 0x8000001F, 0x8000001C, 0x20):
                    start = struct.unpack_from("<I", raw, pos + 8)[0]
                    text = raw[pos + start : pos + length].split(b"\0")[0].decode()
                    (rpaths if cmd == 0x8000001C else deps).append(text)
                pos += length
            result[CPUS[cpu]] = (minimum, deps, rpaths)
        return result


def audit(bundle, arch):
    code = []
    metadata = {}
    minimum = (12, 0)
    for p in sorted(bundle.rglob("*")):
        if p.is_symlink():
            dest = p.resolve()
            if not dest.is_relative_to(bundle.resolve()) or not dest.exists():
                raise ValueError(
                    f"Broken or external bundle link: {p.relative_to(bundle)}"
                )
            continue
        if not p.is_file():
            continue
        info = commands(p)
        if not info:
            continue
        if arch not in info:
            raise ValueError(
                f"Wrong architecture for {p.relative_to(bundle)}: {list(info)}"
            )
        v, deps, paths = info[arch]
        metadata[p] = info[arch]
        minimum = max(minimum, v)
        for lib in deps:
            if lib.startswith("/") and not lib.startswith(
                ("/usr/lib/", "/System/Library/")
            ):
                raise ValueError(
                    f"{p.relative_to(bundle)} depends on an external installation: {lib}"
                )
        code.append(p)
    python = bundle / "Contents/Frameworks/PythonRuntime/bin/python3.15"
    concat = bundle / "Contents/Helpers/Concat.app/Contents/MacOS/concat"
    for path, (_, deps, runpaths) in metadata.items():
        if path.is_relative_to(concat.parents[2]):
            executable = concat
        elif path.parent.name in {"MacOS", "FFmpeg"}:
            executable = path
        else:
            executable = python
        inherited = metadata.get(executable, (None, [], []))[2]

        def expand(value, owner):
            return Path(
                value.replace("@loader_path", str(owner.parent)).replace(
                    "@executable_path", str(executable.parent)
                )
            ).resolve()

        roots = [expand(v, path) for v in runpaths] + [
            expand(v, executable) for v in inherited
        ]
        for dylib in deps:
            if dylib.startswith(("/usr/lib/", "/System/Library/")):
                continue
            candidates = (
                [root / dylib.removeprefix("@rpath/") for root in roots]
                if dylib.startswith("@rpath/")
                else [expand(dylib, path)]
            )
            if not any(
                candidate.resolve().is_relative_to(bundle.resolve())
                and candidate.is_file()
                for candidate in candidates
            ):
                raise ValueError(
                    f"Missing bundled library for {path.relative_to(bundle)}: {dylib}"
                )
    return code, ".".join(map(str, minimum))
