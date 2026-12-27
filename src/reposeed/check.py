"""Read-only drift inspection and diff generation for scaffolded repositories."""

import difflib
import fnmatch
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from reposeed import __version__
from reposeed.cli import Options
from reposeed.create import build_context
from reposeed.metadata import (
    FileBaseline,
    Metadata,
    decode_baseline,
    load_metadata,
    normalize_pattern,
    normalize_write_text,
    profile_versions,
    read_contained_bytes,
    sha256_text,
)
from reposeed.profiles import PROFILES, FileSpec, active_files
from reposeed.render import normalize_lf, read_template, render
from reposeed.versions import bundled_versions

ChangeKind = Literal["missing", "local_only", "upstream_only", "both_changed", "unknown_baseline"]
InspectCommand = Literal["check", "diff"]
REPORT_SCHEMA_VERSION = 1


class FilterError(ValueError):
    """Raised when an ``--only`` filter pattern matches no active files."""


@dataclass(frozen=True)
class InspectOptions:
    """Options controlling ``reposeed check`` and ``reposeed diff`` execution."""

    only: tuple[str, ...] = ()
    exclude: tuple[str, ...] = ()
    include_starter: bool = False
    json_output: bool = False
    exit_code: bool = False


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
    change_kind: ChangeKind = "unknown_baseline"
    baseline: str | None = None
    recorded_expected: str = ""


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


def matches_any(rel_path: str, patterns: Sequence[str]) -> bool:
    """Return True if ``rel_path`` matches any pattern in ``patterns``."""
    return any(_matches_pattern(rel_path, raw) for raw in patterns)


def matches_only(rel_path: str, patterns: Sequence[str]) -> bool:
    """Return True if ``rel_path`` matches any ``--only`` pattern (or if none were given)."""
    if not patterns:
        return True
    return matches_any(rel_path, patterns)


def _contains_block(actual: str, expected_block: str) -> bool:
    """Return True if ``expected_block`` appears on full line boundaries inside ``actual``."""
    needle = expected_block.rstrip("\n")
    haystack = actual.rstrip("\n")
    return f"\n{needle}\n" in f"\n{haystack}\n"


def _check_append_drift(
    root_real: Path,
    rel_path: str,
    rendered: str,
    recorded_rendered: str,
) -> FileDrift | None:
    raw_bytes = read_contained_bytes(root_real, rel_path)
    expected = normalize_lf(rendered).lstrip("\n").rstrip("\n") + "\n"
    recorded_expected = normalize_lf(recorded_rendered).lstrip("\n").rstrip("\n") + "\n"
    if raw_bytes is None:
        return FileDrift(
            path=rel_path,
            mode="append",
            status="missing",
            actual="",
            expected=expected,
            change_kind="missing",
            recorded_expected=recorded_expected,
        )
    actual = normalize_lf(raw_bytes.decode("utf-8", errors="replace"))
    if not _contains_block(actual, expected):
        return FileDrift(
            path=rel_path,
            mode="append",
            status="modified",
            actual=actual,
            expected=expected,
            change_kind="unknown_baseline",
            recorded_expected=recorded_expected,
        )
    return None


def _classify_write_change(
    rel_path: str,
    actual: str,
    expected: str,
    stored_baseline: FileBaseline | None,
) -> tuple[ChangeKind, str | None]:
    if stored_baseline is None:
        return "unknown_baseline", None
    baseline_text = decode_baseline(stored_baseline, label=f"files['{rel_path}']")
    if sha256_text(expected) == stored_baseline.sha256:
        return "local_only", baseline_text
    if sha256_text(actual) == stored_baseline.sha256:
        return "upstream_only", baseline_text
    return "both_changed", baseline_text


