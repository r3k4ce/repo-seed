# /// script
# requires-python = ">=3.10"
# dependencies = []
# ///
"""Apply automatic fixes, then run the checks. Usage: uv run scripts/fix.py"""

import argparse
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


# --- shared helper ---
@dataclass(frozen=True)
class Step:
    command: tuple[str, ...]
    cwd: Path = ROOT
    scope: str | None = None
    fast: bool = True
    check_fn: Callable[[], str | None] | None = None


@dataclass(frozen=True)
class _Options:
    keep_going: bool
    fast: bool
    quiet: bool
    scopes: frozenset[str] | None


_PY_SUPPRESSIONS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("cast(Any", re.compile(r"\bcast\(\s*Any\b")),
    ("bare # type: ignore", re.compile(r"#\s*type:\s*ignore(?!\s*\[)")),
    ("bare # noqa", re.compile(r"#\s*noqa\b(?!\s*:)")),
)
_TS_SUPPRESSIONS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("as unknown as", re.compile(r"\bas\s+unknown\s+as\b")),
    ("eslint-disable", re.compile(r"eslint-disable")),
)
_TS_SUFFIXES = (".ts", ".tsx", ".js", ".jsx")


def _is_test_or_decl(path: Path) -> bool:
    name = path.name
    if name.endswith(".d.ts") or ".test." in name or ".spec." in name:
        return True
    return "test" in path.parts or "__tests__" in path.parts


def _scan_file(path: Path, patterns: Sequence[tuple[str, re.Pattern[str]]]) -> list[str]:
    rel = path.relative_to(ROOT).as_posix()
    findings: list[str] = []
    for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        for label, pattern in patterns:
            if pattern.search(line):
                findings.append(f"{rel}:{lineno}: forbidden {label}")
    return findings


def check_suppressions(src_dir: Path, *, mode: str) -> str | None:
    if not src_dir.is_dir():
        return None
    patterns = _PY_SUPPRESSIONS if mode == "py" else _TS_SUPPRESSIONS
    suffixes = (".py",) if mode == "py" else _TS_SUFFIXES
    findings: list[str] = []
    for path in sorted(src_dir.rglob("*")):
        if not path.is_file() or "__pycache__" in path.parts:
            continue
        if not path.name.endswith(suffixes):
            continue
        if mode == "ts" and _is_test_or_decl(path):
            continue
        findings.extend(_scan_file(path, patterns))
    if not findings:
        return None
    return "Forbidden suppressions or escape hatches found:\n" + "\n".join(findings)


def _format_step(step: Step) -> str:
    cmd = " ".join(step.command)
    if step.cwd == ROOT:
        return f"> {cmd}"
    rel = step.cwd.relative_to(ROOT).as_posix()
    return f"[{rel}] > {cmd}"


def _parse_args(
    description: str,
    scopes: Sequence[str],
    has_slow: bool,
    argv: Sequence[str] | None = None,
) -> _Options:
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument(
        "--keep-going",
        action="store_true",
        help="Run all remaining steps after a failure and print a summary.",
    )
    parser.add_argument(
        "-q",
        "--quiet",
        action="store_true",
        help="Print PASS/FAIL per step and dump captured output only on failure.",
    )
    if has_slow:
        parser.add_argument(
            "--fast",
            action="store_true",
            help="Run only fast format, lint, and typecheck steps.",
        )
    for scope in scopes:
        parser.add_argument(
            f"--{scope}",
            dest="scopes",
            action="append_const",
            const=scope,
            help=f"Run only {scope} steps.",
        )
    parsed = parser.parse_args(argv)
    raw_scopes: list[str] | None = parsed.scopes if scopes else None
    return _Options(
        keep_going=bool(parsed.keep_going),
        fast=bool(parsed.fast) if has_slow else False,
        quiet=bool(parsed.quiet),
        scopes=frozenset(raw_scopes) if raw_scopes else None,
    )


