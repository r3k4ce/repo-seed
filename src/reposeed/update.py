"""Guarded template and metadata updates for scaffolded repositories."""

import re
import shutil
import subprocess
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Literal

import reposeed.check
from reposeed.check import CheckReport, FileDrift, format_excluded_lines, matches_any, matches_only
from reposeed.config import PYTHON_VERSION_RE
from reposeed.create import build_context
from reposeed.merge import format_reject_patch, merge_three_way
from reposeed.metadata import (
    METADATA_FILE,
    SCHEMA_VERSION,
    Metadata,
    delete_contained_file,
    normalize_exclude_patterns,
    normalize_write_text,
    profile_file_baselines,
    profile_versions,
    read_contained_bytes,
    write_metadata,
)
from reposeed.profiles import (
    PIN_PACKAGES,
    PROFILES,
    FileSpec,
    Profile,
    active_files,
    uses_docker,
    uses_playwright,
)
from reposeed.render import append_file, normalize_lf, read_template, render, write_file
from reposeed.rollback import RollbackTracker

if TYPE_CHECKING:
    from reposeed.cli import Options

ActionKind = Literal["create", "overwrite", "merge", "keep", "replace_block", "delete", "conflict"]
ConflictMode = Literal["inline", "rej", "skip"]
CONFLICT_MODES: tuple[ConflictMode, ...] = ("inline", "rej", "skip")
UpdateCleanupStatus = Literal["cleaned", "failed"]


class UpdateError(Exception):
    """A user-facing error that prevents ``reposeed update`` from proceeding."""


class UpdateRollbackError(Exception):
    """A failure that happened after ``reposeed update`` began mutating the repository."""

    def __init__(
        self,
        cause: BaseException,
        target: Path,
        *,
        cleanup_status: UpdateCleanupStatus,
        cleanup_error: OSError | None = None,
        backup_dir: Path | None = None,
    ) -> None:
        self.cause = cause
        self.target = target
        self.cleanup_status = cleanup_status
        self.cleanup_error = cleanup_error
        self.backup_dir = backup_dir
        super().__init__(str(cause))


@dataclass(frozen=True)
class UpdateOptions:
    """Options controlling ``reposeed update`` behavior."""

    only: tuple[str, ...] = ()
    exclude: tuple[str, ...] = ()
    save_exclude: bool = False
    dry_run: bool = False
    allow_dirty: bool = False
    force: bool = False
    conflict: ConflictMode = "inline"
    sync_deps: bool = True
    target_options: "Options | None" = None


@dataclass(frozen=True)
class UvSyncCommand:
    """One ``uv add`` command planned to synchronize changed Python pins."""

    cwd_rel: str
    command: tuple[str, ...]
    pins: tuple[str, ...]


@dataclass(frozen=True)
class OptionOverrides:
    """Mutable post-scaffold option overrides supplied to ``reposeed update``."""

    python: str | None = None
    type_mode: str | None = None
    version_format: str | None = None
    no_github_actions: bool | None = None
    playwright: bool | None = None

    @property
    def has_any(self) -> bool:
        return any(
            value is not None
            for value in (
                self.python,
                self.type_mode,
                self.version_format,
                self.no_github_actions,
                self.playwright,
            )
        )


@dataclass(frozen=True)
class OptionDelta:
    """Difference between a recorded option in ``.reposeed.json`` and the target option."""

    key: str
    recorded: str
    target: str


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
    target_options: "Options"
    option_deltas: tuple[OptionDelta, ...] = ()
    uv_syncs: tuple[UvSyncCommand, ...] = ()
    sync_deps: bool = True
    skipped_uv_pins: tuple[str, ...] = ()
    target_versions: Mapping[str, str] = field(default_factory=_empty_versions)
    persisted_exclude: tuple[str, ...] = ()
    added_exclude: tuple[str, ...] = ()
    partial_flags: tuple[str, ...] = ()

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