def _check_write_drift(
    root_real: Path,
    rel_path: str,
    rendered: str,
    stored_baseline: FileBaseline | None,
) -> FileDrift | None:
    raw_bytes = read_contained_bytes(root_real, rel_path)
    expected = normalize_write_text(rendered)
    if raw_bytes is None:
        baseline_text = (
            decode_baseline(stored_baseline, label=f"files['{rel_path}']")
            if stored_baseline is not None
            else None
        )
        return FileDrift(
            path=rel_path,
            mode="write",
            status="missing",
            actual="",
            expected=expected,
            change_kind="missing",
            baseline=baseline_text,
        )
    actual = normalize_lf(raw_bytes.decode("utf-8", errors="replace"))
    if actual == expected:
        return None
    change_kind, baseline_text = _classify_write_change(rel_path, actual, expected, stored_baseline)
    return FileDrift(
        path=rel_path,
        mode="write",
        status="modified",
        actual=actual,
        expected=expected,
        change_kind=change_kind,
        baseline=baseline_text,
    )


def _validate_only_patterns(
    only: Sequence[str],
    eligible_paths: Sequence[str],
    skipped_starter_paths: Sequence[str],
) -> None:
    for raw in only:
        if any(matches_only(path, (raw,)) for path in eligible_paths):
            continue
        if any(matches_only(path, (raw,)) for path in skipped_starter_paths):
            raise FilterError(
                f"--only pattern '{raw}' matched only starter file(s); "
                "pass --force to include starter files."
            )
        raise FilterError(f"--only pattern '{raw}' matched no managed files.")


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


def _partition_active_specs(
    active_specs: Sequence[tuple[FileSpec, str]],
    *,
    allow_starter: bool,
    root_real: Path,
    recorded_active_paths: set[str] | None = None,
) -> tuple[list[tuple[FileSpec, str]], list[str]]:
    eligible: list[tuple[FileSpec, str]] = []
    skipped_starter: list[str] = []
    for spec, rel_path in active_specs:
        newly_activated = (
            recorded_active_paths is not None
            and rel_path not in recorded_active_paths
            and read_contained_bytes(root_real, rel_path) is None
        )
        if spec.ownership == "starter" and not (allow_starter or newly_activated):
            skipped_starter.append(rel_path)
            continue
        eligible.append((spec, rel_path))
    return eligible, skipped_starter


def inspect_repo(
    root: Path,
    *,
    only: Sequence[str] = (),
    exclude: Sequence[str] = (),
    target_options: Options | None = None,
    include_starter: bool = False,
) -> CheckReport:
    """Inspect ``root`` for pin and template drift without modifying any files."""
    metadata = load_metadata(root)
    root_real = root.resolve(strict=True)
    profile = PROFILES[metadata.profile]
    options = metadata.options if target_options is None else target_options
    current_versions = bundled_versions()
    effective_exclude = (*metadata.exclude, *exclude)

    pin_deltas = (
        []
        if only
        else _compute_pin_deltas(metadata, profile_versions(profile, options, current_versions))
    )

    context = build_context(profile, options, current_versions)
    recorded_versions = {**current_versions, **metadata.versions}
    recorded_context = build_context(profile, metadata.options, recorded_versions)

    active_specs = [
        (spec, render(spec.dest, context, source=spec.dest))
        for spec in active_files(profile, options)
    ]
    recorded_active_paths: set[str] | None = None
    deactivated_paths: list[str] = []
    if target_options is not None:
        recorded_active_paths = {
            render(spec.dest, recorded_context, source=spec.dest)
            for spec in active_files(profile, metadata.options)
        }
        current_active_paths = {rel_path for _, rel_path in active_specs}
        deactivated_paths = sorted(recorded_active_paths - current_active_paths)

    eligible, skipped_starter = _partition_active_specs(
        active_specs,
        allow_starter=bool(only) and include_starter,
        root_real=root_real,
        recorded_active_paths=recorded_active_paths,
    )
    if only:
        _validate_only_patterns(
            only,
            [*(path for _, path in eligible), *deactivated_paths],
            skipped_starter,
        )

    file_drifts: list[FileDrift] = []
    excluded_files: list[str] = []
    for spec, rel_path in eligible:
        if not matches_only(rel_path, only):
            continue
        if matches_any(rel_path, effective_exclude):
            excluded_files.append(rel_path)
            continue
        template_text = read_template(spec.template)
        rendered = render(template_text, context, source=spec.template)
        if spec.mode == "append":
            recorded_rendered = render(template_text, recorded_context, source=spec.template)
            drift = _check_append_drift(root_real, rel_path, rendered, recorded_rendered)
        else:
            drift = _check_write_drift(root_real, rel_path, rendered, metadata.files.get(rel_path))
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


