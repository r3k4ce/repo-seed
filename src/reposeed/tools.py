"""External tool access: command runner, lookup and version checks."""

import contextlib
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from collections import deque
from collections.abc import Sequence
from pathlib import Path
from typing import Protocol

_VERSION = re.compile(r"\d+(?:\.\d+)+")
_ERROR_TAIL_LINES = 25
_TERMINATE_GRACE_SECONDS = 0.5


class SetupError(Exception):
    """A user-facing problem with the environment; the message is shown as is."""


class CommandError(Exception):
    """An external command exited with a non-zero status."""

    def __init__(
        self,
        command: Sequence[str],
        code: int,
        output_tail: Sequence[str] = (),
    ) -> None:
        self.command = tuple(command)
        self.code = code
        self.output_tail = tuple(output_tail)
        super().__init__(f"'{' '.join(self.command)}' failed with exit code {code}")


class Runner(Protocol):
    """Everything RepoSeed needs from the outside world."""

    def run(self, command: Sequence[str], cwd: Path) -> None: ...

    def which(self, name: str) -> str | None: ...

    def output(self, command: Sequence[str]) -> str: ...


def _write_stdout(text: str) -> None:
    """Write ``text`` to ``sys.stdout``, replacing characters unencodable by legacy consoles."""
    try:
        sys.stdout.write(text)
    except UnicodeEncodeError:
        encoding = sys.stdout.encoding or "utf-8"
        safe = text.encode(encoding, errors="replace").decode(encoding)
        sys.stdout.write(safe)
    sys.stdout.flush()


def _spawn_prefixed(argv: Sequence[str], cwd: Path) -> subprocess.Popen[str]:
    if sys.platform == "win32":
        return subprocess.Popen(
            argv,
            cwd=cwd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=subprocess.CREATE_NEW_PROCESS_GROUP,
        )
    return subprocess.Popen(
        argv,
        cwd=cwd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        start_new_session=True,
    )


