"""Guarded template and metadata updates for scaffolded repositories."""

import shutil
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Literal

import reposeed.check
from reposeed.check import CheckReport, FileDrift, matches_only
from reposeed.config import PYTHON_VERSION_RE
from reposeed.create import build_context
from reposeed.metadata import (
    METADATA_FILE,
    Metadata,
    delete_contained_file,
    read_contained_bytes,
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

if TYPE_CHECKING:
    from reposeed.cli import Options

ActionKind = Literal["create", "overwrite", "replace_block", "delete", "conflict"]


class UpdateError(Exception):
    """A user-facing error that prevents ``reposeed update`` from proceeding."""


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


@dataclass(frozen=True)
class UpdatePlan:
    """Complete plan computed for ``reposeed update``."""

    report: CheckReport
    actions: tuple[FileAction, ...]
    refresh_metadata: bool
    partial: bool
    target_options: "Options"
    option_deltas: tuple[OptionDelta, ...] = ()

    @property
    def conflicts(self) -> tuple[FileAction, ...]:
        return tuple(action for action in self.actions if action.kind == "conflict")

    @property
    def has_changes(self) -> bool:
        return bool(self.actions or self.refresh_metadata)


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
    options: "Options",
    context: Mapping[str, str],
) -> dict[str, FileSpec]:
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


def _plan_deactivated_actions(
    root_real: Path,
    recorded_specs: Mapping[str, FileSpec],
    current_specs: Mapping[str, FileSpec],
    recorded_context: Mapping[str, str],
    only: Sequence[str],
) -> list[FileAction]:
    actions: list[FileAction] = []
    for rel_path, spec in recorded_specs.items():
        if rel_path in current_specs or not matches_only(rel_path, only):
            continue
        raw_bytes = read_contained_bytes(root_real, rel_path)
        if raw_bytes is None:
            continue
        actual = normalize_lf(raw_bytes.decode("utf-8", errors="replace"))
        rendered = render(read_template(spec.template), recorded_context, source=spec.template)
        expected = normalize_lf(rendered).rstrip("\n") + "\n"
        if actual == expected:
            actions.append(FileAction(path=rel_path, mode=spec.mode, kind="delete", content=""))
        else:
            actions.append(
                FileAction(
                    path=rel_path,
                    mode=spec.mode,
                    kind="conflict",
                    content="",
                    reason="deactivated conditional file was modified locally",
                )
            )
    return actions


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


def plan_update(
    root: Path,
    *,
    only: Sequence[str] = (),
    target_options: "Options | None" = None,
) -> UpdatePlan:
    """Compute planned file updates, conflicts, and metadata refresh for ``root``."""
    if target_options is not None and target_options.profile in PROFILES:
        _validate_target_options(PROFILES[target_options.profile], target_options)

    report = reposeed.check.inspect_repo(root, only=only, target_options=target_options)
    metadata = report.metadata
    profile = PROFILES[metadata.profile]
    effective_options = metadata.options if target_options is None else target_options
    _validate_target_options(profile, effective_options)

    current_versions = reposeed.check.bundled_versions()
    current_context = build_context(profile, effective_options, current_versions)
    recorded_versions = {**current_versions, **metadata.versions}
    recorded_context = build_context(profile, metadata.options, recorded_versions)

    current_specs = _active_specs_by_path(profile, effective_options, current_context)
    recorded_specs = _active_specs_by_path(profile, metadata.options, recorded_context)

    drift_actions = [
        _plan_file_action(drift, current_specs, recorded_context) for drift in report.file_drifts
    ]
    deactivated_actions = _plan_deactivated_actions(
        root.resolve(strict=True),
        recorded_specs,
        current_specs,
        recorded_context,
        only,
    )
    actions = (*drift_actions, *deactivated_actions)

    option_deltas = _compute_option_deltas(profile, metadata.options, effective_options)
    has_conflicts = any(action.kind == "conflict" for action in actions)
    partial = bool(only)
    metadata_changed = bool(
        report.pin_deltas or option_deltas or metadata.reposeed_version != report.current_version
    )
    refresh_metadata = not partial and not has_conflicts and metadata_changed
    return UpdatePlan(
        report=report,
        actions=actions,
        refresh_metadata=refresh_metadata,
        partial=partial,
        target_options=effective_options,
        option_deltas=option_deltas,
    )


