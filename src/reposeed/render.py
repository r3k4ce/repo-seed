"""Template rendering and normalized file writing."""

import errno
import os
import re
from collections.abc import Mapping
from importlib.resources import files
from pathlib import Path

_TOKEN = re.compile(r"__[A-Z][A-Z0-9_]*__")
_SPACE = " \t\n\v\f\r"
_O_NOFOLLOW: int = getattr(os, "O_NOFOLLOW", 0)
_O_BINARY: int = getattr(os, "O_BINARY", 0)
_ELOOP: int | None = getattr(errno, "ELOOP", None)


class TemplateError(ValueError):
    """Raised when a template still has an unreplaced ``__TOKEN__`` after rendering."""


class UnsafePathError(OSError):
    """Raised when a target path is a symlink or escapes the scaffold root."""


def read_template(name: str) -> str:
    """Return the text of a bundled template, e.g. ``scripts/base/check.py``."""
    resource = files("reposeed") / "templates"
    for part in name.split("/"):
        resource = resource / part
    return resource.read_text(encoding="utf-8")


def render(text: str, context: Mapping[str, str], *, source: str) -> str:
    """Replace every ``__KEY__`` found in ``context``; any other token is an error."""
    unknown: list[str] = []

    def substitute(match: re.Match[str]) -> str:
        token = match.group(0)
        key = token[2:-2]
        if key in context:
            return context[key]
        if token not in unknown:
            unknown.append(token)
        return token

    rendered = _TOKEN.sub(substitute, text)
    if unknown:
        raise TemplateError(f"Unreplaced placeholder in {source}: {', '.join(unknown)}")
    return rendered


def normalize_lf(text: str) -> str:
    """Normalize CRLF and CR line endings to LF."""
    return text.replace("\r\n", "\n").replace("\r", "\n")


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

    current = abs_root
    for part in abs_path.relative_to(abs_root).parts:
        current = current / part
        if current.is_symlink():
            raise UnsafePathError(f"Refusing to write through symlink: {current}")

    resolved_root = root.resolve()
    resolved_path = path.resolve()
    if not resolved_path.is_relative_to(resolved_root) or resolved_path == resolved_root:
        raise UnsafePathError(f"Refusing to write outside target root {root}: {path}")


def _open_nofollow(path: Path, flags: int, mode: int = 0o666) -> int:
    try:
        return os.open(path, flags | _O_NOFOLLOW | _O_BINARY, mode)
    except OSError as exc:
        if _ELOOP is not None and exc.errno == _ELOOP:
            raise UnsafePathError(f"Refusing to follow symlink: {path}") from exc
        raise


def read_bytes_nofollow(path: Path) -> bytes:
    """Read ``path`` without following a final symlink component."""
    fd = _open_nofollow(path, os.O_RDONLY)
    try:
        stream = os.fdopen(fd, "rb")
    except BaseException:
        os.close(fd)
        raise
    with stream:
        return stream.read()


def _write_bytes_nofollow(path: Path, data: bytes) -> None:
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
    fd = _open_nofollow(path, flags)
    try:
        stream = os.fdopen(fd, "wb")
    except BaseException:
        os.close(fd)
        raise
    with stream:
        stream.write(data)


def _store(path: Path, text: str, *, root: Path | None = None) -> None:
    validate_target_path(path, root)
    path.parent.mkdir(parents=True, exist_ok=True)
    _write_bytes_nofollow(path, (text.rstrip("\n") + "\n").encode("utf-8"))


def write_file(path: Path, text: str, *, root: Path | None = None) -> None:
    """Write ``text`` as UTF-8 with LF endings and exactly one trailing newline."""
    _store(path, normalize_lf(text), root=root)


def append_file(path: Path, text: str, *, root: Path | None = None) -> None:
    """Append ``text`` to ``path``, one newline after the existing content.

    This matches what the old Bash scaffolder's ``add_text_file`` wrote.
    """
    validate_target_path(path, root)
    addition = normalize_lf(text).lstrip("\n")
    if not path.is_file():
        write_file(path, addition, root=root)
        return
    # Bash `$(<file)` drops every trailing newline of the existing content.
    existing = normalize_lf(read_bytes_nofollow(path).decode("utf-8")).rstrip("\n")
    if not existing.strip(_SPACE):
        _store(path, addition, root=root)
        return
    _store(path, existing + "\n" + addition, root=root)
