# /// script
# requires-python = ">=3.10"
# dependencies = []
# ///
"""Apply automatic fixes, then run the checks. Usage: uv run scripts/fix.py"""

import argparse
import os
import shutil
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


# --- shared helper ---
@dataclass(frozen=True)
class Step:
    command: tuple[str, ...]
    cwd: Path = ROOT
    scope: str | None = None


@dataclass(frozen=True)
class _Options:
    keep_going: bool
    scopes: frozenset[str] | None


def _format_step(step: Step) -> str:
    cmd = " ".join(step.command)
    if step.cwd == ROOT:
        return f"> {cmd}"
    rel = step.cwd.relative_to(ROOT).as_posix()
    return f"[{rel}] > {cmd}"


def _parse_args(
    description: str,
    scopes: Sequence[str],
    argv: Sequence[str] | None = None,
) -> _Options:
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument(
        "--keep-going",
        action="store_true",
        help="Run all remaining steps after a failure and print a summary.",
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
        scopes=frozenset(raw_scopes) if raw_scopes else None,
    )


def run_steps(
    steps: Sequence[Step],
    *,
    description: str,
    argv: Sequence[str] | None = None,
) -> None:
    available_scopes = list(dict.fromkeys(step.scope for step in steps if step.scope is not None))
    options = _parse_args(description, available_scopes, argv)
    active_steps = [
        step
        for step in steps
        if options.scopes is None or step.scope is None or step.scope in options.scopes
    ]
    env = {key: value for key, value in os.environ.items() if key != "VIRTUAL_ENV"}
    failures: list[tuple[str, int]] = []
    for step in active_steps:
        label = _format_step(step)
        executable = shutil.which(step.command[0])
        if executable is None:
            print(f"error: '{step.command[0]}' was not found on PATH", file=sys.stderr, flush=True)
            failures.append((label, 127))
            if not options.keep_going:
                break
            continue
        print(label, flush=True)
        result = subprocess.run(
            [executable, *step.command[1:]],
            cwd=step.cwd,
            env=env,
            check=False,
        )
        if result.returncode != 0:
            failures.append((label, result.returncode))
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
            Step(("uv", "run", "pytest"), BACKEND, "backend"),
            Step(("npm", "run", "lint:fix"), FRONTEND, "frontend"),
            Step(("npm", "run", "lint"), FRONTEND, "frontend"),
            Step(("npm", "run", "typecheck"), FRONTEND, "frontend"),
            Step(("npm", "run", "test", "--if-present"), FRONTEND, "frontend"),
            Step(("npm", "run", "test:e2e", "--if-present"), FRONTEND, "frontend"),
            Step(("npm", "run", "build"), FRONTEND, "frontend"),
        ],
        description="Apply automatic fixes, then run the checks.",
    )


if __name__ == "__main__":
    main()
