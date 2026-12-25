"""Guarded template and metadata updates for scaffolded repositories."""

import shutil
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

import reposeed.check
from reposeed.check import CheckReport, FileDrift
from reposeed.create import build_context
from reposeed.merge import format_reject_patch, merge_three_way
from reposeed.metadata import (
    METADATA_FILE,
    SCHEMA_VERSION,
    Metadata,
    normalize_write_text,
    profile_file_baselines,
    profile_versions,
    write_metadata,
)
from reposeed.profiles import (
    PIN_PACKAGES,
    PROFILES,
    FileSpec,
    Profile,
    include_file,
    uses_docker,
    uses_playwright,
)
from reposeed.render import append_file, normalize_lf, read_template, render, write_file

ActionKind = Literal["create", "overwrite", "merge", "keep", "replace_block", "conflict"]
ConflictMode = Literal["inline", "rej", "skip"]
CONFLICT_MODES: tuple[ConflictMode, ...] = ("inline", "rej", "skip")


class UpdateError(Exception):
    """A user-facing error that prevents ``reposeed update`` from proceeding."""


@dataclass(frozen=True)
class UpdateOptions:
    """Options controlling ``reposeed update`` behavior."""

    only: tuple[str, ...] = ()
    dry_run: bool = False
    allow_dirty: bool = False
    force: bool = False
    conflict: ConflictMode = "inline"
    sync_deps: bool = True


@dataclass(frozen=True)
class UvSyncCommand:
    """One ``uv add`` command planned to synchronize changed Python pins."""

    cwd_rel: str
    command: tuple[str, ...]
    pins: tuple[str, ...]


@dataclass(frozen=True)
class FileAction:
    """One planned or applied file operation during ``reposeed update``."""

    path: str
    mode: Literal["write", "append"]
    kind: ActionKind
    content: str
    reason: str = ""
    conflict_mode: ConflictMode | None = None
    reject_content: str = ""


def _empty_versions() -> dict[str, str]:
    return {}


@dataclass(frozen=True)
class UpdatePlan:
    """Complete plan computed for ``reposeed update``."""

    report: CheckReport
    actions: tuple[FileAction, ...]
    refresh_metadata: bool
    partial: bool
    uv_syncs: tuple[UvSyncCommand, ...] = ()
    sync_deps: bool = True
    skipped_uv_pins: tuple[str, ...] = ()
    target_versions: Mapping[str, str] = field(default_factory=_empty_versions)

    @property
    def conflicts(self) -> tuple[FileAction, ...]:
        return tuple(action for action in self.actions if action.kind == "conflict")

    @property
    def has_changes(self) -> bool:
        return bool(
            any(action.kind != "keep" for action in self.actions)
            or self.uv_syncs
            or self.refresh_metadata
        )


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


def _run_uv_command(command: Sequence[str], cwd: Path) -> None:
    """Invoke a ``uv`` command without a shell, raising ``UpdateError`` on failure."""
    uv = shutil.which("uv")
    if uv is None:
        raise UpdateError("'uv' was not found on PATH. Install uv or pass --no-sync-deps.")
    try:
        completed = subprocess.run(
            [uv, *command[1:]],
            cwd=cwd,
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except OSError as error:
        raise UpdateError(f"Could not run '{' '.join(command)}': {error}") from error
    if completed.returncode != 0:
        detail = completed.stderr.strip() or completed.stdout.strip()
        suffix = detail or f"exit code {completed.returncode}"
        raise UpdateError(f"Failed to sync dependencies ({' '.join(command)}): {suffix}")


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
            conflict_mode="skip",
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
            conflict_mode="skip",
        )
    return FileAction(
        path=drift.path,
        mode="append",
        kind="replace_block",
        content=replaced,
    )


