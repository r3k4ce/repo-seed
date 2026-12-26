"""Unit tests for the three-way merge engine (git merge-file and stdlib fallback)."""

import pytest

import reposeed.merge
from reposeed.merge import format_reject_patch, merge_three_way, merge_three_way_python


@pytest.mark.parametrize("git_available", [True, False])
def test_merge_fast_paths_and_non_overlapping_edits(
    monkeypatch: pytest.MonkeyPatch, git_available: bool
) -> None:
    if not git_available:
        monkeypatch.setattr(reposeed.merge.shutil, "which", lambda _name: None)

    base = "line1\nline2\nline3\nline4\n"

    # Identical edits on both sides resolve cleanly without conflict.
    same = "line1\nchanged\nline3\nline4\n"
    res_same = merge_three_way(base, same, same)
    assert not res_same.has_conflicts
    assert res_same.merged == same

    # Upstream-only change.
    up_only = "line1\nline2\nline3\nupstream4\n"
    res_up = merge_three_way(base, base, up_only)
    assert not res_up.has_conflicts
    assert res_up.merged == up_only

    # Local-only change.
    local_only = "local1\nline2\nline3\nline4\n"
    res_local = merge_three_way(base, local_only, base)
    assert not res_local.has_conflicts
    assert res_local.merged == local_only

    # Non-overlapping local + upstream edits merge cleanly.
    res_both = merge_three_way(base, local_only, up_only)
    assert not res_both.has_conflicts
    assert res_both.merged == "local1\nline2\nline3\nupstream4\n"


@pytest.mark.parametrize("git_available", [True, False])
def test_merge_overlapping_edits_emit_conflict_markers(
    monkeypatch: pytest.MonkeyPatch, git_available: bool
) -> None:
    if not git_available:
        monkeypatch.setattr(reposeed.merge.shutil, "which", lambda _name: None)

    base = "a\nb\nc\n"
    local = "a\nlocal_b\nc\n"
    upstream = "a\nupstream_b\nc\n"

    res = merge_three_way(base, local, upstream)
    assert res.has_conflicts
    assert "<<<<<<< local\n" in res.merged
    assert "local_b\n" in res.merged
    assert "=======\n" in res.merged
    assert "upstream_b\n" in res.merged
    assert ">>>>>>> template\n" in res.merged


def test_python_merge_handles_identical_and_conflicting_insertions() -> None:
    base = "a\nc\n"
    local = "a\nlocal_ins\nc\n"
    upstream = "a\nup_ins\nc\n"

    conflict = merge_three_way_python(base, local, upstream)
    assert conflict.has_conflicts
    assert "local_ins\n" in conflict.merged
    assert "up_ins\n" in conflict.merged

    # Identical insertions resolve cleanly.
    clean = merge_three_way_python(base, local, local)
    assert not clean.has_conflicts
    assert clean.merged == local


def test_format_reject_patch_renders_upstream_unified_diff() -> None:
    patch = format_reject_patch("scripts/check.py", "a = 1\nb = 2\n", "a = 1\nb = 3\n")
    assert "--- a/scripts/check.py" in patch
    assert "+++ b/scripts/check.py" in patch
    assert "-b = 2" in patch
    assert "+b = 3" in patch
