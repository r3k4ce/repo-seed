import ast
import errno
import os
import stat
from pathlib import Path
from types import SimpleNamespace

import pytest

from reposeed import _paths, metadata, render


def test_unsafe_path_error_is_unified_across_modules() -> None:
    assert render.UnsafePathError is _paths.UnsafePathError
    assert metadata.UnsafePathError is _paths.UnsafePathError
    assert render.UnsafePathError is metadata.UnsafePathError
    assert issubclass(_paths.UnsafePathError, OSError)


def test_paths_module_has_no_internal_reposeed_imports() -> None:
    source = Path(_paths.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith("reposeed")
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0
            assert node.module is None or not node.module.startswith("reposeed")


def test_open_nofollow_maps_eloop_to_unsafe_path_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    target = tmp_path / "file.txt"

    def fake_open(path: object, flags: int, mode: int = 0o666) -> int:
        raise OSError(errno.ELOOP, "Too many levels of symbolic links")

    monkeypatch.setattr(_paths.os, "open", fake_open)
    monkeypatch.setattr(_paths, "_ELOOP", errno.ELOOP)

    with pytest.raises(_paths.UnsafePathError, match="Refusing to follow symlink"):
        _paths.open_nofollow(target, os.O_RDONLY)

    with pytest.raises(_paths.UnsafePathError, match="custom message"):
        _paths.open_nofollow(target, os.O_RDONLY, error_message="custom message")


def test_open_nofollow_reraises_non_eloop_and_when_eloop_unavailable(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    target = tmp_path / "file.txt"

    def fake_open_eacces(path: object, flags: int, mode: int = 0o666) -> int:
        raise OSError(errno.EACCES, "Permission denied")

    monkeypatch.setattr(_paths.os, "open", fake_open_eacces)
    with pytest.raises(OSError, match="Permission denied") as info:
        _paths.open_nofollow(target, os.O_RDONLY)
    assert not isinstance(info.value, _paths.UnsafePathError)

    def fake_open_eloop(path: object, flags: int, mode: int = 0o666) -> int:
        raise OSError(errno.ELOOP, "Too many levels of symbolic links")

    monkeypatch.setattr(_paths.os, "open", fake_open_eloop)
    monkeypatch.setattr(_paths, "_ELOOP", None)
    with pytest.raises(OSError, match="symbolic links") as info_no_eloop:
        _paths.open_nofollow(target, os.O_RDONLY)
    assert not isinstance(info_no_eloop.value, _paths.UnsafePathError)


def test_read_and_write_bytes_nofollow_close_fd_when_fdopen_fails(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    target = tmp_path / "file.txt"
    closed: list[int] = []

    monkeypatch.setattr(_paths, "open_nofollow", lambda path, flags, mode=0o666: 42)
    monkeypatch.setattr(_paths.os, "close", closed.append)

    def boom_fdopen(fd: int, mode: str) -> object:
        raise KeyboardInterrupt("interrupted")

    monkeypatch.setattr(_paths.os, "fdopen", boom_fdopen)

    with pytest.raises(KeyboardInterrupt):
        _paths.read_bytes_nofollow(target)
    with pytest.raises(KeyboardInterrupt):
        _paths.write_bytes_nofollow(target, b"hello")

    assert closed == [42, 42]


def test_read_contained_bytes_closes_fd_on_fdopen_base_exception(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    root = tmp_path.resolve()
    target = root / "data.txt"
    target.write_bytes(b"ok")
    closed: list[int] = []

    monkeypatch.setattr(
        _paths, "open_nofollow", lambda path, flags, mode=0o666, *, error_message=None: 77
    )
    monkeypatch.setattr(_paths.os, "fstat", lambda fd: SimpleNamespace(st_mode=stat.S_IFREG))
    monkeypatch.setattr(_paths.os, "close", closed.append)

    def boom_fdopen(fd: int, mode: str) -> object:
        raise KeyboardInterrupt("interrupted")

    monkeypatch.setattr(_paths.os, "fdopen", boom_fdopen)

    with pytest.raises(KeyboardInterrupt):
        metadata.read_contained_bytes(root, "data.txt")

    assert closed == [77]


def test_read_contained_bytes_closes_fd_for_non_regular_file_and_fstat_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    root = tmp_path.resolve()
    target = root / "data.txt"
    target.write_bytes(b"ok")
    closed: list[int] = []

    monkeypatch.setattr(
        _paths, "open_nofollow", lambda path, flags, mode=0o666, *, error_message=None: 88
    )
    monkeypatch.setattr(_paths.os, "close", closed.append)
    monkeypatch.setattr(_paths.os, "fstat", lambda fd: SimpleNamespace(st_mode=stat.S_IFIFO))

    assert metadata.read_contained_bytes(root, "data.txt") is None
    assert closed == [88]

    def boom_fstat(fd: int) -> object:
        raise KeyboardInterrupt("interrupted")

    monkeypatch.setattr(_paths.os, "fstat", boom_fstat)
    with pytest.raises(KeyboardInterrupt):
        metadata.read_contained_bytes(root, "data.txt")

    assert closed == [88, 88]


def test_read_contained_bytes_eloop_preserves_symlink_message(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    root = tmp_path.resolve()
    target = root / "config.json"
    target.write_text("{}", encoding="utf-8")

    def fake_open(path: object, flags: int, mode: int = 0o666) -> int:
        raise OSError(errno.ELOOP, "Too many levels of symbolic links")

    monkeypatch.setattr(_paths.os, "open", fake_open)
    monkeypatch.setattr(_paths, "_ELOOP", errno.ELOOP)

    with pytest.raises(
        metadata.UnsafePathError, match=r"Refusing to follow symlink 'config\.json'"
    ):
        metadata.read_contained_bytes(root, "config.json")


@pytest.mark.parametrize("bad_path", ["", "/etc/passwd", "../secret.txt", "a/../b"])
def test_validate_contained_path_rejects_invalid_relative_paths(
    tmp_path: Path, bad_path: str
) -> None:
    with pytest.raises(_paths.UnsafePathError, match="outside repository root"):
        _paths.validate_contained_path(tmp_path.resolve(), bad_path)


@pytest.mark.parametrize("bad_rel", ["", "/", "/abs/path", ".", "..", "a/../b"])
def test_resolve_safe_relative_rejects_invalid_paths(tmp_path: Path, bad_rel: str) -> None:
    assert _paths.resolve_safe_relative(tmp_path, bad_rel) is None
