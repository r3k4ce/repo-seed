"""In-place scaffold manifest tracking, rollback on failure, and ``--force`` cleanup."""

import contextlib
import json
import os
import shutil
import stat
import tempfile
from collections.abc import Sequence
from pathlib import Path, PurePosixPath
from typing import cast

from reposeed._paths import open_nofollow, read_bytes_nofollow, resolve_safe_relative
from reposeed.render import write_file

MARKER_NAME = ".reposeed-incomplete"
_COPY_BUFFER_BYTES = 64 * 1024


def _snapshot_paths(root: Path) -> set[str]:
    """Return relative POSIX paths of all files, symlinks and directories below ``root``."""
    found: set[str] = set()
    stack: list[tuple[str, str]] = [(os.fspath(root), "")]
    while stack:
        current_dir, prefix = stack.pop()
        try:
            with os.scandir(current_dir) as entries:
                for entry in entries:
                    rel = f"{prefix}{entry.name}"
                    if rel == MARKER_NAME:
                        continue
                    found.add(rel)
                    try:
                        is_dir = entry.is_dir(follow_symlinks=False)
                    except OSError:
                        is_dir = False
                    if is_dir:
                        stack.append((entry.path, f"{rel}/"))
        except OSError:
            continue
    return found


def _normalize_watch_scopes(watch_scopes: Sequence[str]) -> tuple[str, ...]:
    """Normalize watch scope relative paths (``"."`` and ``""`` map to ``""``)."""
    normalized: list[str] = []
    seen: set[str] = set()
    for raw in watch_scopes:
        scope = raw.strip().strip("/")
        if scope == ".":
            scope = ""
        if scope not in seen:
            seen.add(scope)
            normalized.append(scope)
    return tuple(normalized)


def _join_rel(root_str: str, rel: str) -> str:
    """Join a POSIX relative path onto ``root_str`` using native OS separators."""
    if not rel:
        return root_str
    return os.path.join(root_str, *rel.split("/"))


def _lstat_mode(path: str) -> int | None:
    """Return ``st_mode`` for ``path`` via ``os.lstat``, or ``None`` if absent/inaccessible."""
    try:
        return os.lstat(path).st_mode
    except OSError:
        return None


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
    return resolve_safe_relative(root, rel)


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


def _copy_file_nofollow(source: Path, dest: Path) -> None:
    """Copy ``source`` to ``dest`` in chunks without following a leaf symlink on ``source``."""
    fd = open_nofollow(source, os.O_RDONLY)
    try:
        src_stream = os.fdopen(fd, "rb")
    except BaseException:
        os.close(fd)
        raise
    with src_stream, dest.open("wb") as dst_stream:
        shutil.copyfileobj(src_stream, dst_stream, _COPY_BUFFER_BYTES)


def _restore_backup(target: Path, content: bytes) -> bool:
    """Write backed-up ``content`` to ``target`` unless ``target`` is a symlink."""
    try:
        if target.is_symlink():
            return False
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            _make_writable(target)
        fd = open_nofollow(target, os.O_WRONLY | os.O_CREAT | os.O_TRUNC)
        try:
            stream = os.fdopen(fd, "wb")
        except BaseException:
            os.close(fd)
            raise
        with stream:
            stream.write(content)
    except OSError:
        return False
    return True


