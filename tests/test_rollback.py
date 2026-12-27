import json
import os
import tracemalloc
from collections.abc import Iterator, Sequence
from contextlib import AbstractContextManager
from pathlib import Path

import pytest

import reposeed.rollback
from reposeed.cli import Options
from reposeed.create import create
from reposeed.render import UnsafePathError
from reposeed.rollback import (
    MARKER_NAME,
    RollbackTracker,
    _read_marker_entries,
    _safe_relative,
    cleanup_incomplete,
)
from reposeed.tools import SetupError
from tests.fakes import FakeRunner


def _symlink_or_skip(link: Path, target: Path, *, target_is_directory: bool = False) -> None:
    try:
        link.symlink_to(target, target_is_directory=target_is_directory)
    except OSError as exc:
        pytest.skip(f"symlinks are not permitted in this environment: {exc}")


def test_safe_relative_rejects_intermediate_symlinks_and_allows_direct_leaf(
    tmp_path: Path,
) -> None:
    root = tmp_path / "target"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    real_sub = root / "real_sub"
    real_sub.mkdir()

    escape = root / "escape"
    _symlink_or_skip(escape, outside, target_is_directory=True)

    internal_link = root / "internal_link"
    _symlink_or_skip(internal_link, real_sub, target_is_directory=True)

    nested_link = real_sub / "nested_escape"
    _symlink_or_skip(nested_link, outside, target_is_directory=True)

    # Normal relative paths and direct leaf symlinks are allowed.
    assert _safe_relative(root, "legit.txt") == root / "legit.txt"
    assert _safe_relative(root, "real_sub/file.txt") == root / "real_sub" / "file.txt"
    assert _safe_relative(root, "escape") == escape
    assert _safe_relative(root, "real_sub/nested_escape") == nested_link

    # Paths traversing any intermediate symlink (external or internal) are rejected.
    assert _safe_relative(root, "escape/sentinel.txt") is None
    assert _safe_relative(root, "escape/deep/sentinel.txt") is None
    assert _safe_relative(root, "internal_link/file.txt") is None
    assert _safe_relative(root, "real_sub/nested_escape/sentinel.txt") is None

    # Non-existent intermediate directories do not raise OSError.
    assert _safe_relative(root, "missing/sub/file.txt") == root / "missing" / "sub" / "file.txt"


def test_safe_relative_allows_root_via_symlinked_parent(tmp_path: Path) -> None:
    real_parent = tmp_path / "real_parent"
    real_root = real_parent / "project"
    real_root.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()

    linked_parent = tmp_path / "linked_parent"
    _symlink_or_skip(linked_parent, real_parent, target_is_directory=True)
    root_via_link = linked_parent / "project"

    (real_root / "sub").mkdir()
    _symlink_or_skip(real_root / "escape", outside, target_is_directory=True)

    # Components strictly below root still work when root itself sits under a symlinked parent.
    assert _safe_relative(root_via_link, "legit.txt") == root_via_link / "legit.txt"
    assert _safe_relative(root_via_link, "sub/inner.txt") == root_via_link / "sub" / "inner.txt"
    # Symlinks strictly below root are still rejected.
    assert _safe_relative(root_via_link, "escape/sentinel.txt") is None


def test_read_marker_entries_rejects_symlinked_marker(tmp_path: Path) -> None:
    root = tmp_path / "target"
    root.mkdir()
    outside_marker = tmp_path / "external_marker.json"
    outside_marker.write_text(json.dumps({"created": ["keep.txt"]}), encoding="utf-8")

    marker = root / MARKER_NAME
    _symlink_or_skip(marker, outside_marker)

    assert _read_marker_entries(marker) == []


