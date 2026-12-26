"""Read-only drift inspection and diff generation for scaffolded repositories."""

import difflib
import fnmatch
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from reposeed import __version__
from reposeed.create import build_context
from reposeed.metadata import (
    Metadata,
    load_metadata,
    normalize_pattern,
    profile_versions,
    read_contained_bytes,
)
from reposeed.profiles import PROFILES, include_file, uses_docker, uses_playwright
from reposeed.render import normalize_lf, read_template, render
from reposeed.versions import bundled_versions


@dataclass(frozen=True)
class PinDelta:
    """Difference between a recorded pin in ``.reposeed.json`` and the bundled pin."""

    key: str
    recorded: str | None
    current: str | None


@dataclass(frozen=True)
class FileDrift:
    """One drifted managed template file."""

    path: str
    mode: Literal["write", "append"]
    status: Literal["missing", "modified"]
    actual: str
    expected: str


@dataclass(frozen=True)
class CheckReport:
    """Result of inspecting a scaffolded repository against the current RepoSeed release."""

    metadata: Metadata
    current_version: str
    pin_deltas: tuple[PinDelta, ...]
    file_drifts: tuple[FileDrift, ...]
    excluded_files: tuple[str, ...] = ()

    @property
    def has_drift(self) -> bool:
        return bool(self.pin_deltas or self.file_drifts)


def _matches_pattern(rel_path: str, raw_pattern: str) -> bool:
    pattern = normalize_pattern(raw_pattern)
    if not pattern:
        return False
    return (
        rel_path == pattern
        or rel_path.startswith(f"{pattern}/")
        or fnmatch.fnmatch(rel_path, pattern)
    )


def _matches_any(rel_path: str, patterns: Sequence[str]) -> bool:
    return any(_matches_pattern(rel_path, raw) for raw in patterns)


def _matches_only(rel_path: str, patterns: Sequence[str]) -> bool:
    if not patterns:
        return True
    return _matches_any(rel_path, patterns)


def _contains_block(actual: str, expected_block: str) -> bool:
    """Return True if ``expected_block`` appears on full line boundaries inside ``actual``."""
    needle = expected_block.rstrip("\n")
    haystack = actual.rstrip("\n")
    return f"\n{needle}\n" in f"\n{haystack}\n"


def _check_file_drift(root_real: Path, rel_path: str, mode: str, rendered: str) -> FileDrift | None:
    raw_bytes = read_contained_bytes(root_real, rel_path)
    if mode == "append":
        expected = normalize_lf(rendered).lstrip("\n").rstrip("\n") + "\n"
        if raw_bytes is None:
            return FileDrift(
                path=rel_path,
                mode="append",
                status="missing",
                actual="",
                expected=expected,
            )
        actual = normalize_lf(raw_bytes.decode("utf-8", errors="replace"))
        if not _contains_block(actual, expected):
            return FileDrift(
                path=rel_path,
                mode="append",
                status="modified",
                actual=actual,
                expected=expected,
            )
        return None

    expected = normalize_lf(rendered).rstrip("\n") + "\n"
    if raw_bytes is None:
        return FileDrift(
            path=rel_path,
            mode="write",
            status="missing",
            actual="",
            expected=expected,
        )
    actual = normalize_lf(raw_bytes.decode("utf-8", errors="replace"))
    if actual != expected:
        return FileDrift(
            path=rel_path,
            mode="write",
            status="modified",
            actual=actual,
            expected=expected,
        )
    return None


def _compute_pin_deltas(
    metadata: Metadata,
    expected_pins: Mapping[str, str],
) -> list[PinDelta]:
    pin_deltas: list[PinDelta] = []
    for key in sorted(set(metadata.versions) | set(expected_pins)):
        recorded = metadata.versions.get(key)
        current = expected_pins.get(key)
        if recorded != current:
            pin_deltas.append(PinDelta(key=key, recorded=recorded, current=current))
    return pin_deltas


def inspect_repo(
    root: Path, *, only: Sequence[str] = (), exclude: Sequence[str] = ()
) -> CheckReport:
    """Inspect ``root`` for pin and template drift without modifying any files."""
    metadata = load_metadata(root)
    root_real = root.resolve(strict=True)
    profile = PROFILES[metadata.profile]
    options = metadata.options
    current_versions = bundled_versions()
    effective_exclude = (*metadata.exclude, *exclude)

    pin_deltas = (
        []
        if only
        else _compute_pin_deltas(metadata, profile_versions(profile, options, current_versions))
    )

    context = build_context(profile, options, current_versions)
    file_drifts: list[FileDrift] = []
    excluded_files: list[str] = []

    playwright_enabled = uses_playwright(profile, options.playwright)
    docker_enabled = uses_docker(profile, options.docker)
    for spec in profile.files:
        if not include_file(
            spec,
            no_github_actions=options.no_github_actions,
            playwright=playwright_enabled,
            docker=docker_enabled,
        ):
            continue
        rel_path = render(spec.dest, context, source=spec.dest)
        if not _matches_only(rel_path, only):
            continue
        if _matches_any(rel_path, effective_exclude):
            excluded_files.append(rel_path)
            continue
        rendered = render(read_template(spec.template), context, source=spec.template)
        drift = _check_file_drift(root_real, rel_path, spec.mode, rendered)
        if drift is not None:
            file_drifts.append(drift)

    return CheckReport(
        metadata=metadata,
        current_version=__version__,
        pin_deltas=tuple(pin_deltas),
        file_drifts=tuple(file_drifts),
        excluded_files=tuple(excluded_files),
    )


