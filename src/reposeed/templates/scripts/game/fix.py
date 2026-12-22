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
import threading
from collections.abc import Callable, Sequence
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
    fast: bool = True
    check_fn: Callable[[], str | None] | None = None


@dataclass(frozen=True)
class _Options:
    keep_going: bool
    fast: bool
    quiet: bool
    scopes: frozenset[str] | None
    sequential: bool


def _new_proc_set() -> set[subprocess.Popen[str]]:
    return set()


@dataclass
class _ParallelState:
    env: dict[str, str]
    keep_going: bool
    quiet: bool
    cancel: threading.Event = field(default_factory=threading.Event)
    output_lock: threading.Lock = field(default_factory=threading.Lock)
    proc_lock: threading.Lock = field(default_factory=threading.Lock)
    active: set[subprocess.Popen[str]] = field(default_factory=_new_proc_set)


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
        fast=bool(parsed.fast) if has_slow else False,
        quiet=bool(parsed.quiet),
        scopes=frozenset(raw_scopes) if raw_scopes else None,
        sequential=bool(getattr(parsed, "sequential", False)),
    )


def _filter_steps(steps: Sequence[Step], options: _Options) -> list[Step]:
    return [
        step
        for step in steps
        if (options.scopes is None or step.scope in options.scopes)
        and (not options.fast or step.fast)
    ]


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


def _report_quiet(label: str, code: int, output: str) -> None:
    if code == 0:
        print(f"PASS {label}", flush=True)
        return
    print(f"FAIL {label} (exit {code})", flush=True)
    if output:
        print(output.rstrip("\n"), file=sys.stderr, flush=True)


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
    stderr_target = subprocess.STDOUT if state.quiet else subprocess.PIPE
    with state.proc_lock:
        if state.cancel.is_set():
            return None
        proc = subprocess.Popen(
            [executable, *step.command[1:]],
            cwd=step.cwd,
            env=state.env,
            stdout=subprocess.PIPE,
            stderr=stderr_target,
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
    label = _format_step(step)
    if state.quiet:
        with state.output_lock:
            _report_quiet(label, proc.returncode, stdout)
    else:
        _write_buffered_output(label, stdout, stderr or "", state.output_lock)
    return proc.returncode


def _run_check_fn_parallel(
    check_fn: Callable[[], str | None],
    label: str,
    state: _ParallelState,
) -> int | None:
    error = check_fn()
    if state.cancel.is_set():
        return None
    code = 0 if error is None else 1
    if state.quiet:
        with state.output_lock:
            _report_quiet(label, code, error or "")
    else:
        _write_buffered_output(label, "", error or "", state.output_lock)
    return code


def _run_step_parallel(step: Step, label: str, state: _ParallelState) -> int | None:
    if step.check_fn is not None:
        return _run_check_fn_parallel(step.check_fn, label, state)
    executable = shutil.which(step.command[0])
    if executable is None:
        msg = f"error: '{step.command[0]}' was not found on PATH"
        with state.output_lock:
            if state.quiet:
                _report_quiet(label, 127, msg)
            else:
                print(msg, file=sys.stderr, flush=True)
        return 127
    return _run_buffered_step(step, executable, state)


def _run_scope_parallel(steps: Sequence[Step], state: _ParallelState) -> list[tuple[str, int]]:
    failures: list[tuple[str, int]] = []
    for step in steps:
        if state.cancel.is_set():
            break
        label = _format_step(step)
        code = _run_step_parallel(step, label, state)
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


def _run_popen_sequential(
    step: Step,
    executable: str,
    env: dict[str, str],
    *,
    quiet: bool,
) -> tuple[int, str]:
    if not quiet:
        proc = subprocess.Popen([executable, *step.command[1:]], cwd=step.cwd, env=env)
        try:
            return (proc.wait(), "")
        except KeyboardInterrupt:
            _stop_processes([proc])
            raise
    proc = subprocess.Popen(
        [executable, *step.command[1:]],
        cwd=step.cwd,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        errors="replace",
    )
    try:
        stdout, _ = proc.communicate()
    except KeyboardInterrupt:
        _stop_processes([proc])
        raise
    return (proc.returncode, stdout)


def _execute_step_sequential(
    step: Step,
    label: str,
    env: dict[str, str],
    *,
    quiet: bool,
) -> tuple[int, str]:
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
    return _run_popen_sequential(step, executable, env, quiet=quiet)


def _run_sequential(
    steps: Sequence[Step],
    env: dict[str, str],
    *,
    keep_going: bool,
    quiet: bool,
) -> list[tuple[str, int]]:
    failures: list[tuple[str, int]] = []
    for step in steps:
        label = _format_step(step)
        code, output = _execute_step_sequential(step, label, env, quiet=quiet)
        if quiet:
            _report_quiet(label, code, output)
        if code != 0:
            failures.append((label, code))
            if not keep_going:
                break
    return failures


def _run_active_steps(
    active_steps: Sequence[Step],
    env: dict[str, str],
    options: _Options,
) -> list[tuple[str, int]]:
    scoped_groups: dict[str, list[Step]] = {}
    unscoped_steps: list[Step] = []
    for step in active_steps:
        if step.scope is None:
            unscoped_steps.append(step)
        else:
            scoped_groups.setdefault(step.scope, []).append(step)
    if len(scoped_groups) > 1 and not options.sequential:
        state = _ParallelState(env=env, keep_going=options.keep_going, quiet=options.quiet)
        failures = _run_parallel(list(scoped_groups.values()), state)
        if unscoped_steps and (not failures or options.keep_going):
            failures.extend(
                _run_sequential(
                    unscoped_steps, env, keep_going=options.keep_going, quiet=options.quiet
                )
            )
        return failures
    return _run_sequential(active_steps, env, keep_going=options.keep_going, quiet=options.quiet)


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
    active_steps = _filter_steps(steps, options)
    try:
        failures = _run_active_steps(active_steps, env, options)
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