def _format_append_diff(drift: FileDrift) -> str:
    if drift.status == "missing":
        return f"# {drift.path} (append): file is missing"
    header = f"# {drift.path} (append): expected template block not found in target file"
    if drift.recorded_expected and drift.recorded_expected != drift.expected:
        diff_lines = list(
            difflib.unified_diff(
                drift.recorded_expected.splitlines(keepends=True),
                drift.expected.splitlines(keepends=True),
                fromfile=f"a/{drift.path} (recorded block)",
                tofile=f"b/{drift.path} (expected block)",
            )
        )
        return f"{header}\n{''.join(diff_lines).rstrip(chr(10))}"
    return f"{header}\n# Expected template block:\n{drift.expected.rstrip(chr(10))}"


def _format_write_diff(drift: FileDrift) -> str:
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
    return "".join(diff_lines).rstrip("\n")


def _format_file_diff(drift: FileDrift) -> str:
    if drift.mode == "write":
        return _format_write_diff(drift)
    return _format_append_diff(drift)


def format_diff_report(report: CheckReport) -> str:
    """Format pin delta table and unified diffs for ``reposeed diff``."""
    sections: list[str] = []

    if report.pin_deltas:
        sections.append(_format_pin_table(report.pin_deltas))

    sections.extend(_format_file_diff(drift) for drift in report.file_drifts)

    return "\n\n".join(sections)


def report_to_dict(report: CheckReport, *, command: InspectCommand) -> dict[str, object]:
    """Build the versioned JSON-serializable payload for ``check`` or ``diff``."""
    include_diff = command == "diff"
    file_drifts: list[dict[str, object]] = []
    for drift in report.file_drifts:
        entry: dict[str, object] = {
            "path": drift.path,
            "mode": drift.mode,
            "status": drift.status,
            "change_kind": drift.change_kind,
        }
        if include_diff:
            entry["diff"] = _format_file_diff(drift)
        file_drifts.append(entry)

    return {
        "schema_version": REPORT_SCHEMA_VERSION,
        "command": command,
        "profile": report.metadata.profile,
        "recorded_version": report.metadata.reposeed_version,
        "current_version": report.current_version,
        "has_drift": report.has_drift,
        "pin_deltas": [
            {
                "key": delta.key,
                "recorded": delta.recorded,
                "current": delta.current,
            }
            for delta in report.pin_deltas
        ],
        "file_drifts": file_drifts,
        "excluded_files": list(report.excluded_files),
    }


def format_json_report(report: CheckReport, *, command: InspectCommand) -> str:
    """Serialize a ``CheckReport`` as formatted JSON."""
    return json.dumps(report_to_dict(report, command=command), indent=2)


def run_check(root: Path, options: InspectOptions | None = None) -> int:
    """Execute ``reposeed check`` and return exit status 0 (clean) or 1 (drift)."""
    opts = options or InspectOptions()
    report = inspect_repo(
        root,
        only=opts.only,
        exclude=opts.exclude,
        include_starter=opts.include_starter,
    )
    if opts.json_output:
        print(format_json_report(report, command="check"))
    else:
        print(format_check_report(report))
    return 1 if report.has_drift else 0


def run_diff(root: Path, options: InspectOptions | None = None) -> int:
    """Execute ``reposeed diff`` and return exit status 0 (or 1 on drift with ``exit_code``)."""
    opts = options or InspectOptions()
    report = inspect_repo(
        root,
        only=opts.only,
        exclude=opts.exclude,
        include_starter=opts.include_starter,
    )
    if opts.json_output:
        print(format_json_report(report, command="diff"))
    else:
        output = format_diff_report(report)
        if output:
            print(output)
    return 1 if (opts.exit_code and report.has_drift) else 0