def _restore_backup_file(target: Path, snapshot: Path) -> str | None:
    """Restore ``target`` from ``snapshot`` without following a leaf symlink.

    Returns ``None`` on success, or a short error description on failure.
    """
    try:
        if target.is_symlink():
            return "target is a symlink"
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            _make_writable(target)
        fd = open_nofollow(target, os.O_WRONLY | os.O_CREAT | os.O_TRUNC)
        try:
            dst_stream = os.fdopen(fd, "wb")
        except BaseException:
            os.close(fd)
            raise
        with snapshot.open("rb") as src_stream, dst_stream:
            shutil.copyfileobj(src_stream, dst_stream, _COPY_BUFFER_BYTES)
    except OSError as exc:
        return str(exc)
    return None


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

    def __init__(
        self,
        root: Path,
        *,
        watch_scopes: Sequence[str] | None = None,
        temp_backups: bool = False,
    ) -> None:
        self.root = root
        self._root_str = os.fspath(root)
        self.marker = root / MARKER_NAME
        self._watch_scopes: tuple[str, ...] | None = (
            None if watch_scopes is None else _normalize_watch_scopes(watch_scopes)
        )
        self._use_temp_backups = temp_backups
        self._backup_dir: Path | None = None
        self._backup_files: dict[str, Path] = {}
        self._rollback_errors: list[str] = []
        self._full_preexisting: set[str] | None = None
        self._scope_baselines: dict[str, set[str] | None] = {}
        self._preexisting_cache: dict[str, bool] = {}
        self._created: list[str] = []
        self._created_set: set[str] = set()
        self._dirty = False
        self._backups: dict[str, bytes] = {}

    @property
    def backup_dir(self) -> Path | None:
        """Return the active temporary backup directory, or ``None`` if none exists."""
        return self._backup_dir

    @property
    def rollback_errors(self) -> tuple[str, ...]:
        """Return descriptions of any cleanup steps that failed during the last rollback."""
        return tuple(self._rollback_errors)

    def _rel_posix(self, path: Path) -> str | None:
        try:
            rel = path.relative_to(self.root).as_posix()
        except ValueError:
            return None
        return None if not rel or rel == "." else rel

    def _is_tracked_or_under_tracked(self, rel: str) -> bool:
        if rel in self._created_set:
            return True
        idx = rel.find("/")
        while idx != -1:
            if rel[:idx] in self._created_set:
                return True
            idx = rel.find("/", idx + 1)
        return False

    def _baseline_scope(self, scope: str) -> None:
        if scope and _has_symlink_ancestor(self.root, tuple(scope.split("/"))):
            self._scope_baselines[scope] = None
            return
        scope_path = _join_rel(self._root_str, scope)
        mode = _lstat_mode(scope_path)
        if mode is None:
            self._scope_baselines[scope] = None
            if scope:
                self._preexisting_cache[scope] = False
            return
        if scope:
            self._preexisting_cache[scope] = True
        if not stat.S_ISDIR(mode):
            self._scope_baselines[scope] = None
            return
        names: set[str] = set()
        try:
            with os.scandir(scope_path) as entries:
                for entry in entries:
                    if not scope and entry.name == MARKER_NAME:
                        continue
                    names.add(entry.name)
        except OSError:
            self._scope_baselines[scope] = None
            return
        self._scope_baselines[scope] = names

    def start(self) -> None:
        """Record pre-existing state for ``root`` and write the in-progress marker."""
        if self._watch_scopes is None:
            self._full_preexisting = _snapshot_paths(self.root)
        else:
            self._scope_baselines.clear()
            self._preexisting_cache.clear()
            for scope in self._watch_scopes:
                self._baseline_scope(scope)
        self._write_marker(self._created)
        self._dirty = False

    def _is_rel_preexisting(self, rel: str) -> bool:
        if self._watch_scopes is None:
            return self._full_preexisting is not None and rel in self._full_preexisting
        cached = self._preexisting_cache.get(rel)
        if cached is not None:
            return cached
        if self._is_tracked_or_under_tracked(rel):
            self._preexisting_cache[rel] = False
            return False
        root_baseline = self._scope_baselines.get("")
        if root_baseline is not None and rel.split("/", 1)[0] not in root_baseline:
            self._preexisting_cache[rel] = False
            return False
        parent, _, name = rel.rpartition("/")
        if parent in self._scope_baselines:
            baseline = self._scope_baselines[parent]
            existed = baseline is not None and name in baseline
            self._preexisting_cache[rel] = existed
            return existed
        existed = _lstat_mode(_join_rel(self._root_str, rel)) is not None
        self._preexisting_cache[rel] = existed
        return existed

    def is_preexisting(self, path: Path) -> bool:
        """Return whether ``path`` existed below ``root`` before scaffolding mutated it."""
        rel = self._rel_posix(path)
        if rel is None:
            return False
        return self._is_rel_preexisting(rel)

    def _ensure_backup_dir(self) -> Path:
        if self._backup_dir is None:
            self._backup_dir = Path(tempfile.mkdtemp(prefix="reposeed-backup-"))
        return self._backup_dir

    def _cleanup_backup_dir(self) -> None:
        if self._backup_dir is None:
            return
        _remove_tree(self._backup_dir)
        self._backup_dir = None
        self._backup_files.clear()

    def backup(self, path: Path) -> None:
        """Back up ``path`` if it existed before mutation and has not been backed up yet."""
        rel = self._rel_posix(path)
        if rel is None or rel in self._backups or rel in self._backup_files:
            return
        safe = _safe_relative(self.root, rel)
        if safe is None or not self._is_rel_preexisting(rel):
            return
        mode = _lstat_mode(os.fspath(safe))
        if mode is None or not stat.S_ISREG(mode):
            return
        if self._use_temp_backups:
            snapshot = self._ensure_backup_dir() / f"{len(self._backup_files):06d}.bak"
            _copy_file_nofollow(safe, snapshot)
            self._backup_files[rel] = snapshot
            return
        self._backups[rel] = read_bytes_nofollow(safe)

    def _highest_new_ancestor(self, rel: str) -> str | None:
        parts = rel.split("/")
        last_index = len(parts) - 1
        prefix = ""
        for index, part in enumerate(parts):
            prefix = f"{prefix}/{part}" if prefix else part
            if prefix in self._created_set:
                return None
            if self._is_rel_preexisting(prefix):
                if index < last_index:
                    mode = _lstat_mode(_join_rel(self._root_str, prefix))
                    if mode is not None and stat.S_ISLNK(mode):
                        return None
                continue
            return prefix
        return None

    def register_path(self, path: Path) -> None:
        """Record ``path`` (or its highest non-preexisting parent dir) before writing to disk."""
        rel = self._rel_posix(path)
        if rel is None or rel == MARKER_NAME:
            return
        highest = self._highest_new_ancestor(rel)
        if highest is not None:
            self._created_set.add(highest)
            self._created.append(highest)
            self._dirty = True

    def _discover_created_full(self) -> set[str]:
        discovered: set[str] = set()
        preexisting = self._full_preexisting or set()
        stack: list[tuple[str, str]] = [(self._root_str, "")]
        while stack:
            current_dir, prefix = stack.pop()
            try:
                with os.scandir(current_dir) as entries:
                    for entry in entries:
                        rel = f"{prefix}{entry.name}"
                        if rel == MARKER_NAME:
                            continue
                        try:
                            is_dir = entry.is_dir(follow_symlinks=False)
                        except OSError:
                            is_dir = False
                        if is_dir:
                            if rel in preexisting:
                                stack.append((entry.path, f"{rel}/"))
                            elif rel not in self._created_set:
                                discovered.add(rel)
                        elif rel not in preexisting and rel not in self._created_set:
                            discovered.add(rel)
            except OSError:
                continue
        return discovered

    def _scan_baselined_scope(self, scope: str, baseline: set[str], discovered: set[str]) -> None:
        prefix = f"{scope}/" if scope else ""
        try:
            with os.scandir(_join_rel(self._root_str, scope)) as entries:
                for entry in entries:
                    if (not scope and entry.name == MARKER_NAME) or entry.name in baseline:
                        continue
                    rel = f"{prefix}{entry.name}"
                    if rel not in self._created_set:
                        discovered.add(rel)
        except OSError:
            return

    def _discover_scope_entries(self, scope: str, discovered: set[str]) -> None:
        if scope and (
            self._is_tracked_or_under_tracked(scope)
            or _has_symlink_ancestor(self.root, tuple(scope.split("/")))
        ):
            return
        baseline = self._scope_baselines.get(scope)
        if baseline is None:
            if scope and _lstat_mode(_join_rel(self._root_str, scope)) is not None:
                highest = self._highest_new_ancestor(scope)
                if highest is not None:
                    discovered.add(highest)
            return
        self._scan_baselined_scope(scope, baseline, discovered)

    def _discover_created(self) -> bool:
        if self._watch_scopes is None:
            discovered = self._discover_created_full()
        else:
            discovered: set[str] = set()
            for scope in self._watch_scopes:
                self._discover_scope_entries(scope, discovered)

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
        discovered = self._discover_created()
        if discovered or self._dirty:
            self._write_marker(self._created)
            self._dirty = False

    def restore_backups(self) -> None:
        """Restore all backed-up pre-existing files to their original contents."""
        for rel, content in self._backups.items():
            target = _safe_relative(self.root, rel)
            if target is not None:
                _restore_backup(target, content)
        for rel, snapshot in self._backup_files.items():
            target = _safe_relative(self.root, rel)
            if target is not None:
                _restore_backup_file(target, snapshot)

    def commit(self) -> None:
        """Remove the in-progress marker and temporary backup directory after success."""
        _remove_entry(self.marker)
        self._cleanup_backup_dir()

    def _remove_created_entries(self) -> tuple[list[str], bool]:
        remaining: list[str] = []
        failed = False
        for rel in _depth_desc_order(self._created):
            target = _safe_relative(self.root, rel)
            if target is None:
                continue
            try:
                _remove_tree(target)
            except OSError as exc:
                failed = True
                remaining.append(rel)
                self._rollback_errors.append(f"remove {rel}: {exc}")
        return remaining, failed

    def _restore_all_backups(self) -> bool:
        failed = False
        for rel, content in self._backups.items():
            target = _safe_relative(self.root, rel)
            if target is None:
                failed = True
                self._rollback_errors.append(f"restore {rel}: unsafe or symlinked path")
                continue
            if not _restore_backup(target, content):
                failed = True
                self._rollback_errors.append(f"restore {rel}: could not write original bytes")
        for rel, snapshot in self._backup_files.items():
            target = _safe_relative(self.root, rel)
            if target is None:
                failed = True
                self._rollback_errors.append(f"restore {rel}: unsafe or symlinked path")
                continue
            error = _restore_backup_file(target, snapshot)
            if error is not None:
                failed = True
                self._rollback_errors.append(f"restore {rel}: {error}")
        return failed

    def rollback(self) -> bool:
        """Delete newly created entries in reverse order and restore backed-up files.

        Returns ``True`` when cleanup succeeded completely and the marker was removed,
        or ``False`` if any cleanup error occurred (leaving the marker on disk).
        """
        self._rollback_errors.clear()
        self._discover_created()
        remaining, remove_failed = self._remove_created_entries()
        restore_failed = self._restore_all_backups()

        if remove_failed or restore_failed:
            with contextlib.suppress(OSError):
                self._write_marker(list(reversed(remaining)))
            return False

        try:
            self._cleanup_backup_dir()
            _remove_entry(self.marker)
        except OSError as exc:
            self._rollback_errors.append(f"cleanup rollback artifacts: {exc}")
            return False
        return True