def _validate_target_options(profile: Profile, options: "Options") -> None:
    if not PYTHON_VERSION_RE.fullmatch(options.python):
        raise UpdateError(
            f"Invalid Python version {options.python!r} (expected format like 3.12 or 3.12.5)."
        )
    if options.playwright is not None and not profile.needs_node:
        raise UpdateError(
            "--playwright/--no-playwright only applies to profiles with a frontend (web, game)."
        )


def resolve_target_options(metadata: Metadata, overrides: OptionOverrides) -> "Options":
    """Merge validated mutable ``overrides`` onto ``metadata.options``."""
    profile = PROFILES[metadata.profile]
    base = metadata.options
    playwright = base.playwright
    if overrides.playwright is not None:
        if not profile.needs_node:
            playwright = overrides.playwright
        else:
            current_pw = uses_playwright(profile, base.playwright)
            if overrides.playwright != current_pw or base.playwright is not None:
                playwright = overrides.playwright

    target = replace(
        base,
        python=base.python if overrides.python is None else overrides.python,
        type_mode=base.type_mode if overrides.type_mode is None else overrides.type_mode,
        version_format=(
            base.version_format if overrides.version_format is None else overrides.version_format
        ),
        no_github_actions=(
            base.no_github_actions
            if overrides.no_github_actions is None
            else overrides.no_github_actions
        ),
        playwright=playwright,
    )
    _validate_target_options(profile, target)
    return target


def _format_option_bool(value: bool) -> str:
    return "true" if value else "false"


def _compute_option_deltas(
    profile: Profile,
    recorded: "Options",
    target: "Options",
) -> tuple[OptionDelta, ...]:
    deltas: list[OptionDelta] = []
    if recorded.python != target.python:
        deltas.append(OptionDelta("python", recorded.python, target.python))
    if recorded.type_mode != target.type_mode:
        deltas.append(OptionDelta("type_mode", recorded.type_mode, target.type_mode))
    if recorded.version_format != target.version_format:
        deltas.append(OptionDelta("version_format", recorded.version_format, target.version_format))
    if recorded.no_github_actions != target.no_github_actions:
        deltas.append(
            OptionDelta(
                "no_github_actions",
                _format_option_bool(recorded.no_github_actions),
                _format_option_bool(target.no_github_actions),
            )
        )
    if profile.needs_node:
        rec_pw = uses_playwright(profile, recorded.playwright)
        tgt_pw = uses_playwright(profile, target.playwright)
        if rec_pw != tgt_pw:
            deltas.append(
                OptionDelta(
                    "playwright",
                    _format_option_bool(rec_pw),
                    _format_option_bool(tgt_pw),
                )
            )
    if profile.supports_docker:
        rec_docker = uses_docker(profile, recorded.docker)
        tgt_docker = uses_docker(profile, target.docker)
        if rec_docker != tgt_docker:
            deltas.append(
                OptionDelta(
                    "docker",
                    _format_option_bool(rec_docker),
                    _format_option_bool(tgt_docker),
                )
            )
    return tuple(deltas)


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


_TOML_HEADER_RE = re.compile(r"^\s*(\[\[?)\s*([^=\[\],#]+?)\s*(\]\]?)\s*(?:#.*)?$")


def _toml_table_name(line: str) -> str | None:
    match = _TOML_HEADER_RE.match(line)
    if match is None:
        return None
    open_brackets, raw_name, close_brackets = match.groups()
    if len(open_brackets) != len(close_brackets):
        return None
    parts = [part.strip() for part in raw_name.split(".")]
    if not all(parts):
        return None
    return ".".join(parts)


def _extract_toml_headers(text: str) -> set[str]:
    headers: set[str] = set()
    for line in text.splitlines():
        name = _toml_table_name(line)
        if name is not None:
            headers.add(name)
    return headers


