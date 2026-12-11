"""Canonical metadata for redistributable source archives."""

import gzip
import os
import tarfile


def release_epoch():
    epoch = int(os.environ.get("SOURCE_DATE_EPOCH", "1767225600"))  # January 1, 2026
    if not 0 <= epoch <= 0xFFFFFFFF:
        raise ValueError("SOURCE_DATE_EPOCH must fit a gzip timestamp.")
    return epoch


def tar_entry(name, size, epoch, kind=tarfile.REGTYPE, *, mode=0o644, link=""):
    info = tarfile.TarInfo(name)
    info.type, info.size, info.mtime, info.mode = kind, size, epoch, mode
    info.uid = info.gid = 0
    info.uname = info.gname = ""
    info.linkname = link
    return info


def add_file(out, path, name, epoch):
    with path.open("rb") as contents:
        out.addfile(tar_entry(name, path.stat().st_size, epoch), contents)


def normalize_source_archive(path, target, epoch):
    # Keep the upstream file bytes and executable bits. Strip ownership, local
    # timestamps, gzip filename and arbitrary extended header attributes.
    with (
        tarfile.open(path, "r|*") as src,
        target.open("wb") as raw,
        gzip.GzipFile(
            filename="", mode="wb", fileobj=raw, mtime=epoch, compresslevel=6
        ) as compressed,
        tarfile.open(fileobj=compressed, mode="w|") as out,
    ):
        for member in src:
            if not (
                member.isfile() or member.isdir() or member.issym() or member.islnk()
            ):
                raise ValueError(f"Unsupported source member: {member.name}")
            mode = 0o755 if member.isdir() or member.mode & 0o111 else 0o644
            if member.issym():
                mode = 0o777
            info = tar_entry(
                member.name,
                member.size if member.isfile() else 0,
                epoch,
                member.type,
                mode=mode,
                link=member.linkname,
            )
            if member.isfile():
                with src.extractfile(member) as contents:
                    out.addfile(info, contents)
            else:
                out.addfile(info)
