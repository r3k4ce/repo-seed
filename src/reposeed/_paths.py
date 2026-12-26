"""Shared path containment, symlink validation, and ``O_NOFOLLOW`` file I/O guards."""

import errno
import os
import stat
from collections.abc import Sequence
from pathlib import Path, PurePosixPath

_O_NOFOLLOW: int = getattr(os, "O_NOFOLLOW", 0)
_O_BINARY: int = getattr(os, "O_BINARY", 0)
_ELOOP: int | None = getattr(errno, "ELOOP", None)


class UnsafePathError(OSError):
    """Raised when a path traverses a symlink or escapes its containment root."""


def _find_symlink_component(
    root: Path,
    parts: Sequence[str],
    *,
    include_leaf: bool = True,
    fail_closed: bool = False,
) -> Path | None:
    """Return the first symlink component strictly below ``root``, or ``None``.

    When ``include_leaf`` is ``False``, only ancestor components (``parts[:-1]``)
    are checked, allowing a direct leaf symlink.
    When ``fail_closed`` is ``True``, any ``OSError`` while probing a component
    causes that component to be returned as unsafe.
    """
    checked = parts if include_leaf else parts[:-1]
    current = root
    for part in checked:
        current = current / part
        try:
            if current.is_symlink():
                return current
        except OSError:
            if fail_closed:
                return current
            raise
    return None


def validate_target_path(path: Path, root: Path | None) -> None:
    """Reject symlinks along ``path`` and ensure ``path`` stays inside ``root``."""
    if root is None:
        if path.is_symlink():
            raise UnsafePathError(f"Refusing to write to symlink: {path}")
        return

    abs_root = Path(os.path.abspath(root))
    abs_path = Path(os.path.abspath(path))
    if not abs_path.is_relative_to(abs_root) or abs_path == abs_root:
        raise UnsafePathError(f"Refusing to write outside target root {root}: {path}")

    symlink = _find_symlink_component(
        abs_root, abs_path.relative_to(abs_root).parts, include_leaf=True
    )
    if symlink is not None:
        raise UnsafePathError(f"Refusing to write through symlink: {symlink}")

    resolved_root = root.resolve()
    resolved_path = path.resolve()
    if not resolved_path.is_relative_to(resolved_root) or resolved_path == resolved_root:
        raise UnsafePathError(f"Refusing to write outside target root {root}: {path}")


def validate_contained_path(root_real: Path, rel_path: str | Path) -> Path | None:
    """Validate ``rel_path`` under ``root_real``, rejecting symlinks and escapes.

    Returns the resolved regular file path, or ``None`` if the target does not exist
    or is not a regular file.
    """
    rel = Path(rel_path)
    if rel.is_absolute() or not rel.parts or ".." in rel.parts:
        raise UnsafePathError(f"Refusing to read path outside repository root: {rel_path}")

    if _find_symlink_component(root_real, rel.parts, include_leaf=True) is not None:
        raise UnsafePathError(f"Refusing to follow symlink '{rel_path}'.")

    candidate = root_real.joinpath(*rel.parts)
    if not candidate.is_file():
        return None

    try:
        resolved = candidate.resolve(strict=True)
    except FileNotFoundError:
        return None

    if not resolved.is_relative_to(root_real):
        raise UnsafePathError(f"Refusing to read path outside repository root: {rel_path}")
    return resolved


def resolve_safe_relative(root: Path, rel: str) -> Path | None:
    """Return ``root / rel`` if ``rel`` stays inside ``root`` without symlink ancestors.

    Allows a direct leaf symlink so rollback can unlink symlinks it created, while
    rejecting absolute paths, ``..``/``.`` segments, any symlink ancestor strictly
    below ``root``, and parents that resolve outside ``root``.
    """
    posix = PurePosixPath(rel)
    if (
        posix.is_absolute()
        or not posix.parts
        or any(part in ("", ".", "..") for part in posix.parts)
    ):
        return None
    candidate = root.joinpath(*posix.parts)
    try:
        candidate.relative_to(root)
        resolved_root = root.resolve()
    except (OSError, ValueError):
        return None
    if _find_symlink_component(root, posix.parts, include_leaf=False, fail_closed=True) is not None:
        return None
    try:
        candidate.parent.resolve().relative_to(resolved_root)
    except (OSError, ValueError):
        return None
    return candidate


def open_nofollow(
    path: Path,
    flags: int,
    mode: int = 0o666,
    *,
    error_message: str | None = None,
) -> int:
    """Open ``path`` with ``O_NOFOLLOW | O_BINARY``, mapping ``ELOOP`` to ``UnsafePathError``."""
    try:
        return os.open(path, flags | _O_NOFOLLOW | _O_BINARY, mode)
    except OSError as exc:
        if _ELOOP is not None and exc.errno == _ELOOP:
            message = error_message or f"Refusing to follow symlink: {path}"
            raise UnsafePathError(message) from exc
        raise


def read_bytes_nofollow(path: Path) -> bytes:
    """Read raw bytes from ``path`` without following a leaf symlink."""
    fd = open_nofollow(path, os.O_RDONLY)
    try:
        stream = os.fdopen(fd, "rb")
    except BaseException:
        os.close(fd)
        raise
    with stream:
        return stream.read()


def write_bytes_nofollow(path: Path, data: bytes) -> None:
    """Write ``data`` to ``path`` without following a leaf symlink."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
    fd = open_nofollow(path, flags)
    try:
        stream = os.fdopen(fd, "wb")
    except BaseException:
        os.close(fd)
        raise
    with stream:
        stream.write(data)


def read_contained_bytes(root_real: Path, rel_path: str | Path) -> bytes | None:
    """Read raw bytes of ``rel_path`` under ``root_real`` without following symlinks.

    Returns ``None`` if the path does not exist or is not a regular file.
    Raises ``UnsafePathError`` if any relative path component is a symlink or if
    the resolved path escapes ``root_real``.
    """
    resolved = validate_contained_path(root_real, rel_path)
    if resolved is None:
        return None

    fd = open_nofollow(
        resolved,
        os.O_RDONLY,
        error_message=f"Refusing to follow symlink '{rel_path}'.",
    )
    try:
        is_reg = stat.S_ISREG(os.fstat(fd).st_mode)
    except BaseException:
        os.close(fd)
        raise
    if not is_reg:
        os.close(fd)
        return None
    try:
        stream = os.fdopen(fd, "rb")
    except BaseException:
        os.close(fd)
        raise
    with stream:
        return stream.read()