def _reconcile_toml_append(actual: str, previous_block: str, expected: str) -> str:
    managed_headers = _extract_toml_headers(expected) | _extract_toml_headers(previous_block)
    kept_lines: list[str] = []
    skipping = False
    for line in actual.splitlines():
        header = _toml_table_name(line)
        if header is not None:
            skipping = header in managed_headers
        if not skipping:
            kept_lines.append(line)
    while kept_lines and not kept_lines[-1].strip():
        kept_lines.pop()
    expected_block = expected.lstrip("\n").rstrip("\n")
    if not kept_lines:
        return expected_block + "\n"
    return "\n".join(kept_lines) + "\n\n" + expected_block + "\n"


def _replace_boundary_span(actual: str, boundary_block: str, new_block: str) -> str | None:
    block_lines = [line for line in boundary_block.rstrip("\n").split("\n") if line.strip()]
    if len(block_lines) < 2:
        return None
    first_line, last_line = block_lines[0], block_lines[-1]
    haystack = actual.rstrip("\n").split("\n")
    starts = [i for i, line in enumerate(haystack) if line == first_line]
    ends = [i for i, line in enumerate(haystack) if line == last_line]
    if len(starts) != 1 or len(ends) != 1 or starts[0] > ends[0]:
        return None
    replacement = new_block.rstrip("\n").split("\n")
    updated = [*haystack[: starts[0]], *replacement, *haystack[ends[0] + 1 :]]
    return "\n".join(updated) + "\n"


def _reconcile_text_append(actual: str, previous_block: str, expected: str) -> str:
    for candidate in (previous_block, expected):
        if candidate:
            replaced = _replace_boundary_span(actual, candidate, expected)
            if replaced is not None:
                return replaced
    expected_block = expected.lstrip("\n").rstrip("\n")
    existing = actual.rstrip("\n")
    if not existing.strip():
        return expected_block + "\n"
    return existing + "\n\n" + expected_block + "\n"


def _active_specs_by_path(
    profile: Profile,
    options: "Options",
    context: Mapping[str, str],
) -> dict[str, FileSpec]:
    specs: dict[str, FileSpec] = {}
    for spec in active_files(profile, options):
        rel_path = render(spec.dest, context, source=spec.dest)
        specs[rel_path] = spec
    return specs


def _plan_deactivated_actions(
    root_real: Path,
    deactivated_specs: Mapping[str, FileSpec],
    recorded_context: Mapping[str, str],
    *,
    force: bool = False,
) -> list[FileAction]:
    actions: list[FileAction] = []
    for rel_path, spec in deactivated_specs.items():
        raw_bytes = read_contained_bytes(root_real, rel_path)
        if raw_bytes is None:
            continue
        actual = normalize_lf(raw_bytes.decode("utf-8", errors="replace"))
        rendered = render(read_template(spec.template), recorded_context, source=spec.template)
        expected = normalize_lf(rendered).rstrip("\n") + "\n"
        if force or actual == expected:
            actions.append(FileAction(path=rel_path, mode=spec.mode, kind="delete", content=""))
        else:
            actions.append(
                FileAction(
                    path=rel_path,
                    mode=spec.mode,
                    kind="conflict",
                    content="",
                    reason="deactivated conditional file was modified locally",
                    conflict_mode="skip",
                )
            )
    return actions


