# /// script
# requires-python = ">=3.10"
# dependencies = []
# ///
"""Run the backend and frontend dev servers. Usage: uv run scripts/dev.py"""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "backend"
FRONTEND = ROOT / "frontend"


def _resolve(tool: str) -> str:
    executable = shutil.which(tool)
    if executable is None:
        sys.exit(f"error: '{tool}' was not found on PATH")
    return executable


def _clean_env() -> dict[str, str]:
    return {key: value for key, value in os.environ.items() if key != "VIRTUAL_ENV"}


def _start(
    executable: str, command: tuple[str, ...], *, cwd: Path, env: dict[str, str]
) -> subprocess.Popen[bytes]:
    print(f"> {' '.join(command)}", flush=True)
    return subprocess.Popen([executable, *command[1:]], cwd=cwd, env=env)


def _stop_all(processes: list[subprocess.Popen[bytes]]) -> None:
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


def _wait_first(processes: list[subprocess.Popen[bytes]]) -> int:
    while True:
        for proc in processes:
            code = proc.poll()
            if code is not None:
                return code
        time.sleep(0.2)


def main() -> None:
    uv = _resolve("uv")
    npm = _resolve("npm")
    env = _clean_env()

    if hasattr(signal, "SIGTERM"):

        def _handle_sigterm(_signum: int, _frame: object) -> None:
            raise SystemExit(0)

        signal.signal(signal.SIGTERM, _handle_sigterm)

    processes: list[subprocess.Popen[bytes]] = []
    code = 0
    try:
        processes.append(
            _start(
                uv,
                ("uv", "run", "uvicorn", "__BACKEND_PACKAGE_NAME__.main:app", "--reload"),
                cwd=BACKEND,
                env=env,
            )
        )
        processes.append(_start(npm, ("npm", "run", "dev"), cwd=FRONTEND, env=env))
        code = _wait_first(processes)
    except KeyboardInterrupt:
        return
    finally:
        _stop_all(processes)
    if code != 0:
        sys.exit(code)


if __name__ == "__main__":
    main()