def _pgroup_alive(pid: int) -> bool:
    if sys.platform == "win32":
        return False
    try:
        os.killpg(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True
    return True


def _proc_tree_alive(proc: subprocess.Popen[str]) -> bool:
    return proc.poll() is None or _pgroup_alive(proc.pid)


def _signal_tree(proc: subprocess.Popen[str], *, force: bool) -> None:
    if sys.platform == "win32":
        args = ["taskkill", "/PID", str(proc.pid), "/T"]
        if force:
            args.append("/F")
        try:
            subprocess.run(
                args,
                check=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except OSError:
            with contextlib.suppress(OSError):
                if force:
                    proc.kill()
                else:
                    proc.terminate()
        return

    sig = signal.SIGKILL if force else signal.SIGTERM
    with contextlib.suppress(OSError):
        os.killpg(proc.pid, sig)
    if force:
        with contextlib.suppress(OSError):
            proc.kill()


def _terminate_process_trees(
    procs: Sequence[subprocess.Popen[str]],
    grace_seconds: float = _TERMINATE_GRACE_SECONDS,
) -> None:
    if not procs:
        return
    for proc in procs:
        _signal_tree(proc, force=False)
    deadline = time.monotonic() + grace_seconds
    while time.monotonic() < deadline:
        alive = [proc for proc in procs if _proc_tree_alive(proc)]
        if not alive:
            return
        for proc in alive:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            if proc.poll() is None:
                with contextlib.suppress(subprocess.TimeoutExpired):
                    proc.wait(timeout=min(0.02, remaining))
            else:
                time.sleep(min(0.02, remaining))
    for proc in procs:
        if _proc_tree_alive(proc):
            _signal_tree(proc, force=True)


class SubprocessRunner:
    """Runs real commands without a shell, resolving them like the user's shell would."""

    def __init__(self) -> None:
        self._output_lock = threading.Lock()
        self._active_lock = threading.Lock()
        self._active_procs: set[subprocess.Popen[str]] = set()
        self._cancelled = False

    def write_line(self, line: str) -> None:
        """Write a single line to stdout synchronized with prefixed subprocess output."""
        with self._output_lock:
            _write_stdout(f"{line}\n")

    def run(self, command: Sequence[str], cwd: Path) -> None:
        name = command[0]
        resolved = shutil.which(name)
        if resolved is None:
            raise SetupError(f"'{name}' was not found on PATH.")
        completed = subprocess.run([resolved, *command[1:]], cwd=cwd, check=False)
        if completed.returncode != 0:
            raise CommandError(command, completed.returncode)

    def run_prefixed(self, command: Sequence[str], cwd: Path, prefix: str) -> None:
        """Run ``command`` and emit combined stdout/stderr lines prefixed with ``[prefix]``."""
        name = command[0]
        resolved = shutil.which(name)
        if resolved is None:
            raise SetupError(f"'{name}' was not found on PATH.")
        with self._active_lock:
            if self._cancelled:
                raise CommandError(command, -1)
        proc = _spawn_prefixed([resolved, *command[1:]], cwd)
        with self._active_lock:
            self._active_procs.add(proc)
            cancelled = self._cancelled
        if cancelled:
            _terminate_process_trees([proc])
        tail: deque[str] = deque(maxlen=_ERROR_TAIL_LINES)
        try:
            if proc.stdout is not None:
                for line in proc.stdout:
                    stripped = line.rstrip("\r\n")
                    if stripped.strip():
                        tail.append(stripped)
                    formatted = f"[{prefix}] {line}"
                    if not formatted.endswith("\n"):
                        formatted += "\n"
                    with self._output_lock:
                        _write_stdout(formatted)
            returncode = proc.wait()
        finally:
            if proc.stdout is not None:
                proc.stdout.close()
            with self._active_lock:
                self._active_procs.discard(proc)
        if returncode != 0:
            raise CommandError(command, returncode, output_tail=tail)

    def terminate_active(self) -> None:
        """Terminate any active subprocess trees started via ``run_prefixed``."""
        with self._active_lock:
            self._cancelled = True
            active = list(self._active_procs)
        _terminate_process_trees(active)

    def which(self, name: str) -> str | None:
        return shutil.which(name)

    def output(self, command: Sequence[str]) -> str:
        """Return the command's stdout, or an empty string if it cannot be run."""
        resolved = shutil.which(command[0])
        if resolved is None:
            return ""
        try:
            completed = subprocess.run(
                [resolved, *command[1:]],
                check=False,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
        except OSError:
            return ""
        return completed.stdout


def _parts(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in version.split("."))


def version_at_least(actual: str, minimum: str) -> bool:
    """Compare dotted integer versions; missing trailing parts count as zero."""
    left, right = _parts(actual), _parts(minimum)
    size = max(len(left), len(right))
    return left + (0,) * (size - len(left)) >= right + (0,) * (size - len(right))


def extract_version(text: str) -> str | None:
    """Return the first dotted version number found in ``text``."""
    match = _VERSION.search(text)
    return match.group(0) if match else None


UV_INSTALL_URL = "https://docs.astral.sh/uv/"
NODE_INSTALL_URL = "https://nodejs.org/"


def require_uv(runner: Runner, minimum: str) -> None:
    if runner.which("uv") is None:
        raise SetupError(
            f"uv was not found on PATH. Install uv from {UV_INSTALL_URL}, then rerun reposeed."
        )
    actual = extract_version(runner.output(["uv", "--version"]))
    if actual is None:
        raise SetupError("Could not read the uv version from 'uv --version'.")
    if not version_at_least(actual, minimum):
        raise SetupError(
            f"uv {actual} is too old. RepoSeed needs uv {minimum} or newer. "
            "Run 'uv self update' and retry."
        )


def require_node(runner: Runner, minimum: str, profile: str) -> None:
    missing = [tool for tool in ("node", "npm") if runner.which(tool) is None]
    if missing:
        subject = "node and npm were" if len(missing) == 2 else f"{missing[0]} was"
        raise SetupError(
            f"{subject} not found on PATH. "
            f"Install Node.js from {NODE_INSTALL_URL}, then rerun reposeed."
        )
    actual = extract_version(runner.output(["node", "--version"]))
    if actual is None:
        raise SetupError("Could not read the Node.js version from 'node --version'.")
    if not version_at_least(actual, minimum):
        raise SetupError(
            f"Node.js {actual} is too old. RepoSeed needs Node.js {minimum} or newer "
            f"for the {profile} profile."
        )