def _plan_append_drift(
    drift: FileDrift,
    spec: FileSpec | None,
    recorded_context: Mapping[str, str],
    *,
    force: bool = False,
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
        if not force:
            return FileAction(
                path=drift.path,
                mode="append",
                kind="conflict",
                content="",
                reason="managed append block was modified locally or could not be matched",
                conflict_mode="skip",
            )
        if drift.path.endswith(".toml"):
            replaced = _reconcile_toml_append(drift.actual, previous_block, drift.expected)
        else:
            replaced = _reconcile_text_append(drift.actual, previous_block, drift.expected)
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
        return _plan_append_drift(drift, spec, recorded_context, force=force)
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

    is_partial = bool(options.only) or bool(options.exclude and not options.save_exclude)
    if is_partial or not changed_uv_pins:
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


def plan_update(root: Path, options: UpdateOptions | None = None) -> UpdatePlan:
    """Compute planned file updates, conflicts, pin syncs, and metadata refresh for ``root``."""
    opts = options or UpdateOptions()
    if opts.target_options is not None and opts.target_options.profile in PROFILES:
        _validate_target_options(PROFILES[opts.target_options.profile], opts.target_options)
    if opts.save_exclude and opts.exclude:
        normalize_exclude_patterns(opts.exclude, source="--exclude")

    report = reposeed.check.inspect_repo(
        root,
        only=opts.only,
        exclude=opts.exclude,
        target_options=opts.target_options,
        include_starter=opts.force,
    )
    metadata = report.metadata
    profile = PROFILES[metadata.profile]
    effective_options = metadata.options if opts.target_options is None else opts.target_options
    _validate_target_options(profile, effective_options)

    current_versions = reposeed.check.bundled_versions()
    current_context = build_context(profile, effective_options, current_versions)
    recorded_versions = {**current_versions, **metadata.versions}
    recorded_context = build_context(profile, metadata.options, recorded_versions)

    current_specs = _active_specs_by_path(profile, effective_options, current_context)
    recorded_specs = _active_specs_by_path(profile, metadata.options, recorded_context)

    drift_actions = [
        _plan_file_action(
            drift,
            current_specs,
            recorded_context,
            force=opts.force,
            conflict=opts.conflict,
        )
        for drift in report.file_drifts
    ]
    effective_exclude = (*metadata.exclude, *opts.exclude)
    deactivated_specs = {
        rel_path: spec
        for rel_path, spec in recorded_specs.items()
        if rel_path not in current_specs
        and matches_only(rel_path, opts.only)
        and not matches_any(rel_path, effective_exclude)
    }
    deactivated_actions = _plan_deactivated_actions(
        root.resolve(strict=True),
        deactivated_specs,
        recorded_context,
        force=opts.force,
    )
    actions = (*drift_actions, *deactivated_actions)

    persisted_exclude, added_exclude = _resolve_persisted_exclude(
        metadata.exclude, opts.exclude, save_exclude=opts.save_exclude
    )
    option_deltas = _compute_option_deltas(profile, metadata.options, effective_options)
    has_conflicts = any(action.kind == "conflict" for action in actions)
    partial_flags: list[str] = []
    if opts.only:
        partial_flags.append("--only")
    if opts.exclude and not opts.save_exclude:
        partial_flags.append("--exclude")
    partial = bool(partial_flags)
    uv_syncs, skipped_uv_pins, target_versions = _plan_uv_syncs(
        profile,
        report,
        current_versions,
        has_conflicts=has_conflicts,
        options=opts,
    )

    target_profile_versions = profile_versions(profile, effective_options, target_versions)
    target_baselines = profile_file_baselines(
        profile, effective_options, current_versions, context=current_context
    )
    metadata_changed = bool(
        target_profile_versions != metadata.versions
        or option_deltas
        or metadata.reposeed_version != report.current_version
        or metadata.schema_version != SCHEMA_VERSION
        or target_baselines != metadata.files
        or added_exclude
    )
    refresh_metadata = not partial and not has_conflicts and metadata_changed
    return UpdatePlan(
        report=report,
        actions=actions,
        refresh_metadata=refresh_metadata,
        partial=partial,
        target_options=effective_options,
        option_deltas=option_deltas,
        uv_syncs=uv_syncs,
        sync_deps=opts.sync_deps,
        skipped_uv_pins=skipped_uv_pins,
        target_versions=target_versions,
        persisted_exclude=persisted_exclude,
        added_exclude=added_exclude,
        partial_flags=tuple(partial_flags),
    )


def _prepare_action_rollback(root: Path, action: FileAction, tracker: RollbackTracker) -> None:
    if action.kind == "keep":
        return
    if action.kind == "conflict":
        if action.conflict_mode == "inline" and action.content:
            target = root / action.path
            tracker.backup(target)
            tracker.register_path(target)
        elif action.conflict_mode == "rej" and action.reject_content:
            rej_target = root / f"{action.path}.rej"
            tracker.backup(rej_target)
            tracker.register_path(rej_target)
        return
    target = root / action.path
    tracker.backup(target)
    if action.kind != "delete":
        tracker.register_path(target)


def _prepare_update_transaction(root: Path, plan: UpdatePlan, tracker: RollbackTracker) -> None:
    """Snapshot all pre-existing targets and register newly created paths before mutation."""
    for action in plan.actions:
        _prepare_action_rollback(root, action, tracker)
    for sync in plan.uv_syncs:
        sync_cwd = root if sync.cwd_rel == "." else root / sync.cwd_rel
        for filename in ("pyproject.toml", "uv.lock"):
            dep_file = sync_cwd / filename
            tracker.backup(dep_file)
            tracker.register_path(dep_file)
    if plan.refresh_metadata:
        meta_path = root / METADATA_FILE
        tracker.backup(meta_path)
        tracker.register_path(meta_path)
    tracker.sync()


def _apply_file_actions(root: Path, root_real: Path, plan: UpdatePlan) -> None:
    for action in plan.actions:
        if action.kind == "keep":
            continue
        if action.kind == "conflict":
            if action.conflict_mode == "inline" and action.content:
                write_file(root / action.path, action.content, root=root)
            elif action.conflict_mode == "rej" and action.reject_content:
                write_file(root / f"{action.path}.rej", action.reject_content, root=root)
            continue
        if action.kind == "delete":
            delete_contained_file(root_real, action.path)
            continue
        target = root / action.path
        if action.mode == "append" and action.kind == "create":
            append_file(target, action.content, root=root)
        else:
            write_file(target, action.content, root=root)


def _apply_metadata_refresh(root: Path, plan: UpdatePlan) -> None:
    if not plan.refresh_metadata:
        return
    metadata = plan.report.metadata
    profile = PROFILES[metadata.profile]
    versions_to_record = plan.target_versions or reposeed.check.bundled_versions()
    current_versions = reposeed.check.bundled_versions()
    current_context = build_context(profile, plan.target_options, current_versions)
    write_metadata(
        root,
        profile,
        replace(plan.target_options, exclude=plan.persisted_exclude),
        versions_to_record,
        context=current_context,
    )


def apply_update(
    root: Path,
    plan: UpdatePlan,
    *,
    tracker: RollbackTracker | None = None,
) -> None:
    """Apply planned file actions, ``uv add`` pin syncs, and metadata refresh to ``root``."""
    root_real = root.resolve(strict=True)
    owns_tracker = tracker is None
    active_tracker = (
        RollbackTracker(root, watch_scopes=(), temp_backups=True) if tracker is None else tracker
    )
    if owns_tracker:
        active_tracker.start()
    try:
        _prepare_update_transaction(root, plan, active_tracker)
        _apply_file_actions(root, root_real, plan)
        for sync in plan.uv_syncs:
            sync_cwd = root if sync.cwd_rel == "." else root / sync.cwd_rel
            _run_uv_command(sync.command, sync_cwd)
        _apply_metadata_refresh(root, plan)
    except (UpdateError, OSError, KeyboardInterrupt):
        if owns_tracker:
            active_tracker.rollback()
        raise
    if owns_tracker:
        active_tracker.commit()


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
        "delete": ("delete", "deleted"),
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
        lines.extend(
            f"  options.{option_delta.key}: {option_delta.recorded} -> {option_delta.target}"
            for option_delta in plan.option_deltas
        )
        skipped = set(plan.skipped_uv_pins)
        for delta in report.pin_deltas:
            if delta.key in skipped:
                continue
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


def _dependency_reminder(plan: UpdatePlan) -> str | None:
    if plan.conflicts:
        return None
    synced_pins = {pin for sync in plan.uv_syncs for pin in sync.pins}
    skipped_pins = set(plan.skipped_uv_pins)
    remaining_pin_deltas = [
        delta
        for delta in plan.report.pin_deltas
        if delta.key not in synced_pins and delta.key not in skipped_pins
    ]
    python_changed = any(delta.key == "python" for delta in plan.option_deltas)
    if not remaining_pin_deltas and not python_changed:
        return None

    profile = PROFILES[plan.report.metadata.profile]
    commands: list[str] = []
    if python_changed or any(delta.key.startswith("PY_") for delta in remaining_pin_deltas):
        commands.append(
            "'uv --directory backend sync'" if profile.layout == "split" else "'uv sync'"
        )
    if any(delta.key.startswith("NPM_") for delta in remaining_pin_deltas):
        commands.append("'npm --prefix frontend install'")
    if any(
        delta.key == "NPM_PLAYWRIGHT_TEST" and delta.recorded is None and delta.current is not None
        for delta in remaining_pin_deltas
    ):
        commands.append("'npm --prefix frontend exec playwright install chromium'")
    if commands:
        return f"Note: Dependencies changed. Run {' and '.join(commands)} to sync your environment."
    return "Note: Dependency pins changed. Update your local tooling if needed."


def format_action_summary(action: FileAction, *, dry_run: bool) -> str:
    """Format one ``FileAction`` as ``<label>  <path>[: <reason>]``."""
    label = _action_label(action, dry_run=dry_run)
    if action.reason:
        return f"{label}  {action.path}: {action.reason}"
    return f"{label}  {action.path}"


def format_update_diff(plan: UpdatePlan) -> str:
    """Format unified diffs and deletion/conflict notices for planned changes in ``plan``."""
    mutable_actions = [action for action in plan.actions if action.kind != "keep"]
    mutable_paths = {action.path for action in mutable_actions}
    changed_drifts = tuple(
        drift for drift in plan.report.file_drifts if drift.path in mutable_paths
    )
    drift_paths = {drift.path for drift in changed_drifts}

    sections: list[str] = []
    diff_report = reposeed.check.format_diff_report(
        replace(plan.report, file_drifts=changed_drifts)
    )
    if diff_report:
        sections.append(diff_report)

    for action in mutable_actions:
        if action.path in drift_paths:
            continue
        if action.kind == "delete":
            sections.append(f"# {action.path} (delete): file will be deleted")
        elif action.reason:
            sections.append(f"# {action.path} ({action.kind}): {action.reason}")

    return "\n\n".join(sections)


def format_action_diff(plan: UpdatePlan, action: FileAction) -> str:
    """Format the unified diff or status notice for a single ``FileAction``."""
    for drift in plan.report.file_drifts:
        if drift.path == action.path:
            diff_text = reposeed.check.format_diff_report(
                replace(plan.report, pin_deltas=(), file_drifts=(drift,))
            )
            if diff_text:
                return diff_text
            break
    if action.kind == "delete":
        return f"# {action.path} (delete): file will be deleted"
    if action.reason:
        return f"# {action.path} ({action.kind}): {action.reason}"
    return f"# {action.path}: no diff available"


def select_update_actions(plan: UpdatePlan, accepted_paths: Collection[str]) -> UpdatePlan:
    """Rebuild ``plan`` keeping only ``keep`` actions and ``accepted_paths``.

    When at least one mutable action is skipped, marks the plan partial, disables
    metadata refresh, and clears ``uv_syncs`` to match RepoSeed's partial-update rules.
    """
    accepted = set(accepted_paths)
    mutable_actions = [action for action in plan.actions if action.kind != "keep"]
    if all(action.path in accepted for action in mutable_actions):
        return plan

    kept_actions = tuple(
        action for action in plan.actions if action.kind == "keep" or action.path in accepted
    )
    partial_flags = (
        plan.partial_flags
        if "interactive selection" in plan.partial_flags
        else (*plan.partial_flags, "interactive selection")
    )
    return replace(
        plan,
        actions=kept_actions,
        partial=True,
        refresh_metadata=False,
        uv_syncs=(),
        skipped_uv_pins=(),
        partial_flags=partial_flags,
    )


def format_update_plan(plan: UpdatePlan, *, dry_run: bool, preview: bool = False) -> str:
    """Format a human-readable summary of planned or applied updates."""
    if not (plan.actions or plan.uv_syncs or plan.refresh_metadata or plan.skipped_uv_pins):
        lines = ["Already up to date."]
        lines.extend(format_excluded_lines(plan.report.excluded_files))
        return "\n".join(lines)

    planned = dry_run or preview
    lines: list[str] = []
    if dry_run:
        lines.append("Dry run: no files will be modified.")
    elif preview:
        lines.append("Planned template updates:")
    else:
        lines.append("Applying template updates:")

    if plan.actions:
        lines.append("")
        lines.append("Planned file changes:" if planned else "Files:")
        for action in plan.actions:
            lines.append(f"  {format_action_summary(action, dry_run=planned)}")

    lines.extend(_format_uv_sync_lines(plan, dry_run=planned))
    lines.extend(_format_metadata_lines(plan, dry_run=planned))
    lines.extend(format_excluded_lines(plan.report.excluded_files))

    if plan.conflicts and not preview:
        count = len(plan.conflicts)
        noun = "conflict" if count == 1 else "conflicts"
        lines.append("")
        lines.append(
            f"Finished with {count} unresolved {noun}. Resolve them manually and re-run "
            "reposeed update."
        )
    elif not planned:
        reminder = _dependency_reminder(plan)
        if reminder is not None:
            lines.append("")
            lines.append(reminder)

    return "\n".join(lines)


def _handle_update_failure(
    error: BaseException,
    root: Path,
    tracker: RollbackTracker,
) -> UpdateRollbackError:
    cleanup_error: OSError | None = None
    if tracker.rollback():
        cleanup_status: UpdateCleanupStatus = "cleaned"
        backup_dir: Path | None = None
    else:
        cleanup_status = "failed"
        detail = "; ".join(tracker.rollback_errors) or "could not restore all files"
        cleanup_error = OSError(detail)
        backup_dir = tracker.backup_dir
    return UpdateRollbackError(
        error,
        root,
        cleanup_status=cleanup_status,
        cleanup_error=cleanup_error,
        backup_dir=backup_dir,
    )


def run_update(
    root: Path,
    options: UpdateOptions | None = None,
    *,
    review_plan: Callable[[UpdatePlan], UpdatePlan | None] | None = None,
) -> int:
    """Execute ``reposeed update`` and return 0 (ok), 1 (conflicts), or 130 (aborted)."""
    opts = options or UpdateOptions()
    plan = plan_update(root, opts)
    if not opts.dry_run and not opts.allow_dirty:
        ensure_clean_git_tree(root)
    if not opts.dry_run and plan.has_changes:
        if review_plan is not None:
            reviewed = review_plan(plan)
            if reviewed is None or not reviewed.has_changes:
                print("Aborted.")
                return 130
            plan = reviewed
        tracker = RollbackTracker(root, watch_scopes=(), temp_backups=True)
        tracker.start()
        try:
            apply_update(root, plan, tracker=tracker)
        except (UpdateError, OSError, KeyboardInterrupt) as error:
            raise _handle_update_failure(error, root, tracker) from error
        tracker.commit()
    print(format_update_plan(plan, dry_run=opts.dry_run))
    return 1 if plan.conflicts else 0
