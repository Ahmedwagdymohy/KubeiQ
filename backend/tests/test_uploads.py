"""Unpacking uploads for the manifest check: whatever the archive tries, it stays in its folder."""

import gzip
import io
import tarfile
import zipfile
from pathlib import Path

import pytest

from kubeiq.products.security import uploads
from kubeiq.products.security.uploads import UploadError, unpack

POD = b"kind: Pod\n"


def _tar(*entries: tuple[str, bytes | tarfile.TarInfo], compress: bool = True) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz" if compress else "w") as tar:
        for name, content in entries:
            if isinstance(content, tarfile.TarInfo):
                tar.addfile(content)
                continue
            info = tarfile.TarInfo(name)
            info.size = len(content)
            tar.addfile(info, io.BytesIO(content))
    return buffer.getvalue()


def _zip(*entries: tuple[str, bytes], method: int = zipfile.ZIP_DEFLATED) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", method) as archive:
        for name, content in entries:
            archive.writestr(name, content)
    return buffer.getvalue()


def _special(name: str, kind: bytes, link: str = "") -> tuple[str, tarfile.TarInfo]:
    info = tarfile.TarInfo(name)
    info.type, info.linkname = kind, link
    return name, info


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    path = tmp_path / "files"
    path.mkdir()
    return path


def test_takes_what_the_scanners_read(folder: Path) -> None:
    data = _tar(
        ("shop/Chart.yaml", b"name: shop"),
        ("shop/templates/_helpers.tpl", b"x"),
        ("shop/README.md", b"x"),
        ("shop/run.sh", b"x"),
        ("shop/charts/redis.tgz", b"x"),
        ("__MACOSX/shop/._Chart.yaml", b"x"),
        ("shop/.git/config.yaml", b"x"),
    )
    result = unpack("shop.tgz", data, folder)
    assert result.files == ["shop/Chart.yaml", "shop/templates/_helpers.tpl"]
    assert result.archives == 1
    assert sorted(p.name for p in folder.rglob("*") if p.is_file()) == [
        "Chart.yaml",
        "_helpers.tpl",
    ]


@pytest.mark.parametrize("data", [_tar(("a.yaml", POD), compress=False), _zip(("a.yaml", POD))])
def test_plain_tar_and_zip(data: bytes, folder: Path) -> None:
    assert unpack("a.tar", data, folder).files == ["a.yaml"]
    assert (folder / "a.yaml").read_bytes() == POD


@pytest.mark.parametrize(
    "name",
    ["../evil.yaml", "a/../../evil.yaml", "/etc/evil.yaml", "a\\..\\evil.yaml", "C:evil.yaml"],
)
def test_paths_that_leave_the_folder(name: str, folder: Path) -> None:
    for data in (_tar((name, POD)), _zip((name, POD))):
        with pytest.raises(UploadError, match="leaves its folder"):
            unpack("x.zip", data, folder)
    assert list(folder.iterdir()) == []
    assert not list(folder.parent.rglob("evil.yaml"))


def test_links_and_devices_are_left_out(folder: Path) -> None:
    data = _tar(
        _special("secret.yaml", tarfile.SYMTYPE, "/etc/passwd"),
        _special("hard.yaml", tarfile.LNKTYPE, "../../db"),
        _special("pipe.yaml", tarfile.FIFOTYPE),
        _special("dev.yaml", tarfile.CHRTYPE),
        ("ok.yaml", POD),
    )
    result = unpack("x.tgz", data, folder)
    assert (result.files, result.links) == (["ok.yaml"], 4)
    assert [p.name for p in folder.iterdir()] == ["ok.yaml"]


def test_a_link_cannot_redirect_a_later_file(folder: Path) -> None:
    data = _tar(_special("dir", tarfile.SYMTYPE, ".."), ("dir/evil.yaml", POD))
    unpack("x.tgz", data, folder)
    assert (folder / "dir" / "evil.yaml").is_file() and not (folder / "dir").is_symlink()
    assert not (folder.parent / "evil.yaml").exists()


def test_a_link_in_a_zip_is_left_out(folder: Path) -> None:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        info = zipfile.ZipInfo("link.yaml")
        info.external_attr = 0o120777 << 16
        archive.writestr(info, "/etc/passwd")
        archive.writestr("ok.yaml", POD)
    result = unpack("x.zip", buffer.getvalue(), folder)
    assert (result.files, result.links) == (["ok.yaml"], 1)


