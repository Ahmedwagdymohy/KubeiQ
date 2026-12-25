"""Unpack an uploaded file for the manifest scan. Uploads are hostile input.

Nothing is trusted: not the name, the declared sizes, the number of entries nor the type of an
entry. Only plain files with a wanted extension are written, one by one, by KubeiQ's own code
(never ``extractall``). An archive that tries to write outside its folder is refused as a whole;
links and special files are left out and counted.
"""

import gzip
import io
import re
import tarfile
import zipfile
from collections.abc import Iterator
from pathlib import Path
from typing import IO

from pydantic import BaseModel, Field

MAX_UPLOAD = 5 * 1024 * 1024
MAX_FILE = 1024 * 1024
MAX_TOTAL = 20 * 1024 * 1024  # what is written
MAX_UNPACKED = 60 * 1024 * 1024  # what is read, with everything that is left out
MAX_FILES = 1000
MAX_ENTRIES = 10_000
MAX_PATH = 240
MAX_DEPTH = 20
_CHUNK = 64 * 1024

WANTED = {".yaml", ".yml", ".json", ".tf", ".tfvars", ".tpl"}
# Helm reads these too; they decide how a chart is rendered.
_WANTED_NAMES = {"NOTES.txt", ".helmignore", "Chart.lock"}
_NOISE = {".git", "__MACOSX", "node_modules"}
_NESTED = {".tgz", ".gz", ".zip", ".tar"}
_SEGMENT = re.compile(r"^[^\x00-\x1f\x7f/\\:]{1,200}$")


class UploadError(ValueError):
    """The upload is refused; the message is for the person who sent it."""


class Unpacked(BaseModel):
    files: list[str] = Field(default_factory=list)  # paths inside the folder, as written
    links: int = 0
    archives: int = 0  # archives inside the archive, which are not opened
    large: list[str] = Field(default_factory=list)


def safe_path(name: str) -> tuple[str, ...]:
    """The parts of an entry's path. Refuses what does not stay inside the folder."""
    if "\\" in name or name.startswith("/") or "\x00" in name or re.match(r"^[A-Za-z]:", name):
        raise UploadError("The archive holds a path that leaves its folder")
    parts = tuple(p for p in name.split("/") if p not in ("", "."))
    if ".." in parts:
        raise UploadError("The archive holds a path that leaves its folder")
    if len(name) > MAX_PATH or len(parts) > MAX_DEPTH:
        raise UploadError("The archive holds a path that is too long")
    if not all(_SEGMENT.match(p) for p in parts):
        raise UploadError("The archive holds a file name with characters that are not allowed")
    return parts


class _Writer:
    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.result = Unpacked()
        self.unpacked = 0
        self.written = 0
        self.seen: set[str] = set()

    def wants(self, parts: tuple[str, ...]) -> bool:
        if not parts:
            return False
        name = parts[-1]
        if _NOISE & set(parts) or name.startswith("._"):
            return False
        if Path(name).suffix.lower() in _NESTED:
            self.result.archives += 1
            return False
        return Path(name).suffix.lower() in WANTED or name in _WANTED_NAMES

    def write(self, parts: tuple[str, ...], data: IO[bytes]) -> None:
        path = "/".join(parts)
        # The same name in another case would be one file on some disks.
        if path.lower() in self.seen:
            raise UploadError(f"The archive holds {path} twice")
        self.seen.add(path.lower())
        content = data.read(MAX_FILE + 1)  # never what the archive says its size is
        self.unpacked += len(content)
        if self.unpacked > MAX_UNPACKED:  # many files that are each too large
            raise UploadError("The archive unpacks to far more than its size. It was refused")
        if len(content) > MAX_FILE:
            self.result.large.append(path)
            return
        self.written += len(content)
        if self.written > MAX_TOTAL:
            raise UploadError(f"The files are larger than {MAX_TOTAL // 1024 // 1024} MB together")
        if len(self.result.files) >= MAX_FILES:
            raise UploadError(f"The archive holds more than {MAX_FILES} files to check")
        target = self.folder.joinpath(*parts)
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            with open(target, "xb") as file:  # never over something that is there
                file.write(content)
        except OSError as exc:
            raise UploadError(f"The archive uses {path} as a file and as a folder") from exc
        self.result.files.append(path)


