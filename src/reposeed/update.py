"""Guarded template and metadata updates for scaffolded repositories."""

import shutil
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import reposeed.check
from reposeed.check import CheckReport, FileDrift, format_excluded_lines
from reposeed.create import build_context
from reposeed.metadata import (
    METADATA_FILE,
    Metadata,
    normalize_exclude_patterns,
    write_metadata,
)
from reposeed.profiles import (
    PROFILES,
    FileSpec,
    Profile,
    include_file,
    uses_docker,
    uses_playwright,
)
from reposeed.render import append_file, normalize_lf, read_template, render, write_file

ActionKind = Literal["create", "overwrite", "replace_block", "conflict"]


class UpdateError(Exception):
    """A user-facing error that prevents ``reposeed update`` from proceeding."""


@dataclass(frozen=True)
class FileAction:
    """One planned or applied file operation during ``reposeed update``."""

    path: str
    mode: Literal["write", "append"]
    kind: ActionKind
    content: str
    reason: str = ""


@dataclass(frozen=True)
class UpdateOptions:
    """Options controlling ``reposeed update`` execution."""

    only: tuple[str, ...] = ()
    exclude: tuple[str, ...] = ()
    save_exclude: bool = False
    dry_run: bool = False
    allow_dirty: bool = False


@dataclass(frozen=True)
class UpdatePlan:
    """Complete plan computed for ``reposeed update``."""

    report: CheckReport
    actions: tuple[FileAction, ...]
    refresh_metadata: bool
    partial: bool
    persisted_exclude: tuple[str, ...] = ()
    added_exclude: tuple[str, ...] = ()
    partial_flags: tuple[str, ...] = ()

    @property
    def conflicts(self) -> tuple[FileAction, ...]:
        return tuple(action for action in self.actions if action.kind == "conflict")

    @property
    def has_changes(self) -> bool:
        return bool(self.actions or self.refresh_metadata)


def _has_git_repo(root: Path) -> bool:
    """Return True if ``root`` contains a real git repository or worktree."""
    git_path = root / ".git"
    if git_path.is_file():
        return True
    return git_path.is_dir() and (git_path / "HEAD").is_file()


