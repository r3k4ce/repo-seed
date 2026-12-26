"""Three-way line merge using ``git merge-file`` with a stdlib ``difflib`` fallback."""

import difflib
import shutil
import subprocess
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from reposeed.render import normalize_lf


@dataclass(frozen=True)
class MergeResult:
    """Outcome of a three-way merge across ``(baseline, local, upstream)``."""

    merged: str
    has_conflicts: bool


@dataclass(frozen=True)
class _Edit:
    start: int
    end: int
    lines: tuple[str, ...]


def _extract_edits(base_lines: Sequence[str], other_lines: Sequence[str]) -> list[_Edit]:
    matcher = difflib.SequenceMatcher(None, base_lines, other_lines, autojunk=False)
    edits: list[_Edit] = []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag != "equal":
            edits.append(_Edit(start=i1, end=i2, lines=tuple(other_lines[j1:j2])))
    return edits


def _overlaps(edit: _Edit, cluster_start: int, cluster_end: int) -> bool:
    if cluster_start == cluster_end:
        return edit.start == cluster_start and edit.end == cluster_end
    if edit.start == edit.end:
        return cluster_start < edit.start < cluster_end
    return edit.start < cluster_end


def _collect_cluster(
    local_edits: Sequence[_Edit],
    upstream_edits: Sequence[_Edit],
    li: int,
    ui: int,
) -> tuple[int, int, list[_Edit], list[_Edit], int, int]:
    has_local = li < len(local_edits)
    has_upstream = ui < len(upstream_edits)
    if has_local and (not has_upstream or local_edits[li].start <= upstream_edits[ui].start):
        first = local_edits[li]
        cluster_start, cluster_end = first.start, first.end
        local_cluster = [first]
        upstream_cluster: list[_Edit] = []
        li += 1
    else:
        first = upstream_edits[ui]
        cluster_start, cluster_end = first.start, first.end
        local_cluster = []
        upstream_cluster = [first]
        ui += 1

    changed = True
    while changed:
        changed = False
        while li < len(local_edits) and _overlaps(local_edits[li], cluster_start, cluster_end):
            edit = local_edits[li]
            local_cluster.append(edit)
            cluster_end = max(cluster_end, edit.end)
            li += 1
            changed = True
        while ui < len(upstream_edits) and _overlaps(
            upstream_edits[ui], cluster_start, cluster_end
        ):
            edit = upstream_edits[ui]
            upstream_cluster.append(edit)
            cluster_end = max(cluster_end, edit.end)
            ui += 1
            changed = True

    return cluster_start, cluster_end, local_cluster, upstream_cluster, li, ui


def _apply_cluster_edits(
    base_lines: Sequence[str],
    cluster_start: int,
    cluster_end: int,
    edits: Sequence[_Edit],
) -> list[str]:
    result: list[str] = []
    cursor = cluster_start
    for edit in edits:
        result.extend(base_lines[cursor : edit.start])
        result.extend(edit.lines)
        cursor = edit.end
    result.extend(base_lines[cursor:cluster_end])
    return result


def _ensure_newline(lines: list[str]) -> list[str]:
    if lines and not lines[-1].endswith("\n"):
        return [*lines[:-1], f"{lines[-1]}\n"]
    return lines


def _format_conflict(local_chunk: list[str], upstream_chunk: list[str]) -> list[str]:
    return [
        "<<<<<<< local\n",
        *_ensure_newline(local_chunk),
        "=======\n",
        *_ensure_newline(upstream_chunk),
        ">>>>>>> template\n",
    ]


def merge_three_way_python(baseline: str, local: str, upstream: str) -> MergeResult:
    """Pure-Python line-based three-way merge using ``difflib.SequenceMatcher``."""
    base_lines = normalize_lf(baseline).splitlines(keepends=True)
    local_lines = normalize_lf(local).splitlines(keepends=True)
    upstream_lines = normalize_lf(upstream).splitlines(keepends=True)

    local_edits = _extract_edits(base_lines, local_lines)
    upstream_edits = _extract_edits(base_lines, upstream_lines)

    out: list[str] = []
    pos = 0
    li = 0
    ui = 0
    has_conflicts = False

    while li < len(local_edits) or ui < len(upstream_edits):
        c_start, c_end, l_cluster, u_cluster, li, ui = _collect_cluster(
            local_edits, upstream_edits, li, ui
        )
        out.extend(base_lines[pos:c_start])
        local_chunk = _apply_cluster_edits(base_lines, c_start, c_end, l_cluster)
        upstream_chunk = _apply_cluster_edits(base_lines, c_start, c_end, u_cluster)

        if not u_cluster:
            out.extend(local_chunk)
        elif not l_cluster:
            out.extend(upstream_chunk)
        elif local_chunk == upstream_chunk:
            out.extend(local_chunk)
        else:
            has_conflicts = True
            out.extend(_format_conflict(local_chunk, upstream_chunk))
        pos = c_end

    out.extend(base_lines[pos:])
    return MergeResult(merged="".join(out), has_conflicts=has_conflicts)


def _merge_with_git(git: str, baseline: str, local: str, upstream: str) -> MergeResult | None:
    try:
        with tempfile.TemporaryDirectory(prefix="reposeed-merge-") as tmp_dir:
            tmp = Path(tmp_dir)
            base_file = tmp / "baseline"
            local_file = tmp / "local"
            upstream_file = tmp / "template"
            base_file.write_bytes(normalize_lf(baseline).encode("utf-8"))
            local_file.write_bytes(normalize_lf(local).encode("utf-8"))
            upstream_file.write_bytes(normalize_lf(upstream).encode("utf-8"))

            completed = subprocess.run(
                [
                    git,
                    "merge-file",
                    "-p",
                    "-L",
                    "local",
                    "-L",
                    "baseline",
                    "-L",
                    "template",
                    str(local_file),
                    str(base_file),
                    str(upstream_file),
                ],
                check=False,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
    except OSError:
        return None

    if completed.returncode < 0 or completed.returncode >= 128:
        return None
    return MergeResult(
        merged=normalize_lf(completed.stdout),
        has_conflicts=completed.returncode > 0,
    )


def merge_three_way(baseline: str, local: str, upstream: str) -> MergeResult:
    """Merge ``local`` and ``upstream`` against ``baseline``.

    Uses ``git merge-file -p`` when ``git`` is available on ``PATH``, falling back
    to :func:`merge_three_way_python`.
    """
    norm_base = normalize_lf(baseline)
    norm_local = normalize_lf(local)
    norm_upstream = normalize_lf(upstream)

    if norm_local == norm_upstream:
        return MergeResult(merged=norm_local, has_conflicts=False)
    if norm_local == norm_base:
        return MergeResult(merged=norm_upstream, has_conflicts=False)
    if norm_upstream == norm_base:
        return MergeResult(merged=norm_local, has_conflicts=False)

    git = shutil.which("git")
    if git is not None:
        git_result = _merge_with_git(git, norm_base, norm_local, norm_upstream)
        if git_result is not None:
            return git_result

    return merge_three_way_python(norm_base, norm_local, norm_upstream)


def format_reject_patch(path: str, baseline: str, upstream: str) -> str:
    """Return a unified diff of the upstream delta for ``--conflict rej``."""
    diff_lines = list(
        difflib.unified_diff(
            normalize_lf(baseline).splitlines(keepends=True),
            normalize_lf(upstream).splitlines(keepends=True),
            fromfile=f"a/{path}",
            tofile=f"b/{path}",
        )
    )
    return "".join(diff_lines)