class _Limited(io.RawIOBase):
    """A decompressed stream that ends the upload when it grows too large (a gzip bomb), also in
    the parts that are skipped."""

    def __init__(self, source: IO[bytes]) -> None:
        self.source = source
        self.total = 0

    def readable(self) -> bool:
        return True

    def readinto(self, buffer: memoryview) -> int:  # type: ignore[override]
        data = self.source.read(min(len(buffer), _CHUNK))
        self.total += len(data)
        if self.total > MAX_UNPACKED:
            raise UploadError("The archive unpacks to far more than its size. It was refused")
        buffer[: len(data)] = data
        return len(data)


def _tar(data: bytes, compressed: bool, writer: _Writer) -> None:
    raw: IO[bytes] = io.BytesIO(data)
    stream = _Limited(gzip.GzipFile(fileobj=raw) if compressed else raw)  # type: ignore[arg-type]
    # "r|": strictly forward, so nothing in the archive can send the reader back.
    with tarfile.open(fileobj=io.BufferedReader(stream, _CHUNK), mode="r|") as tar:
        for count, member in enumerate(tar):
            if count >= MAX_ENTRIES:
                raise UploadError("The archive holds too many entries")
            if member.isdir():
                continue
            parts = safe_path(member.name)
            if not member.isreg() or member.issparse():
                writer.result.links += 1  # links, devices, pipes
                continue
            if writer.wants(parts) and (file := tar.extractfile(member)) is not None:
                writer.write(parts, file)


def _zip_entries(archive: zipfile.ZipFile) -> Iterator[tuple[zipfile.ZipInfo, tuple[str, ...]]]:
    entries = archive.infolist()
    if len(entries) > MAX_ENTRIES:
        raise UploadError("The archive holds too many entries")
    for info in entries:
        if not info.is_dir():
            yield info, safe_path(info.filename)


def _zip(data: bytes, writer: _Writer) -> None:
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        for info, parts in _zip_entries(archive):
            if info.flag_bits & 0x1:
                raise UploadError("The archive is encrypted")
            if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                # The others take as much memory as the entry asks for.
                raise UploadError("The archive uses a compression KubeiQ does not read")
            kind = (info.external_attr >> 16) & 0o170000  # set by Unix tools
            if kind not in (0, 0o100000):
                writer.result.links += 1
                continue
            if writer.wants(parts):
                # Only as much as is wanted is decompressed, whatever the entry claims.
                with archive.open(info) as file:
                    writer.write(parts, file)


def unpack(name: str, data: bytes, folder: Path) -> Unpacked:
    """One file, or an archive (.zip, .tar, .tar.gz, .tgz), into an empty folder."""
    if len(data) > MAX_UPLOAD:
        raise UploadError(f"The most is {MAX_UPLOAD // 1024 // 1024} MB")
    writer = _Writer(folder)
    lower = name.lower()
    try:
        if data[:4] in (b"PK\x03\x04", b"PK\x05\x06"):
            _zip(data, writer)
        elif data[:2] == b"\x1f\x8b":
            _tar(data, True, writer)
        elif lower.endswith(".tar"):
            _tar(data, False, writer)
        elif Path(lower).suffix in WANTED:
            leaf = re.sub(r"[^A-Za-z0-9._-]", "_", name.rsplit("/", 1)[-1])[-100:].lstrip(".")
            if Path(leaf.lower()).suffix not in WANTED:
                leaf = f"file{Path(lower).suffix}"
            writer.write((leaf,), io.BytesIO(data))
        else:
            raise UploadError("Upload a YAML, JSON or Terraform file, or a .zip, .tar.gz or .tgz")
    except UploadError:
        raise
    except Exception as exc:  # whatever a damaged or crooked archive makes a parser raise
        raise UploadError("The archive is damaged or not of a kind KubeiQ reads") from exc
    if not writer.result.files and not writer.result.large:
        raise UploadError("There are no YAML, JSON or Terraform files in it")
    return writer.result
