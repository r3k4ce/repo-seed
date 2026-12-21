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
import threading
from collections.abc import Sequence
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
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
    sequential: bool


def _new_proc_set() -> set[subprocess.Popen[str]]:
    return set()


@dataclass
class _ParallelState:
    env: dict[str, str]
    keep_going: bool
    cancel: threading.Event = field(default_factory=threading.Event)
    output_lock: threading.Lock = field(default_factory=threading.Lock)
    proc_lock: threading.Lock = field(default_factory=threading.Lock)
    active: set[subprocess.Popen[str]] = field(default_factory=_new_proc_set)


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
    if len(scopes) > 1:
        parser.add_argument(
            "--sequential",
            action="store_true",
            help="Run scopes sequentially with direct terminal output.",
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
        sequential=bool(getattr(parsed, "sequential", False)),
    )


def _stop_processes(processes: Sequence[subprocess.Popen[str] | subprocess.Popen[bytes]]) -> None:
    for proc in processes:
        if proc.poll() is None:
            proc.terminate()
    for proc in processes:
        if proc.poll() is None:
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()


def _cancel_active(state: _ParallelState) -> None:
    state.cancel.set()
    with state.proc_lock:
        running = list(state.active)
    _stop_processes(running)


def _write_buffered_output(
    label: str,
    stdout: str,
    stderr: str,
    lock: threading.Lock,
) -> None:
    with lock:
        print(label, flush=True)
        if stdout:
            sys.stdout.write(stdout)
            if not stdout.endswith("\n"):
                sys.stdout.write("\n")
            sys.stdout.flush()
        if stderr:
            sys.stderr.write(stderr)
            if not stderr.endswith("\n"):
                sys.stderr.write("\n")
            sys.stderr.flush()


def _run_buffered_step(step: Step, executable: str, state: _ParallelState) -> int | None:
    with state.proc_lock:
        if state.cancel.is_set():
            return None
        proc = subprocess.Popen(
            [executable, *step.command[1:]],
            cwd=step.cwd,
            env=state.env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            errors="replace",
        )
        state.active.add(proc)
    try:
        stdout, stderr = proc.communicate()
    finally:
        with state.proc_lock:
            state.active.discard(proc)
    if state.cancel.is_set():
        return None
    _write_buffered_output(_format_step(step), stdout, stderr, state.output_lock)
    return proc.returncode


def _run_scope_parallel(steps: Sequence[Step], state: _ParallelState) -> list[tuple[str, int]]:
    failures: list[tuple[str, int]] = []
    for step in steps:
        if state.cancel.is_set():
            break
        label = _format_step(step)
        executable = shutil.which(step.command[0])
        if executable is None:
            with state.output_lock:
                print(
                    f"error: '{step.command[0]}' was not found on PATH",
                    file=sys.stderr,
                    flush=True,
                )
            failures.append((label, 127))
            if not state.keep_going:
                _cancel_active(state)
                break
            continue
        code = _run_buffered_step(step, executable, state)
        if code is None:
            break
        if code != 0:
            failures.append((label, code))
            if not state.keep_going:
                _cancel_active(state)
                break
    return failures


def _run_parallel(
    scope_groups: Sequence[list[Step]],
    state: _ParallelState,
) -> list[tuple[str, int]]:
    with ThreadPoolExecutor(max_workers=len(scope_groups)) as executor:
        ordered: list[Future[list[tuple[str, int]]]] = [
            executor.submit(_run_scope_parallel, group, state) for group in scope_groups
        ]
        pending: set[Future[list[tuple[str, int]]]] = set(ordered)
        try:
            while pending:
                _, pending = wait(pending, timeout=0.1, return_when=FIRST_COMPLETED)
        except KeyboardInterrupt:
            _cancel_active(state)
            wait(ordered)
            raise
    failures: list[tuple[str, int]] = []
    for future in ordered:
        failures.extend(future.result())
    return failures


def _run_sequential(
    steps: Sequence[Step],
    env: dict[str, str],
    *,
    keep_going: bool,
) -> list[tuple[str, int]]:
    failures: list[tuple[str, int]] = []
    for step in steps:
        label = _format_step(step)
        executable = shutil.which(step.command[0])
        if executable is None:
            print(f"error: '{step.command[0]}' was not found on PATH", file=sys.stderr, flush=True)
            failures.append((label, 127))
            if not keep_going:
                break
            continue
        print(label, flush=True)
        proc = subprocess.Popen([executable, *step.command[1:]], cwd=step.cwd, env=env)
        try:
            code = proc.wait()
        except KeyboardInterrupt:
            _stop_processes([proc])
            raise
        if code != 0:
            failures.append((label, code))
            if not keep_going:
                break
    return failures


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
    scope_groups: dict[str | None, list[Step]] = {}
    for step in active_steps:
        scope_groups.setdefault(step.scope, []).append(step)
    try:
        if len(scope_groups) > 1 and not options.sequential:
            state = _ParallelState(env=env, keep_going=options.keep_going)
            failures = _run_parallel(list(scope_groups.values()), state)
        else:
            failures = _run_sequential(active_steps, env, keep_going=options.keep_going)
    except KeyboardInterrupt:
        sys.exit(130)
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
