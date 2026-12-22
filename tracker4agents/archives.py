"""Reading one member of a ZIP archive without trusting what the archive says about itself.

`ZipFile.read` unpacks a member in full and only then cuts it to the size the archive declares, so a small file can
fill the memory. `read_member` unpacks at most the declared size, which the callers have already checked against their
own limits, and refuses the compression methods it cannot stop half way. Every refusal is a `zipfile.BadZipFile`.
"""
from __future__ import annotations

import zipfile
import zlib


def read_member(archive: zipfile.ZipFile, member: zipfile.ZipInfo) -> bytes:
    if member.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
        raise zipfile.BadZipFile(f"{member.filename}: only stored and deflated members are read.")
    try:
        with archive.open(member) as stream:
            data = stream.read(member.file_size + 1)   # a bounded read unpacks no more than it returns
    except (zlib.error, EOFError) as exc:
        raise zipfile.BadZipFile(f"{member.filename}: {exc}") from exc
    if len(data) != member.file_size:
        raise zipfile.BadZipFile(f"{member.filename}: its size differs from what the archive declares.")
    return data