def _plan_merge_conflict(drift: FileDrift, merged: str, conflict: ConflictMode) -> FileAction:
    if conflict == "inline":
        return FileAction(
            path=drift.path,
            mode="write",
            kind="conflict",
            content=merged,
            reason="merge conflict (inline markers)",
            conflict_mode="inline",
        )
    if conflict == "rej":
        baseline = drift.baseline or ""
        rej_patch = format_reject_patch(drift.path, baseline, drift.expected)
        return FileAction(
            path=drift.path,
            mode="write",
            kind="conflict",
            content="",
            reason=f"merge conflict (wrote {drift.path}.rej)",
            conflict_mode="rej",
            reject_content=rej_patch,
        )
    return FileAction(
        path=drift.path,
        mode="write",
        kind="conflict",
        content="",
        reason="merge conflict (skipped)",
        conflict_mode="skip",
    )


def _plan_unknown_baseline_write(
    drift: FileDrift,
    spec: FileSpec | None,
    recorded_context: Mapping[str, str],
) -> FileAction:
    if spec is not None:
        recorded_rendered = render(
            read_template(spec.template), recorded_context, source=spec.template
        )
        if drift.actual == normalize_write_text(recorded_rendered):
            return FileAction(
                path=drift.path,
                mode="write",
                kind="overwrite",
                content=drift.expected,
            )
    return FileAction(
        path=drift.path,
        mode="write",
        kind="conflict",
        content="",
        reason="locally modified with no stored baseline; inspect diff or pass --force",
        conflict_mode="skip",
    )


def _plan_write_drift(
    drift: FileDrift,
    spec: FileSpec | None,
    recorded_context: Mapping[str, str],
    *,
    force: bool,
    conflict: ConflictMode,
) -> FileAction:
    if drift.status == "missing":
        return FileAction(path=drift.path, mode="write", kind="create", content=drift.expected)
    if force:
        return FileAction(path=drift.path, mode="write", kind="overwrite", content=drift.expected)
    if drift.change_kind == "local_only":
        return FileAction(
            path=drift.path,
            mode="write",
            kind="keep",
            content="",
            reason="local edits preserved (upstream unchanged)",
        )
    if drift.change_kind == "upstream_only":
        return FileAction(path=drift.path, mode="write", kind="overwrite", content=drift.expected)
    if drift.change_kind == "both_changed" and drift.baseline is not None:
        result = merge_three_way(drift.baseline, drift.actual, drift.expected)
        if not result.has_conflicts:
            return FileAction(path=drift.path, mode="write", kind="merge", content=result.merged)
        return _plan_merge_conflict(drift, result.merged, conflict)
    return _plan_unknown_baseline_write(drift, spec, recorded_context)


def _plan_file_action(
    drift: FileDrift,
    specs_by_path: Mapping[str, FileSpec],
    recorded_context: Mapping[str, str],
    *,
    force: bool,
    conflict: ConflictMode,
) -> FileAction:
    spec = specs_by_path.get(drift.path)
    if drift.mode == "append":
        return _plan_append_drift(drift, spec, recorded_context)
    return _plan_write_drift(drift, spec, recorded_context, force=force, conflict=conflict)


def _plan_uv_syncs(
    profile: Profile,
    report: CheckReport,
    current_versions: Mapping[str, str],
    *,
    has_conflicts: bool,
    options: UpdateOptions,
) -> tuple[tuple[UvSyncCommand, ...], tuple[str, ...], dict[str, str]]:
    uv_add_pins = {pin for add in profile.uv_adds for pin in add.pins}
    changed_keys = {delta.key for delta in report.pin_deltas if delta.current is not None}
    changed_uv_pins = tuple(sorted(changed_keys & uv_add_pins))
    target_versions = dict(current_versions)

    if options.only or not changed_uv_pins:
        return (), (), target_versions

    if not options.sync_deps:
        for pin in uv_add_pins:
            if pin in report.metadata.versions:
                target_versions[pin] = report.metadata.versions[pin]
        return (), changed_uv_pins, target_versions

    if has_conflicts:
        return (), (), target_versions

    cwd_rel = "backend" if profile.layout == "split" else "."
    commands: list[UvSyncCommand] = []
    for add in profile.uv_adds:
        group_pins = tuple(pin for pin in add.pins if pin in changed_keys)
        if not group_pins:
            continue
        specs = tuple(f"{PIN_PACKAGES[pin]}=={current_versions[pin]}" for pin in group_pins)
        cmd = ("uv", "add", "--dev", *specs) if add.dev else ("uv", "add", *specs)
        commands.append(UvSyncCommand(cwd_rel=cwd_rel, command=cmd, pins=group_pins))
    return tuple(commands), (), target_versions