def test_cleanup_incomplete_preserves_outside_files_and_unlinks_direct_symlink(
    tmp_path: Path,
) -> None:
    root = tmp_path / "target"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    sentinel = outside / "sentinel.txt"
    sentinel.write_text("must survive\n", encoding="utf-8")

    direct_target = tmp_path / "direct_outside"
    direct_target.mkdir()
    direct_sentinel = direct_target / "keep.txt"
    direct_sentinel.write_text("also survive\n", encoding="utf-8")

    (root / "legit.txt").write_text("leftover\n", encoding="utf-8")
    escape = root / "escape"
    _symlink_or_skip(escape, outside, target_is_directory=True)
    direct_link = root / "direct_link"
    _symlink_or_skip(direct_link, direct_target, target_is_directory=True)

    (root / MARKER_NAME).write_text(
        json.dumps(
            {
                "created": [
                    "legit.txt",
                    "escape/sentinel.txt",
                    "direct_link",
                    "nonexistent/nested/file.txt",
                ]
            }
        )
        + "\n",
        encoding="utf-8",
    )

    cleanup_incomplete(root, [])

    assert not (root / "legit.txt").exists()
    assert not (root / MARKER_NAME).exists()
    assert not direct_link.exists()
    assert not direct_link.is_symlink()
    assert sentinel.read_text(encoding="utf-8") == "must survive\n"
    assert direct_sentinel.read_text(encoding="utf-8") == "also survive\n"


def test_cleanup_incomplete_does_not_follow_symlinked_marker(tmp_path: Path) -> None:
    root = tmp_path / "target"
    root.mkdir()
    keep = root / "keep.txt"
    keep.write_text("important\n", encoding="utf-8")

    outside_marker = tmp_path / "outside_marker.json"
    outside_marker.write_text(json.dumps({"created": ["keep.txt"]}), encoding="utf-8")
    marker = root / MARKER_NAME
    _symlink_or_skip(marker, outside_marker)

    cleanup_incomplete(root, [])

    assert keep.read_text(encoding="utf-8") == "important\n"
    assert not marker.exists()
    assert not marker.is_symlink()
    assert outside_marker.exists()


def test_rollback_tracker_rejects_leaf_symlink_on_backup_restore(tmp_path: Path) -> None:
    root = tmp_path / "target"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    outside_existing = outside / "victim.txt"
    outside_existing.write_text("original outside\n", encoding="utf-8")
    outside_dangling = outside / "new_victim.txt"

    file_a = root / "a.txt"
    file_b = root / "b.txt"
    file_a.write_text("backup a\n", encoding="utf-8")
    file_b.write_text("backup b\n", encoding="utf-8")

    tracker = RollbackTracker(root)
    tracker.start()
    tracker.backup(file_a)
    tracker.backup(file_b)

    # Replace backed-up files with symlinks pointing outside root (existing and dangling).
    file_a.unlink()
    file_b.unlink()
    _symlink_or_skip(file_a, outside_existing)
    _symlink_or_skip(file_b, outside_dangling)

    assert tracker.rollback() is False
    assert outside_existing.read_text(encoding="utf-8") == "original outside\n"
    assert not outside_dangling.exists()


def test_rollback_tracker_rejects_intermediate_symlink_on_restore_and_delete(
    tmp_path: Path,
) -> None:
    root = tmp_path / "target"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    outside_file = outside / "sentinel.txt"
    outside_file.write_text("outside content\n", encoding="utf-8")

    sub = root / "sub"
    sub.mkdir()
    backed = sub / "sentinel.txt"
    backed.write_text("inside original\n", encoding="utf-8")

    tracker = RollbackTracker(root)
    tracker.start()
    tracker.backup(backed)

    # Replace `sub` with a symlink to `outside` and inject a created entry through it.
    backed.unlink()
    sub.rmdir()
    _symlink_or_skip(sub, outside, target_is_directory=True)
    tracker._created.append("sub/sentinel.txt")  # pyright: ignore[reportPrivateUsage]

    tracker.rollback()

    assert outside_file.read_text(encoding="utf-8") == "outside content\n"


def test_create_force_preserves_outside_file_on_symlink_marker_entry(tmp_path: Path) -> None:
    target = tmp_path / "my-app"
    target.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    sentinel = outside / "sentinel.txt"
    sentinel.write_text("do not delete\n", encoding="utf-8")

    (target / "legit.txt").write_text("stale\n", encoding="utf-8")
    _symlink_or_skip(target / "escape", outside, target_is_directory=True)
    (target / MARKER_NAME).write_text(
        json.dumps({"created": ["legit.txt", "escape/sentinel.txt"]}) + "\n",
        encoding="utf-8",
    )

    options = Options(
        name="my-app",
        python="3.12",
        type_mode="strict",
        profile="base",
        no_git=True,
        no_install_hooks=True,
        no_github_actions=True,
        target=target,
        keep_on_error=True,
        force=True,
        name_from_cwd=False,
        dry_run=False,
    )
    runner = FakeRunner(target)
    create(options, runner, cwd=tmp_path, home=tmp_path)

    assert sentinel.read_text(encoding="utf-8") == "do not delete\n"
    assert not (target / "legit.txt").exists()