def test_bombs(folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Large in a file nobody wants: a tar has to be read through it.
    monkeypatch.setattr(uploads, "MAX_UNPACKED", 3 * 1024 * 1024)
    with pytest.raises(UploadError, match="far more than its size"):
        unpack("x.tgz", _tar(("big.bin", bytes(8 * 1024 * 1024)), ("a.yaml", POD)), folder)
    # Large in a file that is wanted: never read past the limit for one file.
    result = unpack("x.zip", _zip(("big.yaml", bytes(8 * 1024 * 1024)), ("a.yaml", POD)), folder)
    assert (result.files, result.large) == (["a.yaml"], ["big.yaml"])


def test_many_large_files_in_a_zip(folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(uploads, "MAX_UNPACKED", 3 * 1024 * 1024)
    data = _zip(*[(f"{i}.yaml", bytes(2 * 1024 * 1024)) for i in range(5)])
    with pytest.raises(UploadError, match="far more than its size"):
        unpack("x.zip", data, folder)


def test_limits_on_all_files(folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    files = [(f"{i}.yaml", bytes(1000)) for i in range(20)]
    monkeypatch.setattr(uploads, "MAX_TOTAL", 5000)
    with pytest.raises(UploadError, match="together"):
        unpack("x.zip", _zip(*files), folder)


def test_limit_on_entries(folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    files = [(f"{i}.txt", b"x") for i in range(20)]
    monkeypatch.setattr(uploads, "MAX_ENTRIES", 10)
    for data in (_zip(*files), _tar(*files)):
        with pytest.raises(UploadError, match="too many entries"):
            unpack("x", data, folder)


def test_number_of_files(folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(uploads, "MAX_FILES", 3)
    with pytest.raises(UploadError, match="more than 3 files"):
        unpack("x.zip", _zip(*[(f"{i}.yaml", POD) for i in range(4)]), folder)


@pytest.mark.parametrize("second", ["a.yaml", "A.YAML", "./a.yaml", "a.yaml/b.yaml"])
def test_one_name_twice(second: str, folder: Path) -> None:
    with pytest.raises(UploadError):
        unpack("x.tgz", _tar(("a.yaml", POD), (second, b"other")), folder)


@pytest.mark.parametrize(
    "name", ["a\nb.yaml", "a\x1b[31m.yaml", "x" * 300 + ".yaml", "a/" * 30 + "b.yaml"]
)
def test_crooked_names(name: str, folder: Path) -> None:
    with pytest.raises(UploadError):
        unpack("x.zip", _zip((name, POD)), folder)


@pytest.mark.parametrize(
    "data",
    [
        b"PK\x03\x04 not a zip",
        b"\x1f\x8b not gzip",
        gzip.compress(b"not a tar" * 200),
        _tar(("a.yaml", POD * 5000))[:-60],
        _zip(("a.yaml", POD * 5000))[:-40],
        _zip(("a.yaml", POD), method=zipfile.ZIP_LZMA),
        b"",
        _zip(),
        _zip(("a.md", b"x")),
    ],
)
def test_damaged_or_useless(data: bytes, folder: Path) -> None:
    with pytest.raises(UploadError):
        unpack("x.tgz" if data else "x.exe", data, folder)


def test_encrypted_zip(folder: Path) -> None:
    data = bytearray(_zip(("a.yaml", POD)))
    data[data.index(b"PK\x01\x02") + 8] |= 1  # the flag in the list of entries
    with pytest.raises(UploadError, match="encrypted"):
        unpack("x.zip", bytes(data), folder)


@pytest.mark.parametrize("name", ["../../a.yaml", "a b$(x).yaml", "...tf"])
def test_the_name_of_one_file_is_only_a_hint(name: str, folder: Path) -> None:
    [written] = unpack(name, POD, folder).files
    assert [p.name for p in folder.iterdir()] == [written] and not written.startswith(".")
    assert Path(written).suffix in uploads.WANTED
    assert not set(written) & set(" $()/")


def test_only_known_files(folder: Path) -> None:
    for name in ("script.sh", "yaml", "a.yaml.exe"):
        with pytest.raises(UploadError, match="Upload a YAML"):
            unpack(name, POD, folder)
    with pytest.raises(UploadError, match="5 MB"):
        unpack("a.yaml", bytes(uploads.MAX_UPLOAD + 1), folder)