def _format_pin_table(pin_deltas: Sequence[PinDelta]) -> str:
    rows = [(delta.key, delta.recorded or "-", delta.current or "-") for delta in pin_deltas]
    key_w = max(len("Pin"), *(len(row[0]) for row in rows))
    rec_w = max(len("Recorded"), *(len(row[1]) for row in rows))
    cur_w = max(len("Current"), *(len(row[2]) for row in rows))

    lines = [
        "Pin changes:",
        f"{'Pin':<{key_w}}  {'Recorded':<{rec_w}}  {'Current':<{cur_w}}",
        f"{'-' * key_w}  {'-' * rec_w}  {'-' * cur_w}",
    ]
    for key, recorded, current in rows:
        lines.append(f"{key:<{key_w}}  {recorded:<{rec_w}}  {current:<{cur_w}}")
    return "\n".join(lines)


def format_excluded_lines(excluded_files: Sequence[str]) -> list[str]:
    """Format an excluded managed-files summary block when ``excluded_files`` is non-empty."""
    if not excluded_files:
        return []
    lines = ["", f"Excluded files ({len(excluded_files)}):"]
    lines.extend(f"  {path}" for path in excluded_files)
    return lines


def format_check_report(report: CheckReport) -> str:
    """Format a human-readable summary for ``reposeed check``."""
    if not report.has_drift:
        lines = ["No drift detected."]
        lines.extend(format_excluded_lines(report.excluded_files))
        return "\n".join(lines)

    lines = [
        f"Drift detected (profile: {report.metadata.profile}, "
        f"recorded: {report.metadata.reposeed_version}, current: {report.current_version}):"
    ]
    if report.pin_deltas:
        lines.append("")
        lines.append("Outdated pins:")
        for delta in report.pin_deltas:
            recorded = delta.recorded or "<none>"
            current = delta.current or "<removed>"
            lines.append(f"  {delta.key}: {recorded} -> {current}")

    if report.file_drifts:
        lines.append("")
        lines.append("Drifted files:")
        for drift in report.file_drifts:
            if drift.status == "missing":
                label = "missing"
            elif drift.mode == "append":
                label = "append block missing or modified"
            else:
                label = "modified"
            lines.append(f"  {drift.path} ({label})")

    lines.extend(format_excluded_lines(report.excluded_files))
    return "\n".join(lines)


def format_diff_report(report: CheckReport) -> str:
    """Format pin delta table and unified diffs for ``reposeed diff``."""
    sections: list[str] = []

    if report.pin_deltas:
        sections.append(_format_pin_table(report.pin_deltas))

    for drift in report.file_drifts:
        if drift.mode == "write":
            fromfile = "/dev/null" if drift.status == "missing" else f"a/{drift.path}"
            tofile = f"b/{drift.path}"
            diff_lines = list(
                difflib.unified_diff(
                    drift.actual.splitlines(keepends=True),
                    drift.expected.splitlines(keepends=True),
                    fromfile=fromfile,
                    tofile=tofile,
                )
            )
            sections.append("".join(diff_lines).rstrip("\n"))
        elif drift.status == "missing":
            sections.append(f"# {drift.path} (append): file is missing")
        else:
            sections.append(
                f"# {drift.path} (append): expected template block not found in target file"
            )

    return "\n\n".join(sections)


def run_check(root: Path, *, only: Sequence[str] = (), exclude: Sequence[str] = ()) -> int:
    """Execute ``reposeed check`` and return exit status 0 (clean) or 1 (drift)."""
    report = inspect_repo(root, only=only, exclude=exclude)
    print(format_check_report(report))
    return 1 if report.has_drift else 0


def run_diff(root: Path, *, only: Sequence[str] = (), exclude: Sequence[str] = ()) -> int:
    """Execute ``reposeed diff`` and return exit status 0."""
    report = inspect_repo(root, only=only, exclude=exclude)
    output = format_diff_report(report)
    if output:
        print(output)
    return 0
