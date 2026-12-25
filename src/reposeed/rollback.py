"""In-place scaffold manifest tracking, rollback on failure, and ``--force`` cleanup."""

import contextlib
import json
import os
import stat
from collections.abc import Sequence
from pathlib import Path, PurePosixPath
from typing import cast

from reposeed.render import write_file

MARKER_NAME = ".reposeed-incomplete"


def _snapshot_paths(root: Path) -> set[str]:
    """Return relative POSIX paths of all files, symlinks and directories below ``root``."""
    found: set[str] = set()
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        base = Path(dirpath)
        for name in (*dirnames, *filenames):
            rel = (base / name).relative_to(root).as_posix()
            if rel != MARKER_NAME:
                found.add(rel)
    return found


def _has_symlink_ancestor(root: Path, parts: tuple[str, ...]) -> bool:
    """Return ``True`` if any parent segment strictly below ``root`` is a symlink or unreadable."""
    ancestor = root
    for part in parts[:-1]:
        ancestor = ancestor / part
        try:
            if ancestor.is_symlink():
                return True
        except OSError:
            return True
    return False


def _safe_relative(root: Path, rel: str) -> Path | None:
    """Resolve ``rel`` inside ``root`` if it is a safe relative path, else ``None``."""
    if not rel or rel == MARKER_NAME:
        return None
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
    if _has_symlink_ancestor(root, posix.parts):
        return None
    try:
        candidate.parent.resolve().relative_to(resolved_root)
    except (OSError, ValueError):
        return None
    return candidate


def _make_writable(path: Path) -> None:
    try:
        mode = os.lstat(path).st_mode
    except OSError:
        return
    if stat.S_ISLNK(mode):
        return
    extra = stat.S_IRWXU if stat.S_ISDIR(mode) else (stat.S_IWRITE | stat.S_IREAD)
    with contextlib.suppress(OSError):
        os.chmod(path, mode | extra)


def _remove_entry(path: Path) -> None:
    """Remove a single file, symlink or empty directory, handling read-only permissions."""
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return

    is_dir = stat.S_ISDIR(st.st_mode) and not stat.S_ISLNK(st.st_mode)
    try:
        if is_dir:
            path.rmdir()
        else:
            path.unlink()
    except FileNotFoundError:
        return
    except PermissionError:
        _make_writable(path.parent)
        _make_writable(path)
        try:
            if is_dir:
                path.rmdir()
            else:
                path.unlink()
        except FileNotFoundError:
            return


def _remove_tree(path: Path) -> None:
    """Remove a file, symlink, or directory tree recursively, handling read-only entries."""
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return

    if not stat.S_ISDIR(st.st_mode) or stat.S_ISLNK(st.st_mode):
        _remove_entry(path)
        return

    _make_writable(path)
    for dirpath, dirnames, filenames in os.walk(path, topdown=False, followlinks=False):
        base = Path(dirpath)
        _make_writable(base)
        for name in filenames:
            _remove_entry(base / name)
        for name in dirnames:
            _remove_entry(base / name)
    _remove_entry(path)