def ensure_clean_git_tree(root: Path) -> None:
    """Abort if ``root`` is a git repository with uncommitted changes."""
    if not _has_git_repo(root):
        return
    git = shutil.which("git")
    if git is None:
        return
    try:
        completed = subprocess.run(
            [git, "status", "--porcelain"],
            cwd=root,
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except OSError as error:
        raise UpdateError(
            f"Could not run git to check working tree cleanliness: {error}"
        ) from error
    if completed.returncode != 0:
        detail = completed.stderr.strip() or f"exit code {completed.returncode}"
        raise UpdateError(f"Failed to check git status: {detail}")
    if completed.stdout.strip():
        raise UpdateError(
            "Working tree has uncommitted git changes. "
            "Commit or stash them first, or pass --allow-dirty."
        )


def _replace_block(actual: str, old_block: str, new_block: str) -> str | None:
    """Replace ``old_block`` on full line boundaries with ``new_block`` if found once."""
    haystack = actual.rstrip("\n").split("\n")
    needle = old_block.rstrip("\n").split("\n")
    replacement = new_block.rstrip("\n").split("\n")
    if not needle or len(needle) > len(haystack):
        return None
    matches = [
        index
        for index in range(len(haystack) - len(needle) + 1)
        if haystack[index : index + len(needle)] == needle
    ]
    if len(matches) != 1:
        return None
    start = matches[0]
    updated = [*haystack[:start], *replacement, *haystack[start + len(needle) :]]
    return "\n".join(updated) + "\n"


def _active_specs_by_path(
    profile: Profile,
    metadata: Metadata,
    context: Mapping[str, str],
) -> dict[str, FileSpec]:
    options = metadata.options
    playwright_enabled = uses_playwright(profile, options.playwright)
    docker_enabled = uses_docker(profile, options.docker)
    specs: dict[str, FileSpec] = {}
    for spec in profile.files:
        if not include_file(
            spec,
            no_github_actions=options.no_github_actions,
            playwright=playwright_enabled,
            docker=docker_enabled,
        ):
            continue
        rel_path = render(spec.dest, context, source=spec.dest)
        specs[rel_path] = spec
    return specs


def _plan_append_drift(
    drift: FileDrift,
    spec: FileSpec | None,
    recorded_context: Mapping[str, str],
) -> FileAction:
    if drift.status == "missing":
        return FileAction(
            path=drift.path,
            mode="append",
            kind="create",
            content=drift.expected,
        )
    if spec is None:
        return FileAction(
            path=drift.path,
            mode="append",
            kind="conflict",
            content="",
            reason="managed append template could not be resolved",
        )
    previous_rendered = render(read_template(spec.template), recorded_context, source=spec.template)
    previous_block = normalize_lf(previous_rendered).lstrip("\n").rstrip("\n") + "\n"
    replaced = _replace_block(drift.actual, previous_block, drift.expected)
    if replaced is None:
        return FileAction(
            path=drift.path,
            mode="append",
            kind="conflict",
            content="",
            reason="managed append block was modified locally or could not be matched",
        )
    return FileAction(
        path=drift.path,
        mode="append",
        kind="replace_block",
        content=replaced,
    )


def _plan_file_action(
    drift: FileDrift,
    specs_by_path: Mapping[str, FileSpec],
    recorded_context: Mapping[str, str],
) -> FileAction:
    if drift.mode == "append":
        return _plan_append_drift(drift, specs_by_path.get(drift.path), recorded_context)
    kind: ActionKind = "create" if drift.status == "missing" else "overwrite"
    return FileAction(
        path=drift.path,
        mode="write",
        kind=kind,
        content=drift.expected,
    )


def _resolve_persisted_exclude(
    existing: tuple[str, ...],
    cli_exclude: Sequence[str],
    *,
    save_exclude: bool,
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    if not save_exclude or not cli_exclude:
        return existing, ()
    normalized_cli = normalize_exclude_patterns(cli_exclude, source="--exclude")
    merged = normalize_exclude_patterns((*existing, *normalized_cli), source="--exclude")
    added = tuple(pattern for pattern in merged if pattern not in existing)
    return merged, added


def plan_update(
    root: Path,
    *,
    only: Sequence[str] = (),
    exclude: Sequence[str] = (),
    save_exclude: bool = False,
) -> UpdatePlan:
    """Compute planned file updates, conflicts, and metadata refresh for ``root``."""
    if save_exclude and exclude:
        normalize_exclude_patterns(exclude, source="--exclude")
    report = reposeed.check.inspect_repo(root, only=only, exclude=exclude)
    metadata = report.metadata
    profile = PROFILES[metadata.profile]
    current_versions = reposeed.check.bundled_versions()

    current_context = build_context(profile, metadata.options, current_versions)
    recorded_versions = {**current_versions, **metadata.versions}
    recorded_context = build_context(profile, metadata.options, recorded_versions)
    specs_by_path = _active_specs_by_path(profile, metadata, current_context)

    actions = tuple(
        _plan_file_action(drift, specs_by_path, recorded_context) for drift in report.file_drifts
    )
    persisted_exclude, added_exclude = _resolve_persisted_exclude(
        metadata.exclude, exclude, save_exclude=save_exclude
    )
    has_conflicts = any(action.kind == "conflict" for action in actions)
    partial_flags: list[str] = []
    if only:
        partial_flags.append("--only")
    if exclude and not save_exclude:
        partial_flags.append("--exclude")
    partial = bool(partial_flags)
    metadata_changed = bool(
        report.pin_deltas or metadata.reposeed_version != report.current_version or added_exclude
    )
    refresh_metadata = not partial and not has_conflicts and metadata_changed
    return UpdatePlan(
        report=report,
        actions=actions,
        refresh_metadata=refresh_metadata,
        partial=partial,
        persisted_exclude=persisted_exclude,
        added_exclude=added_exclude,
        partial_flags=tuple(partial_flags),
    )


def apply_update(root: Path, plan: UpdatePlan) -> None:
    """Apply all non-conflicting actions in ``plan`` to ``root``."""
    for action in plan.actions:
        if action.kind == "conflict":
            continue
        target = root / action.path
        if action.mode == "append" and action.kind == "create":
            append_file(target, action.content)
        else:
            write_file(target, action.content)

    if plan.refresh_metadata:
        metadata = plan.report.metadata
        profile = PROFILES[metadata.profile]
        write_metadata(
            root,
            profile,
            metadata.options,
            reposeed.check.bundled_versions(),
            exclude=plan.persisted_exclude,
        )


def _action_label(kind: ActionKind, *, dry_run: bool) -> str:
    labels: dict[ActionKind, tuple[str, str]] = {
        "create": ("create", "created"),
        "overwrite": ("overwrite", "updated"),
        "replace_block": ("update (append block)", "updated (append block)"),
        "conflict": ("conflict (skip)", "conflict (skipped)"),
    }
    return labels[kind][0 if dry_run else 1]


def _format_metadata_lines(plan: UpdatePlan, *, dry_run: bool) -> list[str]:
    report = plan.report
    lines: list[str] = []
    if plan.refresh_metadata:
        verb = "refresh" if dry_run else "refreshed"
        lines.append("")
        lines.append(f"Metadata ({METADATA_FILE}):")
        if report.metadata.reposeed_version != report.current_version:
            lines.append(
                f"  reposeed_version: {report.metadata.reposeed_version} "
                f"-> {report.current_version}"
            )
        for delta in report.pin_deltas:
            recorded = delta.recorded or "<none>"
            current = delta.current or "<removed>"
            lines.append(f"  {delta.key}: {recorded} -> {current}")
        lines.extend(f"  exclude: +{pattern}" for pattern in plan.added_exclude)
        lines.append(f"  {verb}  {METADATA_FILE}")
    elif plan.conflicts and not plan.partial:
        lines.append("")
        lines.append(f"Metadata ({METADATA_FILE}): kept unchanged due to unresolved conflicts.")
    elif plan.partial and plan.actions:
        flag_desc = "/".join(plan.partial_flags) if plan.partial_flags else "--only"
        lines.append("")
        lines.append(
            f"Metadata ({METADATA_FILE}): kept unchanged (partial update with {flag_desc})."
        )
    return lines


def format_update_plan(plan: UpdatePlan, *, dry_run: bool) -> str:
    """Format a human-readable summary of planned or applied updates."""
    if not plan.has_changes:
        lines = ["Already up to date."]
        lines.extend(format_excluded_lines(plan.report.excluded_files))
        return "\n".join(lines)

    lines: list[str] = []
    if dry_run:
        lines.append("Dry run: no files will be modified.")
    else:
        lines.append("Applying template updates:")

    if plan.actions:
        lines.append("")
        lines.append("Planned file changes:" if dry_run else "Files:")
        for action in plan.actions:
            label = _action_label(action.kind, dry_run=dry_run)
            if action.reason:
                lines.append(f"  {label}  {action.path}: {action.reason}")
            else:
                lines.append(f"  {label}  {action.path}")

    lines.extend(_format_metadata_lines(plan, dry_run=dry_run))
    lines.extend(format_excluded_lines(plan.report.excluded_files))

    if plan.conflicts:
        count = len(plan.conflicts)
        noun = "conflict" if count == 1 else "conflicts"
        lines.append("")
        lines.append(
            f"Finished with {count} unresolved {noun}. Resolve them manually and re-run "
            "reposeed update."
        )

    return "\n".join(lines)


def run_update(root: Path, options: UpdateOptions | None = None) -> int:
    """Execute ``reposeed update`` and return exit status 0 (ok) or 1 (conflicts)."""
    opts = UpdateOptions() if options is None else options
    plan = plan_update(
        root,
        only=opts.only,
        exclude=opts.exclude,
        save_exclude=opts.save_exclude,
    )
    if not opts.dry_run and not opts.allow_dirty:
        ensure_clean_git_tree(root)
    if not opts.dry_run and plan.has_changes:
        apply_update(root, plan)
    print(format_update_plan(plan, dry_run=opts.dry_run))
    return 1 if plan.conflicts else 0