def apply_update(root: Path, plan: UpdatePlan) -> None:
    """Apply all non-conflicting actions in ``plan`` to ``root``."""
    root_real = root.resolve(strict=True)
    for action in plan.actions:
        if action.kind == "conflict":
            continue
        if action.kind == "delete":
            delete_contained_file(root_real, action.path)
            continue
        target = root / action.path
        if action.mode == "append" and action.kind == "create":
            append_file(target, action.content)
        else:
            write_file(target, action.content)

    if plan.refresh_metadata:
        metadata = plan.report.metadata
        profile = PROFILES[metadata.profile]
        write_metadata(root, profile, plan.target_options, reposeed.check.bundled_versions())


def _action_label(kind: ActionKind, *, dry_run: bool) -> str:
    labels: dict[ActionKind, tuple[str, str]] = {
        "create": ("create", "created"),
        "overwrite": ("overwrite", "updated"),
        "replace_block": ("update (append block)", "updated (append block)"),
        "delete": ("delete", "deleted"),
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
        lines.extend(
            f"  options.{option_delta.key}: {option_delta.recorded} -> {option_delta.target}"
            for option_delta in plan.option_deltas
        )
        for delta in report.pin_deltas:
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


def _dependency_reminder(plan: UpdatePlan) -> str | None:
    if plan.conflicts:
        return None
    pin_deltas = plan.report.pin_deltas
    python_changed = any(delta.key == "python" for delta in plan.option_deltas)
    if not pin_deltas and not python_changed:
        return None

    profile = PROFILES[plan.report.metadata.profile]
    commands: list[str] = []
    if python_changed or any(delta.key.startswith("PY_") for delta in pin_deltas):
        commands.append(
            "'uv --directory backend sync'" if profile.layout == "split" else "'uv sync'"
        )
    if any(delta.key.startswith("NPM_") for delta in pin_deltas):
        commands.append("'npm --prefix frontend install'")
    if any(
        delta.key == "NPM_PLAYWRIGHT_TEST" and delta.recorded is None and delta.current is not None
        for delta in pin_deltas
    ):
        commands.append("'npm --prefix frontend exec playwright install chromium'")
    if commands:
        return f"Note: Dependencies changed. Run {' and '.join(commands)} to sync your environment."
    return "Note: Dependency pins changed. Update your local tooling if needed."


def format_update_plan(plan: UpdatePlan, *, dry_run: bool) -> str:
    """Format a human-readable summary of planned or applied updates."""
    if not plan.has_changes:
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
            label = _action_label(action.kind, dry_run=dry_run)
            if action.reason:
                lines.append(f"  {label}  {action.path}: {action.reason}")
            else:
                lines.append(f"  {label}  {action.path}")

    lines.extend(_format_metadata_lines(plan, dry_run=dry_run))

    if plan.conflicts:
        count = len(plan.conflicts)
        noun = "conflict" if count == 1 else "conflicts"
        lines.append("")
        lines.append(
            f"Finished with {count} unresolved {noun}. Resolve them manually and re-run "
            "reposeed update."
        )
    elif not dry_run:
        reminder = _dependency_reminder(plan)
        if reminder is not None:
            lines.append("")
            lines.append(reminder)

    return "\n".join(lines)


def run_update(
    root: Path,
    *,
    only: Sequence[str] = (),
    dry_run: bool = False,
    allow_dirty: bool = False,
    target_options: "Options | None" = None,
) -> int:
    """Execute ``reposeed update`` and return exit status 0 (ok) or 1 (conflicts)."""
    plan = plan_update(root, only=only, target_options=target_options)
    if not dry_run and not allow_dirty:
        ensure_clean_git_tree(root)
    if not dry_run and plan.has_changes:
        apply_update(root, plan)
    print(format_update_plan(plan, dry_run=dry_run))
    return 1 if plan.conflicts else 0
