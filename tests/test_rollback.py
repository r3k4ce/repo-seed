import json
from pathlib import Path

import pytest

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