def plan_update(root: Path, options: UpdateOptions | None = None) -> UpdatePlan:
    """Compute planned file updates, conflicts, pin syncs, and metadata refresh for ``root``."""
    opts = options or UpdateOptions()
    report = reposeed.check.inspect_repo(root, only=opts.only, include_starter=opts.force)
    metadata = report.metadata
    profile = PROFILES[metadata.profile]
    current_versions = reposeed.check.bundled_versions()

    current_context = build_context(profile, metadata.options, current_versions)
    recorded_versions = {**current_versions, **metadata.versions}
    recorded_context = build_context(profile, metadata.options, recorded_versions)
    specs_by_path = _active_specs_by_path(profile, metadata, current_context)

    actions = tuple(
        _plan_file_action(
            drift,
            specs_by_path,
            recorded_context,
            force=opts.force,
            conflict=opts.conflict,
        )
        for drift in report.file_drifts
    )
    has_conflicts = any(action.kind == "conflict" for action in actions)
    partial = bool(opts.only)
    uv_syncs, skipped_uv_pins, target_versions = _plan_uv_syncs(
        profile,
        report,
        current_versions,
        has_conflicts=has_conflicts,
        options=opts,
    )

    target_profile_versions = profile_versions(profile, metadata.options, target_versions)
    target_baselines = profile_file_baselines(
        profile, metadata.options, current_versions, context=current_context
    )
    metadata_changed = bool(
        target_profile_versions != metadata.versions
        or metadata.reposeed_version != report.current_version
        or metadata.schema_version != SCHEMA_VERSION
        or target_baselines != metadata.files
    )
    refresh_metadata = not partial and not has_conflicts and metadata_changed
    return UpdatePlan(
        report=report,
        actions=actions,
        refresh_metadata=refresh_metadata,
        partial=partial,
        uv_syncs=uv_syncs,
        sync_deps=opts.sync_deps,
        skipped_uv_pins=skipped_uv_pins,
        target_versions=target_versions,
    )


def apply_update(root: Path, plan: UpdatePlan) -> None:
    """Apply planned file actions, ``uv add`` pin syncs, and metadata refresh to ``root``."""
    for action in plan.actions:
        if action.kind == "keep":
            continue
        if action.kind == "conflict":
            if action.conflict_mode == "inline" and action.content:
                write_file(root / action.path, action.content, root=root)
            elif action.conflict_mode == "rej" and action.reject_content:
                write_file(root / f"{action.path}.rej", action.reject_content, root=root)
            continue
        target = root / action.path
        if action.mode == "append" and action.kind == "create":
            append_file(target, action.content, root=root)
        else:
            write_file(target, action.content, root=root)

    for sync in plan.uv_syncs:
        sync_cwd = root if sync.cwd_rel == "." else root / sync.cwd_rel
        _run_uv_command(sync.command, sync_cwd)

    if plan.refresh_metadata:
        metadata = plan.report.metadata
        profile = PROFILES[metadata.profile]
        versions_to_record = plan.target_versions or reposeed.check.bundled_versions()
        current_versions = reposeed.check.bundled_versions()
        current_context = build_context(profile, metadata.options, current_versions)
        write_metadata(
            root,
            profile,
            metadata.options,
            versions_to_record,
            context=current_context,
        )