def test_scoped_tracker_lazy_is_preexisting_and_backup_caches_state(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    readme = root / "README.md"
    readme.write_text("# Original\n", encoding="utf-8")
    existing_mod = root / "src" / "existing_pkg" / "mod.py"
    existing_mod.parent.mkdir(parents=True)
    existing_mod.write_text("value = 1\n", encoding="utf-8")
    hooks = root / ".git" / "hooks"
    hooks.mkdir(parents=True)
    (hooks / "pre-commit.sample").write_text("# sample\n", encoding="utf-8")

    tracker = RollbackTracker(root, watch_scopes=("", "backend", "frontend", ".git/hooks"))
    tracker.start()

    assert tracker.is_preexisting(readme) is True
    assert tracker.is_preexisting(existing_mod) is True
    new_init = root / "src" / "demo_app" / "__init__.py"
    assert tracker.is_preexisting(new_init) is False
    assert tracker.is_preexisting(root / "pyproject.toml") is False
    assert tracker.is_preexisting(tmp_path / "outside.txt") is False

    tracker.backup(existing_mod)
    existing_mod.write_text("value = 2\n", encoding="utf-8")
    new_init.parent.mkdir(parents=True)
    new_init.write_text("x = 1\n", encoding="utf-8")

    # Initial pre-existence state remains cached after disk mutations.
    assert tracker.is_preexisting(existing_mod) is True
    assert tracker.is_preexisting(new_init) is False

    tracker.restore_backups()
    assert existing_mod.read_text(encoding="utf-8") == "value = 1\n"


def test_scoped_tracker_register_path_prunes_preserves_and_guards_symlinks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    outside_sentinel = outside / "sentinel.txt"
    outside_sentinel.write_text("keep outside\n", encoding="utf-8")

    (root / ".github").mkdir()
    (root / ".github" / "ISSUE_TEMPLATE.md").write_text("issue\n", encoding="utf-8")
    (root / "src" / "existing").mkdir(parents=True)
    (root / "src" / "existing" / "keep.py").write_text("keep = True\n", encoding="utf-8")
    _symlink_or_skip(root / "escape", outside, target_is_directory=True)

    tracker = RollbackTracker(root, watch_scopes=("", ".git/hooks"))
    writes = 0
    real_write = tracker._write_marker

    def counting_write(created: Sequence[str]) -> None:
        nonlocal writes
        writes += 1
        real_write(created)

    monkeypatch.setattr(tracker, "_write_marker", counting_write)
    tracker.start()
    assert writes == 1

    # No changes yet: sync() should not rewrite the marker.
    tracker.sync()
    assert writes == 1

    # Register a new top-level dir, a new subdir in a pre-existing dir, and a new leaf file.
    tracker.register_path(root / "scripts" / "check.py")
    tracker.register_path(root / "scripts" / "fix.py")
    (root / "scripts").mkdir()
    (root / "scripts" / "check.py").write_text("pass\n", encoding="utf-8")
    (root / "scripts" / "fix.py").write_text("pass\n", encoding="utf-8")

    tracker.register_path(root / ".github" / "workflows" / "ci.yml")
    (root / ".github" / "workflows").mkdir()
    (root / ".github" / "workflows" / "ci.yml").write_text("name: ci\n", encoding="utf-8")

    tracker.register_path(root / "src" / "existing" / "added.py")
    (root / "src" / "existing" / "added.py").write_text("added = True\n", encoding="utf-8")

    # Path traversing a symlink ancestor must not be registered.
    tracker.register_path(root / "escape" / "sentinel.txt")

    tracker.sync()
    assert writes == 2
    recorded = json.loads((root / MARKER_NAME).read_text(encoding="utf-8"))["created"]
    assert recorded == ["scripts", ".github/workflows", "src/existing/added.py"]

    # Idempotent sync: no new paths means no rewrite.
    tracker.sync()
    assert writes == 2

    assert tracker.rollback() is True
    assert not (root / "scripts").exists()
    assert not (root / ".github" / "workflows").exists()
    assert not (root / "src" / "existing" / "added.py").exists()
    assert (root / ".github" / "ISSUE_TEMPLATE.md").read_text(encoding="utf-8") == "issue\n"
    assert (root / "src" / "existing" / "keep.py").read_text(encoding="utf-8") == "keep = True\n"
    assert outside_sentinel.read_text(encoding="utf-8") == "keep outside\n"


def test_scoped_tracker_discovers_git_hooks_for_existing_and_new_hooks_dir(
    tmp_path: Path,
) -> None:
    # Case 1: .git/hooks already exists with a sample hook.
    repo_existing = tmp_path / "repo_existing"
    hooks_dir = repo_existing / ".git" / "hooks"
    hooks_dir.mkdir(parents=True)
    sample = hooks_dir / "pre-commit.sample"
    sample.write_text("# sample\n", encoding="utf-8")

    tracker_a = RollbackTracker(repo_existing, watch_scopes=("", ".git/hooks"))
    tracker_a.start()
    (hooks_dir / "pre-commit").write_text("#!/bin/sh\n", encoding="utf-8")
    (hooks_dir / "pre-push").write_text("#!/bin/sh\n", encoding="utf-8")
    assert tracker_a.rollback() is True
    assert sample.read_text(encoding="utf-8") == "# sample\n"
    assert not (hooks_dir / "pre-commit").exists()
    assert not (hooks_dir / "pre-push").exists()

    # Case 2: .git exists without a hooks/ directory, and pre-commit creates .git/hooks/.
    repo_new_hooks = tmp_path / "repo_new_hooks"
    git_dir = repo_new_hooks / ".git"
    git_dir.mkdir(parents=True)
    head = git_dir / "HEAD"
    head.write_text("ref: refs/heads/main\n", encoding="utf-8")

    tracker_b = RollbackTracker(repo_new_hooks, watch_scopes=("", ".git/hooks"))
    tracker_b.start()
    created_hooks = git_dir / "hooks"
    created_hooks.mkdir()
    (created_hooks / "pre-commit").write_text("#!/bin/sh\n", encoding="utf-8")
    assert tracker_b.rollback() is True
    assert head.read_text(encoding="utf-8") == "ref: refs/heads/main\n"
    assert not created_hooks.exists()


class _CountingScandir:
    """Wrapper around ``os.scandir`` iterator that counts yielded entries."""

    def __init__(
        self,
        inner: AbstractContextManager[Iterator[os.DirEntry[str]]],
        counter: dict[str, int],
    ) -> None:
        self._cm = inner
        self._inner: Iterator[os.DirEntry[str]] | None = None
        self._counter = counter

    def __enter__(self) -> "_CountingScandir":
        self._inner = self._cm.__enter__()
        return self

    def __exit__(self, *args: object) -> None:
        self._cm.__exit__(None, None, None)

    def __iter__(self) -> Iterator[os.DirEntry[str]]:
        return self

    def __next__(self) -> os.DirEntry[str]:
        assert self._inner is not None
        item = next(self._inner)
        self._counter["entries"] += 1
        return item


def _populate_unrelated_trees(root: Path, *, dirs_per_tree: int, files_per_dir: int) -> None:
    trees = ("src", "tests", "docs", ".git/objects", "node_modules", ".venv")
    for tree in trees:
        for d in range(dirs_per_tree):
            subdir = root / tree / f"pkg_{d}"
            subdir.mkdir(parents=True, exist_ok=True)
            for f in range(files_per_dir):
                (subdir / f"file_{f}.txt").write_bytes(b"x")
    hooks = root / ".git" / "hooks"
    hooks.mkdir(parents=True, exist_ok=True)
    (hooks / "pre-commit.sample").write_bytes(b"sample")
    (root / "README.md").write_bytes(b"readme\n")
    (root / ".gitignore").write_bytes(b"*.log\n")


def test_scoped_tracker_does_not_walk_unrelated_trees_and_stays_under_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "large_repo"
    root.mkdir()
    # 6 trees * 20 dirs * 84 files = 10,080 pre-existing files.
    _populate_unrelated_trees(root, dirs_per_tree=20, files_per_dir=84)

    real_scandir = os.scandir
    counter = {"calls": 0, "entries": 0}
    scanned_paths: list[str] = []

    def counting_scandir(path: str | os.PathLike[str] = ".") -> _CountingScandir:
        counter["calls"] += 1
        scanned_paths.append(os.fspath(path))
        return _CountingScandir(real_scandir(os.fspath(path)), counter)

    monkeypatch.setattr(reposeed.rollback.os, "scandir", counting_scandir)

    tracemalloc.start()
    try:
        tracker = RollbackTracker(root, watch_scopes=("", "backend", "frontend", ".git/hooks"))
        tracker.start()
        tracker.backup(root / "README.md")
        tracker.backup(root / ".gitignore")
        tracker.register_path(root / "src" / "demo_app" / "__init__.py")
        tracker.sync()
        tracker.sync()
        tracker.sync()
        tracker.register_path(root / ".github" / "workflows" / "ci.yml")
        tracker.register_path(root / ".reposeed.json")
        tracker.sync()
        _, peak_bytes = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert counter["entries"] < 200
    assert peak_bytes < 100 * 1024
    forbidden = {"src", "tests", "docs", "objects", "node_modules", ".venv"}
    for scanned in scanned_paths:
        rel_parts = set(Path(scanned).relative_to(root).parts)
        assert not (rel_parts & forbidden), f"Unexpectedly walked {scanned}"


def test_create_skip_if_exists_rejects_dangling_marker_symlink(tmp_path: Path) -> None:
    target = tmp_path / "target"
    target.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    outside_canary = outside / "marker-canary.json"

    _symlink_or_skip(target / MARKER_NAME, outside_canary)

    options = Options(
        name="demo",
        python="3.12",
        type_mode="strict",
        profile="base",
        no_git=True,
        no_install_hooks=True,
        no_github_actions=True,
        target=target,
        skip_if_exists=True,
        name_from_cwd=False,
        dry_run=False,
    )
    runner = FakeRunner(target)
    with pytest.raises(SetupError, match=MARKER_NAME):
        create(options, runner, cwd=tmp_path, home=tmp_path / "home")

    assert runner.calls == []
    assert not outside_canary.exists()


@pytest.mark.parametrize("dangling", [False, True])
def test_rollback_tracker_write_marker_rejects_symlinks(tmp_path: Path, dangling: bool) -> None:
    root = tmp_path / "target"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    outside_target = outside / "marker.json"
    if not dangling:
        outside_target.write_text('{"canary": true}\n', encoding="utf-8")

    _symlink_or_skip(root / MARKER_NAME, outside_target)

    tracker = RollbackTracker(root)
    with pytest.raises(UnsafePathError):
        tracker.start()
    with pytest.raises(UnsafePathError):
        tracker._write_marker(["a.txt"])

    if dangling:
        assert not outside_target.exists()
    else:
        assert outside_target.read_text(encoding="utf-8") == '{"canary": true}\n'


def test_rollback_tracker_rollback_suppresses_marker_symlink_without_outside_write(
    tmp_path: Path,
) -> None:
    root = tmp_path / "target"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    outside_marker = outside / "marker.json"
    outside_backup = outside / "backup.txt"
    outside_backup.write_text("original outside\n", encoding="utf-8")

    backed = root / "keep.txt"
    backed.write_text("inside\n", encoding="utf-8")

    tracker = RollbackTracker(root)
    tracker.start()
    tracker.backup(backed)

    # Cause rollback to fail on backup restore and attempt to rewrite a now-symlinked marker.
    backed.unlink()
    _symlink_or_skip(backed, outside_backup)
    (root / MARKER_NAME).unlink()
    _symlink_or_skip(root / MARKER_NAME, outside_marker)

    assert tracker.rollback() is False
    assert outside_backup.read_text(encoding="utf-8") == "original outside\n"
    assert not outside_marker.exists()


def test_temp_backup_tracker_snapshots_restores_deleted_and_cleans_up(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    existing = root / "config.toml"
    existing.write_bytes(b"original = true\n")
    nested = root / "sub" / "deleted.txt"
    nested.parent.mkdir()
    nested.write_bytes(b"restore me\x00\xff\n")

    tracker = RollbackTracker(root, watch_scopes=(), temp_backups=True)
    tracker.start()
    tracker.backup(existing)
    tracker.backup(nested)
    new_file = root / "fresh" / "deep" / "created.txt"
    tracker.register_path(new_file)
    tracker.sync()

    backup_dir = tracker.backup_dir
    assert backup_dir is not None
    assert backup_dir.is_dir()
    assert not backup_dir.is_relative_to(root)
    assert tracker._backups == {}
    assert len(list(backup_dir.iterdir())) == 2

    # Mutate, delete (including parent dir), and create new nested files.
    existing.write_bytes(b"corrupted = true\n")
    nested.unlink()
    nested.parent.rmdir()
    new_file.parent.mkdir(parents=True)
    new_file.write_bytes(b"temporary\n")

    assert tracker.rollback() is True
    assert existing.read_bytes() == b"original = true\n"
    assert nested.read_bytes() == b"restore me\x00\xff\n"
    assert not (root / "fresh").exists()
    assert not (root / MARKER_NAME).exists()
    assert not backup_dir.exists()
    assert tracker.backup_dir is None
    assert tracker.rollback_errors == ()


def test_temp_backup_tracker_commit_cleans_marker_and_backup_dir(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    target = root / "file.txt"
    target.write_bytes(b"before\n")

    tracker = RollbackTracker(root, watch_scopes=(), temp_backups=True)
    tracker.start()
    tracker.backup(target)
    backup_dir = tracker.backup_dir
    assert backup_dir is not None
    assert backup_dir.is_dir()
    assert (root / MARKER_NAME).is_file()

    target.write_bytes(b"after\n")
    tracker.commit()

    assert target.read_bytes() == b"after\n"
    assert not (root / MARKER_NAME).exists()
    assert not backup_dir.exists()
    assert tracker.backup_dir is None


def test_temp_backup_tracker_rejects_symlinks_on_backup_and_restore(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    outside_secret = outside / "secret.txt"
    outside_secret.write_bytes(b"outside secret\n")
    outside_dir_file = outside / "dir_secret.txt"
    outside_dir_file.write_bytes(b"outside dir\n")

    leaf_link = root / "leaf_link.txt"
    _symlink_or_skip(leaf_link, outside_secret)
    dir_link = root / "dir_link"
    _symlink_or_skip(dir_link, outside, target_is_directory=True)

    real_file = root / "real.txt"
    real_file.write_bytes(b"real original\n")
    real_sub = root / "sub"
    real_sub.mkdir()
    nested_file = real_sub / "nested.txt"
    nested_file.write_bytes(b"nested original\n")

    tracker = RollbackTracker(root, watch_scopes=(), temp_backups=True)
    tracker.start()
    # Backing up leaf symlink or through symlinked directory must be rejected (no snapshot).
    tracker.backup(leaf_link)
    tracker.backup(dir_link / "dir_secret.txt")
    assert tracker.backup_dir is None

    # Back up legitimate files, then replace them with symlinks before rollback.
    tracker.backup(real_file)
    tracker.backup(nested_file)
    backup_dir = tracker.backup_dir
    assert backup_dir is not None

    real_file.unlink()
    _symlink_or_skip(real_file, outside_secret)
    nested_file.unlink()
    real_sub.rmdir()
    _symlink_or_skip(real_sub, outside, target_is_directory=True)

    assert tracker.rollback() is False
    assert outside_secret.read_bytes() == b"outside secret\n"
    assert outside_dir_file.read_bytes() == b"outside dir\n"
    assert (root / MARKER_NAME).is_file()
    assert backup_dir.is_dir()
    assert len(tracker.rollback_errors) == 2

    # Clean up preserved temp backup dir after assertions.
    reposeed.rollback._remove_tree(backup_dir)
