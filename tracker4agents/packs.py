"""Free sample packs ChipLoom can build a bank from: where they come from, their licence, and fetching them.

ChipLoom ships no pack. `PACKS` pins two archives whose licence was read on their own pages (CC0, the public domain
dedication): official address, exact size and SHA-256. `fetch` downloads one only when its caller asks, over HTTPS,
and keeps it only if size and digest match; `find` returns the archives already there. They live under the ChipLoom
home (`packs/`), so a bank can be built again without the network. Nothing else in ChipLoom downloads anything.

`members(path, ...)` reads an archive in memory (nothing is unpacked on disk, nothing in it is run).
"""
from __future__ import annotations

import hashlib
import http.client
import os
from pathlib import Path
import urllib.error
import urllib.request
import zipfile

from . import project
from .archives import read_member
from .model import ValidationError

PACKS = [
    {"id": "akwf", "title": "Adventure Kid Waveforms", "author": "Kristoffer Ekstrand (Adventure Kid)",
     "file": "AKWF.zip", "url": "https://www.adventurekid.se/AKRTfiles/AKWF/AKWF.zip", "bytes": 6_007_440,
     "sha256": "edd4afd71449980a2141b9756c1069d9cc4ebfed1e88f2cbbdc111d494f2d872", "licence": "CC0 1.0",
     "page": "https://github.com/KristofferKarlAxelEkstrand/AKWF-FREE"},
    {"id": "freepats-synth-percussion", "title": "FreePats Synthesizer Percussion", "author": "Roberto (FreePats)",
     "file": "SynthesizerPercussion-20220718.zip",
     "url": "https://github.com/freepats/synthesizer-percussion/releases/download/v1.0.0/SynthesizerPercussion-20220718.zip",
     "bytes": 1_663_420, "sha256": "07d58651820247ba2b57d0e3cac0b1e0734a9773d92c3bcddc48bbb9f3fcdeb8",
     "licence": "CC0 1.0", "page": "https://github.com/freepats/synthesizer-percussion"},
]
LICENCE_URL = "https://creativecommons.org/publicdomain/zero/1.0/"
MAX_MEMBER = 4 * 1024 * 1024   # bytes of one unpacked file


def default_folder() -> Path:
    from .live import live_home
    return (live_home() / "packs").resolve()


def total_bytes() -> int:
    return sum(pack["bytes"] for pack in PACKS)


def _matches(pack: dict, data: bytes) -> bool:
    return len(data) == pack["bytes"] and hashlib.sha256(data).hexdigest() == pack["sha256"]


def find(folder: Path | None = None) -> dict[str, Path]:
    """The archives of `PACKS` in the folder, by pack id. A file with the right name and other bytes is refused."""
    folder = Path(folder) if folder is not None else default_folder()
    found = {}
    for pack in PACKS:
        path = folder / pack["file"]
        if not path.is_file():
            continue
        if path.stat().st_size != pack["bytes"] or not _matches(pack, path.read_bytes()):
            raise ValidationError(f"{path} is not the archive ChipLoom knows (size or SHA-256 differs): move it away "
                                  "and download it again.", "PACK_DIGEST")
        found[pack["id"]] = path
    return found


def missing(folder: Path | None = None) -> list[dict]:
    found = find(folder)
    return [pack for pack in PACKS if pack["id"] not in found]


def fetch(pack: dict, folder: Path | None = None, timeout: float = 60) -> Path:
    """Download one pack from its official address into the folder, kept only if its size and digest match."""
    folder = Path(folder) if folder is not None else default_folder()
    request = urllib.request.Request(pack["url"], headers={"User-Agent": "ChipLoom"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:   # noqa: S310 - a pinned https address
            if not response.geturl().startswith("https://"):
                raise ValidationError(f"{pack['url']} leads to an address without HTTPS.", "PACK_DOWNLOAD")
            data = response.read(pack["bytes"] + 1)
    except (urllib.error.URLError, http.client.HTTPException, OSError) as exc:
        raise ValidationError(f"Cannot download {pack['file']} from {pack['url']}: {exc}", "PACK_DOWNLOAD") from exc
    if not _matches(pack, data):
        raise ValidationError(f"{pack['url']} no longer gives the archive ChipLoom knows (size or SHA-256 differs); "
                              "nothing was kept.", "PACK_DIGEST")
    folder.mkdir(parents=True, exist_ok=True)
    project.atomic_bytes(folder / pack["file"], data)
    return folder / pack["file"]


def require(folder: Path | None = None, download: bool = False) -> dict[str, Path]:
    """Every archive of `PACKS`; the missing ones are downloaded only with `download`, else the error names them."""
    absent = missing(folder)
    if absent and not download:
        listed = "; ".join(f"{pack['file']} ({pack['bytes'] / 1e6:.1f} MB, {pack['licence']}) from {pack['url']}"
                           for pack in absent)
        raise ValidationError(f"These free archives are not in {folder or default_folder()}: {listed}. Once the owner "
                              "agrees, download them with --download, or put them there by hand.", "PACK_MISSING")
    for pack in absent:
        fetch(pack, folder)
    return find(folder)


def members(path: Path, names: list[str]) -> dict[str, bytes]:
    """The named files of an archive, read in memory."""
    result = {}
    try:
        with zipfile.ZipFile(path) as archive:
            for name in names:
                member = archive.getinfo(name)
                if member.file_size > MAX_MEMBER:
                    raise ValidationError(f"{name} is too large in {os.path.basename(path)}.", "PACK_CONTENT")
                result[name] = read_member(archive, member)
    except (zipfile.BadZipFile, KeyError, OSError) as exc:
        raise ValidationError(f"Cannot read {os.path.basename(path)}: {exc}", "PACK_CONTENT") from exc
    return result


__all__ = ["LICENCE_URL", "PACKS", "default_folder", "fetch", "find", "members", "missing", "require", "total_bytes"]