def _action_label(action: FileAction, *, dry_run: bool) -> str:
    if action.kind == "conflict":
        if action.conflict_mode == "inline":
            return "conflict (inline)" if dry_run else "conflict (markers written)"
        if action.conflict_mode == "rej":
            return "conflict (rej)" if dry_run else "conflict (wrote .rej)"
        return "conflict (skip)" if dry_run else "conflict (skipped)"
    labels: dict[ActionKind, tuple[str, str]] = {
        "create": ("create", "created"),
        "overwrite": ("overwrite", "updated"),
        "merge": ("merge", "merged"),
        "keep": ("keep", "kept"),
        "replace_block": ("update (append block)", "updated (append block)"),
        "conflict": ("conflict (skip)", "conflict (skipped)"),
    }
    return labels[action.kind][0 if dry_run else 1]


def _format_uv_sync_lines(plan: UpdatePlan, *, dry_run: bool) -> list[str]:
    lines: list[str] = []
    if plan.uv_syncs:
        lines.append("")
        lines.append("Planned dependency sync:" if dry_run else "Dependency sync:")
        for sync in plan.uv_syncs:
            location = "" if sync.cwd_rel == "." else f" (in {sync.cwd_rel})"
            lines.append(f"  {' '.join(sync.command)}{location}")
    elif plan.skipped_uv_pins:
        pins_str = ", ".join(plan.skipped_uv_pins)
        lines.append("")
        lines.append(
            f"Dependency sync skipped (--no-sync-deps): left recorded pins unchanged ({pins_str})."
        )
    return lines


def _format_metadata_lines(plan: UpdatePlan, *, dry_run: bool) -> list[str]:
    report = plan.report
    lines: list[str] = []
    if plan.refresh_metadata:
        verb = "refresh" if dry_run else "refreshed"
        lines.append("")
        lines.append(f"Metadata ({METADATA_FILE}):")
        if report.metadata.schema_version != SCHEMA_VERSION:
            lines.append(f"  schema_version: {report.metadata.schema_version} -> {SCHEMA_VERSION}")
        if report.metadata.reposeed_version != report.current_version:
            lines.append(
                f"  reposeed_version: {report.metadata.reposeed_version} "
                f"-> {report.current_version}"
            )
        skipped = set(plan.skipped_uv_pins)
        for delta in report.pin_deltas:
            if delta.key in skipped:
                continue
            recorded = delta.recorded or "<none>"
            current = delta.current or "<removed>"
            lines.append(f"  {delta.key}: {recorded} -> {current}")
        lines.append(f"  {verb}  {METADATA_FILE}")
    elif plan.conflicts and not plan.partial:
        lines.append("")
        lines.append(f"Metadata ({METADATA_FILE}): kept unchanged due to unresolved conflicts.")
    elif plan.partial and plan.actions:
        lines.append("")
        lines.append(f"Metadata ({METADATA_FILE}): kept unchanged (partial update with --only).")
    return lines


def format_update_plan(plan: UpdatePlan, *, dry_run: bool) -> str:
    """Format a human-readable summary of planned or applied updates."""
    if not (plan.actions or plan.uv_syncs or plan.refresh_metadata or plan.skipped_uv_pins):
        return "Already up to date."

    lines: list[str] = []
    if dry_run:
        lines.append("Dry run: no files will be modified.")
    else:
        lines.append("Applying template updates:")

    if plan.actions:
        lines.append("")
        lines.append("Planned file changes:" if dry_run else "Files:")
        for action in plan.actions:
            label = _action_label(action, dry_run=dry_run)
            if action.reason:
                lines.append(f"  {label}  {action.path}: {action.reason}")
            else:
                lines.append(f"  {label}  {action.path}")

    lines.extend(_format_uv_sync_lines(plan, dry_run=dry_run))
    lines.extend(_format_metadata_lines(plan, dry_run=dry_run))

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
    opts = options or UpdateOptions()
    plan = plan_update(root, opts)
    if not opts.dry_run and not opts.allow_dirty:
        ensure_clean_git_tree(root)
    if not opts.dry_run and plan.has_changes:
        apply_update(root, plan)
    print(format_update_plan(plan, dry_run=opts.dry_run))
    return 1 if plan.conflicts else 0