def _read_marker_entries(marker: Path) -> list[str]:
    """Read recorded relative paths from ``marker``, returning an empty list if unreadable."""
    if marker.is_symlink() or not marker.is_file():
        return []
    try:
        data: object = json.loads(marker.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(data, dict):
        return []
    created: object = cast(dict[object, object], data).get("created")
    if not isinstance(created, list):
        return []
    return [entry for entry in cast(list[object], created) if isinstance(entry, str)]


def _depth_desc_order(paths: Sequence[str]) -> list[str]:
    """Order relative POSIX paths deepest-first, breaking ties in reverse creation order."""
    indexed = list(enumerate(paths))
    indexed.sort(key=lambda item: (-len(PurePosixPath(item[1]).parts), -item[0]))
    return [rel for _, rel in indexed]


def _restore_backup(target: Path, content: bytes) -> bool:
    """Write backed-up ``content`` to ``target`` unless ``target`` is a symlink."""
    try:
        if target.is_symlink():
            return False
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            _make_writable(target)
        target.write_bytes(content)
    except OSError:
        return False
    return True


def cleanup_incomplete(root: Path, fresh_paths: Sequence[str]) -> None:
    """Clean up leftover marker entries and ``fresh_paths`` for ``--force`` recovery."""
    marker = root / MARKER_NAME
    recorded = _read_marker_entries(marker)
    for rel in _depth_desc_order(recorded):
        target = _safe_relative(root, rel)
        if target is not None:
            _remove_tree(target)
    for fresh in fresh_paths:
        target = _safe_relative(root, fresh)
        if target is not None:
            _remove_tree(target)
    _remove_entry(marker)


class RollbackTracker:
    """Tracks newly created paths and pre-existing file backups for in-place rollback."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.marker = root / MARKER_NAME
        self._preexisting: set[str] = set()
        self._created: list[str] = []
        self._created_set: set[str] = set()
        self._backups: dict[str, bytes] = {}

    def start(self) -> None:
        """Snapshot pre-existing entries in ``root`` and write the in-progress marker."""
        self._preexisting = _snapshot_paths(self.root)
        self._write_marker(self._created)

    def is_preexisting(self, path: Path) -> bool:
        """Return whether ``path`` existed below ``root`` when ``start()`` ran."""
        try:
            rel = path.relative_to(self.root).as_posix()
        except ValueError:
            return False
        return rel in self._preexisting

    def backup(self, path: Path) -> None:
        """Back up ``path`` if it existed before scaffolding and has not been backed up yet."""
        try:
            rel = path.relative_to(self.root).as_posix()
        except ValueError:
            return
        if rel not in self._preexisting or rel in self._backups:
            return
        if path.is_file() and not path.is_symlink():
            self._backups[rel] = path.read_bytes()

    def _discover_created(self) -> bool:
        discovered: list[str] = []
        for dirpath, dirnames, filenames in os.walk(self.root, topdown=True, followlinks=False):
            rel_base = Path(dirpath).relative_to(self.root)
            prefix = "" if rel_base == Path(".") else f"{rel_base.as_posix()}/"
            kept_dirs: list[str] = []
            for name in dirnames:
                rel = f"{prefix}{name}"
                if rel == MARKER_NAME:
                    continue
                if rel in self._preexisting:
                    kept_dirs.append(name)
                elif rel not in self._created_set:
                    discovered.append(rel)
            dirnames[:] = kept_dirs
            for name in filenames:
                rel = f"{prefix}{name}"
                if (
                    rel != MARKER_NAME
                    and rel not in self._preexisting
                    and rel not in self._created_set
                ):
                    discovered.append(rel)

        if not discovered:
            return False
        for rel in sorted(discovered):
            self._created_set.add(rel)
            self._created.append(rel)
        return True

    def _write_marker(self, created: Sequence[str]) -> None:
        payload = json.dumps({"created": list(created)}, indent=2) + "\n"
        write_file(self.marker, payload, root=self.root)

    def sync(self) -> None:
        """Record any newly created files and directories to the in-progress marker."""
        if self._discover_created():
            self._write_marker(self._created)

    def restore_backups(self) -> None:
        """Restore all backed-up pre-existing files to their original contents."""
        for rel, content in self._backups.items():
            target = _safe_relative(self.root, rel)
            if target is None:
                continue
            _restore_backup(target, content)

    def commit(self) -> None:
        """Remove the in-progress marker after scaffolding succeeds."""
        _remove_entry(self.marker)

    def rollback(self) -> bool:
        """Delete newly created entries in reverse order and restore backed-up files.

        Returns ``True`` when cleanup succeeded completely and the marker was removed,
        or ``False`` if any cleanup error occurred (leaving the marker on disk).
        """
        self._discover_created()
        remaining: list[str] = []
        failed = False

        for rel in _depth_desc_order(self._created):
            target = _safe_relative(self.root, rel)
            if target is None:
                continue
            try:
                _remove_tree(target)
            except OSError:
                failed = True
                remaining.append(rel)

        for rel, content in self._backups.items():
            target = _safe_relative(self.root, rel)
            if target is None:
                continue
            if not _restore_backup(target, content):
                failed = True

        if failed:
            with contextlib.suppress(OSError):
                self._write_marker(list(reversed(remaining)))
            return False

        try:
            _remove_entry(self.marker)
        except OSError:
            return False
        return True