def _execute_step(step: Step, label: str, env: dict[str, str], *, quiet: bool) -> tuple[int, str]:
    if step.check_fn is not None:
        if not quiet:
            print(label, flush=True)
        error = step.check_fn()
        if error is None:
            return (0, "")
        if not quiet:
            print(error, file=sys.stderr, flush=True)
        return (1, error)
    executable = shutil.which(step.command[0])
    if executable is None:
        msg = f"error: '{step.command[0]}' was not found on PATH"
        if not quiet:
            print(msg, file=sys.stderr, flush=True)
        return (127, msg)
    if not quiet:
        print(label, flush=True)
        result = subprocess.run([executable, *step.command[1:]], cwd=step.cwd, env=env, check=False)
        return (result.returncode, "")
    captured = subprocess.run(
        [executable, *step.command[1:]],
        cwd=step.cwd,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        check=False,
    )
    return (captured.returncode, captured.stdout)


def _filter_steps(steps: Sequence[Step], options: _Options) -> list[Step]:
    return [
        step
        for step in steps
        if (options.scopes is None or step.scope in options.scopes)
        and (not options.fast or step.fast)
    ]


def _report_result(label: str, code: int, output: str, *, quiet: bool) -> None:
    if not quiet:
        return
    if code == 0:
        print(f"PASS {label}", flush=True)
        return
    print(f"FAIL {label} (exit {code})", flush=True)
    if output:
        print(output.rstrip("\n"), file=sys.stderr, flush=True)


def run_steps(
    steps: Sequence[Step],
    *,
    description: str,
    argv: Sequence[str] | None = None,
) -> None:
    available_scopes = list(dict.fromkeys(step.scope for step in steps if step.scope is not None))
    has_slow = any(not step.fast for step in steps)
    options = _parse_args(description, available_scopes, has_slow, argv)
    env = {key: value for key, value in os.environ.items() if key != "VIRTUAL_ENV"}
    failures: list[tuple[str, int]] = []
    for step in _filter_steps(steps, options):
        label = _format_step(step)
        code, output = _execute_step(step, label, env, quiet=options.quiet)
        _report_result(label, code, output, quiet=options.quiet)
        if code != 0:
            failures.append((label, code))
            if not options.keep_going:
                break
    if failures:
        print(f"\nFailed steps ({len(failures)}):", file=sys.stderr, flush=True)
        for label, code in failures:
            print(f"  - {label} (exit {code})", file=sys.stderr, flush=True)
        sys.exit(failures[0][1])


# --- end shared helper ---

BACKEND = ROOT / "backend"
FRONTEND = ROOT / "frontend"


def main() -> None:
    run_steps(
        [
            Step(("uv", "run", "ruff", "check", ".", "../scripts", "--fix"), BACKEND, "backend"),
            Step(("uv", "run", "ruff", "format", ".", "../scripts"), BACKEND, "backend"),
            Step(("uv", "run", "ruff", "check", ".", "../scripts"), BACKEND, "backend"),
            Step(("uv", "run", "pyright"), BACKEND, "backend"),
            Step(
                ("check-suppressions", "src"),
                BACKEND,
                "backend",
                check_fn=lambda: check_suppressions(BACKEND / "src", mode="py"),
            ),
            Step(("uv", "run", "pytest"), BACKEND, "backend", fast=False),
            Step(("uv", "run", "vulture"), BACKEND, "backend", fast=False),
            Step(("uv", "run", "scripts/sync_api_types.py"), ROOT, None, fast=False),
            Step(("npm", "run", "lint:fix"), FRONTEND, "frontend"),
            Step(("npm", "run", "lint"), FRONTEND, "frontend"),
            Step(("npm", "run", "typecheck"), FRONTEND, "frontend"),
            Step(
                ("check-suppressions", "src"),
                FRONTEND,
                "frontend",
                check_fn=lambda: check_suppressions(FRONTEND / "src", mode="ts"),
            ),
            Step(("npm", "run", "test", "--if-present"), FRONTEND, "frontend", fast=False),
            Step(("npm", "run", "test:e2e", "--if-present"), FRONTEND, "frontend", fast=False),
            Step(("npm", "run", "knip"), FRONTEND, "frontend", fast=False),
            Step(("npm", "run", "build"), FRONTEND, "frontend", fast=False),
        ],
        description="Apply automatic fixes, then run the checks.",
    )


if __name__ == "__main__":
    main()
