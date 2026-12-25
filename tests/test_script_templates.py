"""Contract for the generated scripts/check.py and scripts/fix.py templates.

Each template runs as a real subprocess against fake ``uv`` and ``npm`` tools,
written in Python and placed alone on PATH. Every fake logs
``<tool> <args> | cwd=<folder name> | venv=<VIRTUAL_ENV or unset>`` and exits 3
when ``<tool> <args>`` matches a line in ``$FAKE_FAIL_ON``.
"""

import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import time
from collections.abc import Sequence
from pathlib import Path

import pytest

from reposeed.cli import parse_args
from reposeed.create import SCRIPT_RUNNER_TEMPLATE, create
from reposeed.profiles import PROFILES as SCAFFOLD_PROFILES
from reposeed.render import normalize_lf, read_template, render, write_file
from tests.fakes import FakeRunner

ROOT = Path(__file__).resolve().parent.parent
TEMPLATES = ROOT / "src" / "reposeed" / "templates" / "scripts"
PROFILES = ("base", "web", "game")
SPLIT_PROFILES = ("web", "game")
TASKS = ("check", "fix")
CASES = [(profile, task) for profile in PROFILES for task in TASKS]
CASE_IDS = [f"{profile}-{task}" for profile, task in CASES]
SPLIT_CASES = [(profile, task) for profile in SPLIT_PROFILES for task in TASKS]
SPLIT_CASE_IDS = [f"{profile}-{task}" for profile, task in SPLIT_CASES]

FAKE_TOOL = """\
import os
import sys
import time
from pathlib import Path

line = " ".join([{tool!r}, *sys.argv[1:]])
venv = os.environ.get("VIRTUAL_ENV", "unset")
with open({lock!r}, "r+b") as lock_file:
    if sys.platform == "win32":
        import msvcrt

        while True:
            lock_file.seek(0)
            try:
                msvcrt.locking(lock_file.fileno(), msvcrt.LK_NBLCK, 1)
                break
            except OSError:
                time.sleep(0.005)
        try:
            with open({log!r}, "a", encoding="utf-8") as log:
                log.write(f"{{line}} | cwd={{Path.cwd().name}} | venv={{venv}}\\n")
                log.flush()
        finally:
            lock_file.seek(0)
            msvcrt.locking(lock_file.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        import fcntl

        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
        try:
            with open({log!r}, "a", encoding="utf-8") as log:
                log.write(f"{{line}} | cwd={{Path.cwd().name}} | venv={{venv}}\\n")
                log.flush()
        finally:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
pid_dir = os.environ.get("FAKE_PID_DIR", "")
if pid_dir:
    (Path(pid_dir) / f"{tool}.pid").write_text(str(os.getpid()), encoding="utf-8")
sleep_on = os.environ.get("FAKE_SLEEP_ON", "")
if sleep_on in ({tool!r}, "both"):
    time.sleep(10)
wait_for = os.environ.get("FAKE_WAIT_FOR", "")
if wait_for and pid_dir:
    other = "npm" if {tool!r} == "uv" else "uv"
    if wait_for in (other, "other"):
        target = Path(pid_dir) / f"{{other}}.pid"
        deadline = time.monotonic() + 3.0
        while not target.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        if not target.exists() and os.environ.get("FAKE_FAIL_ON_TIMEOUT") == "1":
            sys.exit(42)
if os.environ.get("FAKE_EMIT_LINES") == "1":
    for idx in range(3):
        print(f"{tool}|{{line}}|line-{{idx}}", flush=True)
        time.sleep(0.01)
out = os.environ.get("FAKE_STDOUT", "")
if out:
    print(out, flush=True)
fail_on = {{item for item in os.environ.get("FAKE_FAIL_ON", "").splitlines() if item}}
sys.exit(3 if line in fail_on else 0)
"""


def _fake_tools(case_dir: Path, tools: tuple[str, ...] = ("uv", "npm")) -> tuple[Path, Path]:
    """Write the fakes and return the folder to put on PATH and the call log."""
    bin_dir = case_dir / "bin"
    source_dir = case_dir / "fakes"  # Kept off PATH so a .PY in PATHEXT cannot match.
    log = case_dir / "calls.log"
    lock = case_dir / "calls.lock"
    bin_dir.mkdir(parents=True)
    source_dir.mkdir()
    log.write_text("", encoding="utf-8")
    lock.write_bytes(b"0")
    for tool in tools:
        body = FAKE_TOOL.format(tool=tool, log=str(log), lock=str(lock))
        if sys.platform == "win32":
            source = source_dir / f"{tool}.py"
            source.write_text(body, encoding="utf-8")
            shim = f'@"{sys.executable}" "{source}" %*\r\n@exit /b %errorlevel%\r\n'
            (bin_dir / f"{tool}.cmd").write_bytes(shim.encode())
        else:
            script = bin_dir / tool
            script.write_text(f"#!{sys.executable}\n{body}", encoding="utf-8")
            script.chmod(0o755)
    return bin_dir, log


def _render_script(profile: str, task: str) -> str:
    template = f"scripts/{profile}/{task}.py"
    context = {"SCRIPT_RUNNER": normalize_lf(read_template(SCRIPT_RUNNER_TEMPLATE)).rstrip("\n")}
    return render(read_template(template), context, source=template)


def _project(case_dir: Path, profile: str, task: str) -> Path:
    project = case_dir / "project"
    (project / "scripts").mkdir(parents=True)
    (project / "backend").mkdir()
    (project / "frontend").mkdir()
    write_file(project / "scripts" / f"{task}.py", _render_script(profile, task))
    return project


def _run(
    bin_dir: Path,
    project: Path,
    task: str,
    fail_on: str = "",
    args: Sequence[str] = (),
    fake_stdout: str = "",
    extra_env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run a template from backend/ with only the fakes on PATH and a caller VIRTUAL_ENV."""
    env = {
        "PATH": str(bin_dir),
        "VIRTUAL_ENV": "/caller/venv",
        "FAKE_FAIL_ON": fail_on,
        "FAKE_STDOUT": fake_stdout,
    }
    # Windows needs these to start Python and to run .cmd shims.
    for name in ("SYSTEMROOT", "COMSPEC", "PATHEXT"):
        if name in os.environ:
            env[name] = os.environ[name]
    if extra_env:
        env.update(extra_env)
    return subprocess.run(
        [sys.executable, str(project / "scripts" / f"{task}.py"), *args],
        cwd=project / "backend",
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def _assert_scope_order(
    calls: list[str],
    profile: str,
    task: str,
    project_name: str,
    *,
    include_sync: bool = True,
    fast: bool = False,
) -> None:
    if profile == "base":
        expected = (
            _expected_fast_steps(profile, task, project_name)
            if fast
            else _expected_steps(profile, task, project_name)
        )
        assert calls == expected
        return
    expected_py = (
        _expected_fast_python_steps(profile, task, project_name)
        if fast
        else _expected_python_steps(profile, task, project_name)
    )
    expected_fe = (
        _expected_fast_frontend_steps(profile, task)
        if fast
        else _expected_frontend_steps(profile, task)
    )
    py_calls = [call for call in calls if "| cwd=backend |" in call]
    fe_calls = [call for call in calls if "| cwd=frontend |" in call]
    assert py_calls == expected_py
    assert fe_calls == expected_fe
    if include_sync and not fast:
        sync_cmd = (
            "uv run scripts/sync_api_types.py --check"
            if task == "check"
            else "uv run scripts/sync_api_types.py"
        )
        expected_sync = f"{sync_cmd} | cwd={project_name} | venv=unset"
        sync_calls = [call for call in calls if f"| cwd={project_name} |" in call]
        assert sync_calls == [expected_sync]
        assert calls[-1] == expected_sync
        assert len(calls) == len(expected_py) + len(expected_fe) + 1
    else:
        assert len(calls) == len(expected_py) + len(expected_fe)


def _calls(log: Path) -> list[str]:
    return log.read_text(encoding="utf-8").splitlines()


def _expected_fast_python_steps(profile: str, task: str, project_name: str) -> list[str]:
    python_cwd = project_name if profile == "base" else "backend"
    targets = "." if profile == "base" else ". ../scripts"
    if task == "check":
        python_steps = [f"uv run ruff format --check {targets}", f"uv run ruff check {targets}"]
    else:
        python_steps = [
            f"uv run ruff check {targets} --fix",
            f"uv run ruff format {targets}",
            f"uv run ruff check {targets}",
        ]
    python_steps += ["uv run pyright"]
    return [f"{step} | cwd={python_cwd} | venv=unset" for step in python_steps]


def _expected_fast_frontend_steps(profile: str, task: str) -> list[str]:
    lint_step = "npm run lint:fix" if task == "fix" else "npm run lint"
    npm_steps = {
        "base": [],
        "web": [lint_step, "npm run typecheck"],
        "game": [lint_step, "npm run typecheck"],
    }[profile]
    return [f"{step} | cwd=frontend | venv=unset" for step in npm_steps]


def _expected_fast_steps(profile: str, task: str, project_name: str) -> list[str]:
    return _expected_fast_python_steps(profile, task, project_name) + _expected_fast_frontend_steps(
        profile, task
    )


def _expected_python_steps(profile: str, task: str, project_name: str) -> list[str]:
    python_cwd = project_name if profile == "base" else "backend"
    targets = "." if profile == "base" else ". ../scripts"
    if task == "check":
        python_steps = [f"uv run ruff format --check {targets}", f"uv run ruff check {targets}"]
    else:
        python_steps = [
            f"uv run ruff check {targets} --fix",
            f"uv run ruff format {targets}",
            f"uv run ruff check {targets}",
        ]
    python_steps += ["uv run pyright", "uv run pytest", "uv run vulture"]
    return [f"{step} | cwd={python_cwd} | venv=unset" for step in python_steps]


def _expected_frontend_steps(profile: str, task: str) -> list[str]:
    lint_step = "npm run lint:fix" if task == "fix" else "npm run lint"
    npm_steps = {
        "base": [],
        "web": [
            lint_step,
            "npm run typecheck",
            "npm run test",
            "npm run knip",
            "npm run build:bundle",
        ],
        "game": [
            lint_step,
            "npm run typecheck",
            "npm run test --if-present",
            "npm run test:e2e --if-present",
            "npm run knip",
            "npm run build:bundle",
        ],
    }[profile]
    return [f"{step} | cwd=frontend | venv=unset" for step in npm_steps]


def _expected_steps(profile: str, task: str, project_name: str) -> list[str]:
    python = _expected_python_steps(profile, task, project_name)
    frontend = _expected_frontend_steps(profile, task)
    if profile == "base":
        return python + frontend
    sync_cmd = (
        "uv run scripts/sync_api_types.py --check"
        if task == "check"
        else "uv run scripts/sync_api_types.py"
    )
    sync = [f"{sync_cmd} | cwd={project_name} | venv=unset"]
    if task == "check":
        return python + frontend + sync
    return python + sync + frontend


@pytest.mark.parametrize(("profile", "task"), CASES, ids=CASE_IDS)
def test_template_exists(profile: str, task: str) -> None:
    assert (TEMPLATES / profile / f"{task}.py").is_file()


def test_every_profile_uses_a_tested_template() -> None:
    # desktop has no scripts/desktop/; it ships the base scripts, covered as "base" here.
    tested = {f"scripts/{profile}/{task}.py" for profile, task in CASES} | {
        "scripts/base/dev.py",
        "scripts/web/dev.py",
        "scripts/web/sync_api_types.py",
    }
    for profile in SCAFFOLD_PROFILES.values():
        scripts = {spec.template for spec in profile.files if spec.dest.startswith("scripts/")}
        assert scripts <= tested, profile.name
        if profile.layout == "single":
            assert "scripts/base/dev.py" in scripts
        else:
            assert "scripts/web/dev.py" in scripts
    desktop = SCAFFOLD_PROFILES["desktop"].files
    assert {spec.template for spec in desktop if spec.dest.startswith("scripts/")} == {
        "scripts/base/check.py",
        "scripts/base/fix.py",
        "scripts/base/dev.py",
    }


# The scaffolder writes LF and the e2e tests compare generated scripts to the
# templates byte for byte, so a Windows checkout must not convert them to CRLF.
@pytest.mark.skipif(shutil.which("git") is None, reason="needs git")
@pytest.mark.parametrize(
    "rel_path",
    [
        SCRIPT_RUNNER_TEMPLATE,
        *(f"scripts/{profile}/{task}.py" for profile, task in CASES),
        "scripts/base/dev.py",
        "scripts/web/dev.py",
        "scripts/web/sync_api_types.py",
    ],
)
def test_template_checks_out_with_lf(rel_path: str) -> None:
    path = f"src/reposeed/templates/{rel_path}"
    completed = subprocess.run(
        ["git", "check-attr", "eol", "--", path],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    assert completed.stdout.strip() == f"{path}: eol: lf"


def test_rendered_scripts_pass_ruff_and_pyright(tmp_path: Path) -> None:
    ruff = shutil.which("ruff")
    pyright = shutil.which("pyright")
    assert ruff is not None, "ruff is not on PATH"
    assert pyright is not None, "pyright is not on PATH"

    rendered_dir = tmp_path / "rendered"
    for profile, task in CASES:
        write_file(rendered_dir / profile / f"{task}.py", _render_script(profile, task))

    (rendered_dir / "pyrightconfig.json").write_text(
        json.dumps({"include": ["."], "typeCheckingMode": "strict", "pythonVersion": "3.10"}),
        encoding="utf-8",
    )

    ruff_config = str(ROOT / "pyproject.toml")
    for command in (
        [ruff, "format", "--check", "--config", ruff_config, str(rendered_dir)],
        [ruff, "check", "--config", ruff_config, str(rendered_dir)],
        [pyright, "--project", str(rendered_dir)],
    ):
        completed = subprocess.run(command, capture_output=True, text=True, check=False)
        assert completed.returncode == 0, (
            f"{command} failed:\n{completed.stdout}\n{completed.stderr}"
        )


@pytest.mark.parametrize(("profile", "task"), CASES, ids=CASE_IDS)
def test_steps(tmp_path: Path, profile: str, task: str) -> None:
    bin_dir, log = _fake_tools(tmp_path)
    project = _project(tmp_path, profile, task)

    completed = _run(bin_dir, project, task)

    assert completed.returncode == 0, completed.stderr
    _assert_scope_order(_calls(log), profile, task, project.name)


def test_stops_at_first_failure(tmp_path: Path) -> None:
    bin_dir, log = _fake_tools(tmp_path)
    project = _project(tmp_path, "base", "check")

    completed = _run(bin_dir, project, "check", fail_on="uv run ruff check .")

    assert completed.returncode == 3
    assert _calls(log) == _expected_steps("base", "check", project.name)[:2]
    assert "Failed steps (1):" in completed.stderr
    assert "> uv run ruff check . (exit 3)" in completed.stderr


def test_missing_tool(tmp_path: Path) -> None:
    bin_dir, log = _fake_tools(tmp_path, tools=("uv",))
    project = _project(tmp_path, "web", "check")

    completed = _run(bin_dir, project, "check")

    assert completed.returncode == 127
    assert "error: 'npm' was not found on PATH" in completed.stderr
    assert "Traceback" not in completed.stderr
    expected_py = _expected_python_steps("web", "check", project.name)
    recorded = _calls(log)
    assert recorded == expected_py[: len(recorded)]


def test_prints_commands(tmp_path: Path) -> None:
    bin_dir, _ = _fake_tools(tmp_path)
    project = _project(tmp_path, "base", "check")

    completed = _run(bin_dir, project, "check")

    assert completed.returncode == 0, completed.stderr
    assert "> uv run ruff format --check ." in completed.stdout
    assert "> uv run pytest" in completed.stdout
    assert "[backend]" not in completed.stdout


@pytest.mark.parametrize(("profile", "task"), SPLIT_CASES, ids=SPLIT_CASE_IDS)
def test_prints_directory_prefixes(tmp_path: Path, profile: str, task: str) -> None:
    bin_dir, _ = _fake_tools(tmp_path)
    project = _project(tmp_path, profile, task)

    completed = _run(bin_dir, project, task)

    assert completed.returncode == 0, completed.stderr
    assert "[backend] > uv run pyright" in completed.stdout
    assert "[frontend] > npm run lint" in completed.stdout
    assert "[frontend] > npm run typecheck" in completed.stdout


@pytest.mark.parametrize(("profile", "task"), CASES, ids=CASE_IDS)
def test_help_flag(tmp_path: Path, profile: str, task: str) -> None:
    bin_dir, log = _fake_tools(tmp_path)
    project = _project(tmp_path, profile, task)

    completed = _run(bin_dir, project, task, args=("--help",))

    assert completed.returncode == 0
    assert "usage:" in completed.stdout.lower()
    assert "--keep-going" in completed.stdout
    assert "--fast" in completed.stdout
    assert "--quiet" in completed.stdout
    if profile == "base":
        assert "--backend" not in completed.stdout
        assert "--frontend" not in completed.stdout
        assert "--sequential" not in completed.stdout
    else:
        assert "--backend" in completed.stdout
        assert "--frontend" in completed.stdout
        assert "--sequential" in completed.stdout
    assert _calls(log) == []


@pytest.mark.parametrize(("profile", "task"), CASES, ids=CASE_IDS)
def test_unknown_flag(tmp_path: Path, profile: str, task: str) -> None:
    bin_dir, log = _fake_tools(tmp_path)
    project = _project(tmp_path, profile, task)

    completed = _run(bin_dir, project, task, args=("--does-not-exist",))

    assert completed.returncode != 0
    assert "usage:" in completed.stderr.lower()
    assert _calls(log) == []


@pytest.mark.parametrize("flag", ["--backend", "--sequential"])
def test_base_rejects_split_scope_flags(tmp_path: Path, flag: str) -> None:
    bin_dir, log = _fake_tools(tmp_path)
    project = _project(tmp_path, "base", "check")

    completed = _run(bin_dir, project, "check", args=(flag,))

    assert completed.returncode != 0
    assert "usage:" in completed.stderr.lower()
    assert _calls(log) == []


@pytest.mark.parametrize(("profile", "task"), SPLIT_CASES, ids=SPLIT_CASE_IDS)
def test_scope_flags(tmp_path: Path, profile: str, task: str) -> None:
    bin_dir, log = _fake_tools(tmp_path)
    project = _project(tmp_path, profile, task)

    backend_only = _run(bin_dir, project, task, args=("--backend",))
    assert backend_only.returncode == 0, backend_only.stderr
    assert _calls(log) == _expected_python_steps(profile, task, project.name)

    log.write_text("", encoding="utf-8")
    frontend_only = _run(bin_dir, project, task, args=("--frontend",))
    assert frontend_only.returncode == 0, frontend_only.stderr
    assert _calls(log) == _expected_frontend_steps(profile, task)

    log.write_text("", encoding="utf-8")
    both = _run(bin_dir, project, task, args=("--backend", "--frontend"))
    assert both.returncode == 0, both.stderr
    _assert_scope_order(_calls(log), profile, task, project.name, include_sync=False)


def test_keep_going_runs_all_steps_and_prints_summary(tmp_path: Path) -> None:
    bin_dir, log = _fake_tools(tmp_path)
    project = _project(tmp_path, "web", "check")

    completed = _run(
        bin_dir,
        project,
        "check",
        fail_on="uv run ruff check . ../scripts\nnpm run lint",
        args=("--keep-going",),
    )

    assert completed.returncode == 3
    _assert_scope_order(_calls(log), "web", "check", project.name)
    assert "Failed steps (2):" in completed.stderr
    backend_idx = completed.stderr.index("[backend] > uv run ruff check . ../scripts (exit 3)")
    frontend_idx = completed.stderr.index("[frontend] > npm run lint (exit 3)")
    assert backend_idx < frontend_idx


def test_keep_going_missing_tool_continues(tmp_path: Path) -> None:
    bin_dir, log = _fake_tools(tmp_path, tools=("npm",))
    project = _project(tmp_path, "web", "check")

    completed = _run(bin_dir, project, "check", args=("--keep-going",))

    assert completed.returncode == 127
    assert "error: 'uv' was not found on PATH" in completed.stderr
    assert "Failed steps (6):" in completed.stderr
    assert _calls(log) == _expected_frontend_steps("web", "check")


@pytest.mark.parametrize(("profile", "task"), CASES, ids=CASE_IDS)
def test_fast_flag_skips_slow_steps(tmp_path: Path, profile: str, task: str) -> None:
    bin_dir, log = _fake_tools(tmp_path)
    project = _project(tmp_path, profile, task)

    completed = _run(bin_dir, project, task, args=("--fast",))

    assert completed.returncode == 0, completed.stderr
    _assert_scope_order(_calls(log), profile, task, project.name, include_sync=False, fast=True)


@pytest.mark.parametrize(("profile", "task"), SPLIT_CASES, ids=SPLIT_CASE_IDS)
def test_split_scopes_run_concurrently(tmp_path: Path, profile: str, task: str) -> None:
    bin_dir, log = _fake_tools(tmp_path)
    project = _project(tmp_path, profile, task)
    pid_dir = tmp_path / "pids"
    pid_dir.mkdir()

    completed = _run(
        bin_dir,
        project,
        task,
        extra_env={
            "FAKE_PID_DIR": str(pid_dir),
            "FAKE_WAIT_FOR": "other",
            "FAKE_FAIL_ON_TIMEOUT": "1",
        },
    )

    assert completed.returncode == 0, completed.stderr
    assert (pid_dir / "uv.pid").exists()
    assert (pid_dir / "npm.pid").exists()
    _assert_scope_order(_calls(log), profile, task, project.name)


@pytest.mark.parametrize(("profile", "task"), SPLIT_CASES, ids=SPLIT_CASE_IDS)
def test_sequential_flag_runs_in_declared_order(tmp_path: Path, profile: str, task: str) -> None:
    bin_dir, log = _fake_tools(tmp_path)
    project = _project(tmp_path, profile, task)

    completed = _run(bin_dir, project, task, args=("--sequential",))

    assert completed.returncode == 0, completed.stderr
    assert _calls(log) == _expected_steps(profile, task, project.name)


def test_parallel_output_blocks_do_not_interleave(tmp_path: Path) -> None:
    bin_dir, _ = _fake_tools(tmp_path)
    project = _project(tmp_path, "web", "check")

    completed = _run(bin_dir, project, "check", extra_env={"FAKE_EMIT_LINES": "1"})

    assert completed.returncode == 0, completed.stderr
    lines = completed.stdout.splitlines()
    idx = 0
    subprocess_blocks = 0
    suppression_headers = 0
    while idx < len(lines):
        header = lines[idx]
        if header in (
            "[backend] > check-suppressions src",
            "[frontend] > check-suppressions src",
        ):
            suppression_headers += 1
            idx += 1
            continue
        assert header.startswith(("[backend] > ", "[frontend] > ", "> "))
        tool = "npm" if header.startswith("[frontend] > ") else "uv"
        cmd = header.split("> ", 1)[1]
        assert lines[idx + 1 : idx + 4] == [
            f"{tool}|{cmd}|line-0",
            f"{tool}|{cmd}|line-1",
            f"{tool}|{cmd}|line-2",
        ]
        subprocess_blocks += 1
        idx += 4
    assert subprocess_blocks == 11
    assert suppression_headers == 2


def test_parallel_fail_fast_stops_sibling_process(tmp_path: Path) -> None:
    bin_dir, _ = _fake_tools(tmp_path)
    project = _project(tmp_path, "web", "check")
    pid_dir = tmp_path / "pids"
    pid_dir.mkdir()

    completed = _run(
        bin_dir,
        project,
        "check",
        fail_on="uv run ruff format --check . ../scripts",
        extra_env={
            "FAKE_PID_DIR": str(pid_dir),
            "FAKE_SLEEP_ON": "npm",
            "FAKE_WAIT_FOR": "npm",
        },
    )

    assert completed.returncode == 3
    assert "Failed steps (1):" in completed.stderr
    assert "[backend] > uv run ruff format --check . ../scripts (exit 3)" in completed.stderr
    assert "[frontend]" not in completed.stderr
    npm_pid = int((pid_dir / "npm.pid").read_text(encoding="utf-8"))
    assert _wait_for_pid_gone(npm_pid)


def test_parallel_quiet_flag_prints_pass_and_dumps_on_failure(tmp_path: Path) -> None:
    bin_dir, _ = _fake_tools(tmp_path)
    project = _project(tmp_path, "web", "check")

    completed = _run(
        bin_dir,
        project,
        "check",
        fail_on="npm run lint",
        args=("--fast", "--quiet", "--keep-going"),
        fake_stdout="parallel quiet diagnostic",
    )

    assert completed.returncode == 3
    assert "PASS [backend] > uv run ruff format --check . ../scripts" in completed.stdout
    assert "FAIL [frontend] > npm run lint (exit 3)" in completed.stdout
    assert "parallel quiet diagnostic" not in completed.stdout
    assert "parallel quiet diagnostic" in completed.stderr


@pytest.mark.skipif(sys.platform == "win32", reason="SIGINT delivery differs on Windows")
def test_parallel_sigint_terminates_both_scopes(tmp_path: Path) -> None:
    bin_dir, _ = _fake_tools(tmp_path)
    project = _project(tmp_path, "web", "check")
    pid_dir = tmp_path / "pids"
    pid_dir.mkdir()

    proc = subprocess.Popen(
        [sys.executable, str(project / "scripts" / "check.py")],
        cwd=project,
        env=_dev_env(bin_dir, {"FAKE_PID_DIR": str(pid_dir), "FAKE_SLEEP_ON": "both"}),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            if (pid_dir / "uv.pid").exists() and (pid_dir / "npm.pid").exists():
                break
            time.sleep(0.05)
        assert (pid_dir / "uv.pid").exists()
        assert (pid_dir / "npm.pid").exists()
        proc.send_signal(signal.SIGINT)
        _, stderr = proc.communicate(timeout=5)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()

    assert proc.returncode == 130
    assert "Traceback" not in stderr
    uv_pid = int((pid_dir / "uv.pid").read_text(encoding="utf-8"))
    npm_pid = int((pid_dir / "npm.pid").read_text(encoding="utf-8"))
    assert _wait_for_pid_gone(uv_pid)
    assert _wait_for_pid_gone(npm_pid)


def test_quiet_flag_prints_pass_and_hides_stdout(tmp_path: Path) -> None:
    bin_dir, _ = _fake_tools(tmp_path)
    project = _project(tmp_path, "base", "check")

    completed = _run(bin_dir, project, "check", args=("--quiet",), fake_stdout="noisy tool output")

    assert completed.returncode == 0, completed.stderr
    assert "noisy tool output" not in completed.stdout
    assert "noisy tool output" not in completed.stderr
    assert "PASS > uv run ruff format --check ." in completed.stdout
    assert "PASS > uv run pytest" in completed.stdout


def test_quiet_flag_dumps_output_on_failure(tmp_path: Path) -> None:
    bin_dir, _ = _fake_tools(tmp_path)
    project = _project(tmp_path, "base", "check")

    completed = _run(
        bin_dir,
        project,
        "check",
        fail_on="uv run ruff check .",
        args=("--quiet", "--keep-going"),
        fake_stdout="detailed diagnostic line",
    )

    assert completed.returncode == 3
    assert "PASS > uv run ruff format --check ." in completed.stdout
    assert "FAIL > uv run ruff check . (exit 3)" in completed.stdout
    assert "detailed diagnostic line" not in completed.stdout
    assert "detailed diagnostic line" in completed.stderr


def test_suppression_check_python(tmp_path: Path) -> None:
    bin_dir, _ = _fake_tools(tmp_path)
    project = _project(tmp_path, "base", "check")
    src = project / "src" / "demo"
    src.mkdir(parents=True)
    (src / "allowed.py").write_text(
        "x = 1  # type: ignore[assignment]\ny = 2  # noqa: E501\n",
        encoding="utf-8",
    )

    clean = _run(bin_dir, project, "check", args=("--fast", "--quiet"))
    assert clean.returncode == 0, clean.stderr

    (src / "bad.py").write_text(
        "from typing import Any, cast\na = cast(Any, 1)\nb = 2  # type: ignore\nc = 3  # noqa\n",
        encoding="utf-8",
    )
    failed = _run(bin_dir, project, "check", args=("--fast", "--quiet"))
    assert failed.returncode == 1
    assert "cast(Any" in failed.stderr
    assert "type: ignore" in failed.stderr
    assert "noqa" in failed.stderr


def test_suppression_check_typescript(tmp_path: Path) -> None:
    bin_dir, _ = _fake_tools(tmp_path)
    project = _project(tmp_path, "web", "check")
    src = project / "frontend" / "src"
    (src / "test").mkdir(parents=True)
    (src / "App.test.tsx").write_text("const x = 1 as unknown as string;\n", encoding="utf-8")
    (src / "foo.spec.ts").write_text("// eslint-disable-next-line\n", encoding="utf-8")
    (src / "types.d.ts").write_text("const y = 1 as unknown as string;\n", encoding="utf-8")
    (src / "test" / "setup.ts").write_text("const z = 1 as unknown as string;\n", encoding="utf-8")

    clean = _run(bin_dir, project, "check", args=("--frontend", "--fast", "--quiet"))
    assert clean.returncode == 0, clean.stderr

    (src / "bad.ts").write_text(
        "export const a = 1 as unknown as string;\n// eslint-disable-next-line\n",
        encoding="utf-8",
    )
    failed = _run(bin_dir, project, "check", args=("--frontend", "--fast", "--quiet"))
    assert failed.returncode == 1
    assert "as unknown as" in failed.stderr
    assert "eslint-disable" in failed.stderr


def _dev_project(case_dir: Path, template_profile: str) -> Path:
    project = case_dir / "project"
    (project / "scripts").mkdir(parents=True)
    (project / "backend").mkdir()
    (project / "frontend").mkdir()
    text = (TEMPLATES / template_profile / "dev.py").read_text(encoding="utf-8")
    rendered = text.replace("__PACKAGE_NAME__", "demo_app").replace(
        "__BACKEND_PACKAGE_NAME__", "demo_app_backend"
    )
    (project / "scripts" / "dev.py").write_text(rendered, encoding="utf-8")
    return project


def _dev_env(bin_dir: Path, extra: dict[str, str] | None = None) -> dict[str, str]:
    env = {"PATH": str(bin_dir), "VIRTUAL_ENV": "/caller/venv"}
    for name in ("SYSTEMROOT", "COMSPEC", "PATHEXT"):
        if name in os.environ:
            env[name] = os.environ[name]
    if extra:
        env.update(extra)
    return env


def _pid_alive(pid: int) -> bool:
    if sys.platform == "win32":
        result = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}"], capture_output=True, text=True, check=False
        )
        return str(pid) in result.stdout
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _wait_for_pid_gone(pid: int, timeout: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout
    while _pid_alive(pid) and time.monotonic() < deadline:
        time.sleep(0.05)
    return not _pid_alive(pid)


def test_base_dev_runs_package_and_forwards_args(tmp_path: Path) -> None:
    bin_dir, log = _fake_tools(tmp_path)
    project = _dev_project(tmp_path, "base")

    completed = subprocess.run(
        [sys.executable, str(project / "scripts" / "dev.py"), "--flag", "value"],
        cwd=project / "backend",
        env=_dev_env(bin_dir),
        capture_output=True,
        text=True,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr
    assert _calls(log) == ["uv run python -m demo_app --flag value | cwd=project | venv=unset"]


def test_base_dev_missing_uv(tmp_path: Path) -> None:
    bin_dir, _ = _fake_tools(tmp_path, tools=())
    project = _dev_project(tmp_path, "base")

    completed = subprocess.run(
        [sys.executable, str(project / "scripts" / "dev.py")],
        cwd=project,
        env=_dev_env(bin_dir),
        capture_output=True,
        text=True,
        check=False,
    )

    assert completed.returncode != 0
    assert "error: 'uv' was not found on PATH" in completed.stderr
    assert "Traceback" not in completed.stderr


def test_base_dev_propagates_failure(tmp_path: Path) -> None:
    bin_dir, _ = _fake_tools(tmp_path)
    project = _dev_project(tmp_path, "base")

    completed = subprocess.run(
        [sys.executable, str(project / "scripts" / "dev.py")],
        cwd=project,
        env=_dev_env(bin_dir, {"FAKE_FAIL_ON": "uv run python -m demo_app"}),
        capture_output=True,
        text=True,
        check=False,
    )

    assert completed.returncode == 3


def test_web_dev_missing_tool_starts_nothing(tmp_path: Path) -> None:
    bin_dir, log = _fake_tools(tmp_path, tools=("uv",))
    project = _dev_project(tmp_path, "web")

    completed = subprocess.run(
        [sys.executable, str(project / "scripts" / "dev.py")],
        cwd=project,
        env=_dev_env(bin_dir),
        capture_output=True,
        text=True,
        check=False,
    )

    assert completed.returncode != 0
    assert "error: 'npm' was not found on PATH" in completed.stderr
    assert "Traceback" not in completed.stderr
    assert _calls(log) == []


def test_web_dev_starts_both_and_stops_sibling_on_exit(tmp_path: Path) -> None:
    bin_dir, log = _fake_tools(tmp_path)
    project = _dev_project(tmp_path, "web")
    pid_dir = tmp_path / "pids"
    pid_dir.mkdir()

    completed = subprocess.run(
        [sys.executable, str(project / "scripts" / "dev.py")],
        cwd=project / "backend",
        env=_dev_env(
            bin_dir,
            {
                "FAKE_PID_DIR": str(pid_dir),
                "FAKE_SLEEP_ON": "npm",
                "FAKE_WAIT_FOR": "npm",
                "FAKE_FAIL_ON": "uv run uvicorn demo_app_backend.main:app --reload",
            },
        ),
        capture_output=True,
        text=True,
        check=False,
    )

    assert completed.returncode == 3
    assert sorted(_calls(log)) == sorted(
        [
            "uv run uvicorn demo_app_backend.main:app --reload | cwd=backend | venv=unset",
            "npm run dev | cwd=frontend | venv=unset",
        ]
    )
    npm_pid = int((pid_dir / "npm.pid").read_text(encoding="utf-8"))
    assert _wait_for_pid_gone(npm_pid)


@pytest.mark.skipif(sys.platform == "win32", reason="SIGINT delivery differs on Windows")
def test_web_dev_sigint_terminates_both(tmp_path: Path) -> None:
    bin_dir, log = _fake_tools(tmp_path)
    project = _dev_project(tmp_path, "web")
    pid_dir = tmp_path / "pids"
    pid_dir.mkdir()

    proc = subprocess.Popen(
        [sys.executable, str(project / "scripts" / "dev.py")],
        cwd=project,
        env=_dev_env(bin_dir, {"FAKE_PID_DIR": str(pid_dir), "FAKE_SLEEP_ON": "both"}),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            if (pid_dir / "uv.pid").exists() and (pid_dir / "npm.pid").exists():
                break
            time.sleep(0.05)
        assert (pid_dir / "uv.pid").exists()
        assert (pid_dir / "npm.pid").exists()
        proc.send_signal(signal.SIGINT)
        _, stderr = proc.communicate(timeout=5)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()

    assert proc.returncode == 0
    assert "Traceback" not in stderr
    assert len(_calls(log)) == 2
    uv_pid = int((pid_dir / "uv.pid").read_text(encoding="utf-8"))
    npm_pid = int((pid_dir / "npm.pid").read_text(encoding="utf-8"))
    assert _wait_for_pid_gone(uv_pid)
    assert _wait_for_pid_gone(npm_pid)


def _expand_npm_commands(
    npm_invocations: Sequence[str], scripts: dict[str, str]
) -> list[list[str]]:
    """Expand ``npm run <script> ...`` commands into individual shell subcommand token lists."""
    expanded: list[list[str]] = []
    for invocation in npm_invocations:
        tokens = shlex.split(invocation)
        if len(tokens) >= 3 and tokens[:2] == ["npm", "run"]:
            script_body = scripts.get(tokens[2], "")
            for segment in re.split(r"\s*(?:&&|\|\||;)\s*", script_body):
                part_tokens = shlex.split(segment)
                if part_tokens:
                    expanded.append(part_tokens)
    return expanded


def _ci_frontend_npm_invocations(ci_text: str) -> list[str]:
    frontend_section = ci_text.split("\n  frontend:\n", maxsplit=1)[1]
    frontend_section = re.split(r"\n  [A-Za-z0-9_-]+:\n", frontend_section, maxsplit=1)[0]
    return re.findall(r"npm run [A-Za-z0-9:_-]+", frontend_section)


@pytest.mark.parametrize("profile", SPLIT_PROFILES)
def test_frontend_workflows_deduplicate_tsc_and_eslint(tmp_path: Path, profile: str) -> None:
    project = tmp_path / "demo-app"
    project.mkdir()
    create(
        parse_args(["--name", "demo-app", "--profile", profile]),
        FakeRunner(project),
        project,
        tmp_path,
    )

    package = json.loads((project / "frontend/package.json").read_text(encoding="utf-8"))
    scripts: dict[str, str] = package["scripts"]
    assert scripts["build"] == "tsc -b && vite build"
    assert scripts["build:bundle"] == "vite build"
    assert scripts["typecheck"] == "tsc -b"
    if profile == "web":
        assert "--max-warnings=0" in scripts["lint:fix"]

    workflows: dict[str, list[str]] = {}
    for task in TASKS:
        bin_dir, log = _fake_tools(tmp_path / f"tools-{task}")
        completed = _run(bin_dir, project, task, args=("--frontend",))
        assert completed.returncode == 0, completed.stderr
        workflows[f"scripts/{task}.py"] = [call.split(" | ", 1)[0] for call in _calls(log)]

    pre_commit = (project / ".pre-commit-config.yaml").read_text(encoding="utf-8")
    assert "entry: uv run scripts/check.py" in pre_commit
    workflows["pre-push"] = workflows["scripts/check.py"]

    ci_text = (project / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    workflows["ci.yml"] = _ci_frontend_npm_invocations(ci_text)

    for workflow_name, invocations in workflows.items():
        subcommands = _expand_npm_commands(invocations, scripts)
        tsc_count = sum(1 for cmd in subcommands if cmd[0] == "tsc")
        eslint_count = sum(1 for cmd in subcommands if cmd[0] == "eslint")
        vite_build_count = sum(1 for cmd in subcommands if cmd[:2] == ["vite", "build"])
        assert tsc_count == 1, f"{profile} {workflow_name}: expected 1 tsc run, got {tsc_count}"
        assert eslint_count == 1, (
            f"{profile} {workflow_name}: expected 1 eslint run, got {eslint_count}"
        )
        assert vite_build_count == 1, (
            f"{profile} {workflow_name}: expected 1 vite build run, got {vite_build_count}"
        )


def _sync_fake_tools(case_dir: Path, *, dts_output: str = "export type A = string;\r\n") -> Path:
    bin_dir = case_dir / "bin"
    source_dir = case_dir / "fakes"
    bin_dir.mkdir(parents=True)
    source_dir.mkdir()
    uv_body = "import json, sys\nprint(json.dumps({'openapi': '3.1.0', 'paths': {}}))\n"
    npm_body = (
        "import pathlib, sys\n"
        "out = pathlib.Path(sys.argv[sys.argv.index('-o') + 1])\n"
        f"out.write_bytes({dts_output.encode('utf-8')!r})\n"
    )
    for tool, body in (("uv", uv_body), ("npm", npm_body)):
        if sys.platform == "win32":
            source = source_dir / f"{tool}.py"
            source.write_text(body, encoding="utf-8")
            shim = f'@"{sys.executable}" "{source}" %*\r\n@exit /b %errorlevel%\r\n'
            (bin_dir / f"{tool}.cmd").write_bytes(shim.encode())
        else:
            script = bin_dir / tool
            script.write_text(f"#!{sys.executable}\n{body}", encoding="utf-8")
            script.chmod(0o755)
    return bin_dir


def _sync_project(case_dir: Path) -> Path:
    project = case_dir / "project"
    (project / "scripts").mkdir(parents=True)
    pkg = project / "backend" / "src" / "demo_backend"
    pkg.mkdir(parents=True)
    (pkg / "main.py").write_text("app = object()\n", encoding="utf-8")
    (project / "frontend").mkdir()
    shutil.copyfile(
        TEMPLATES / "web" / "sync_api_types.py",
        project / "scripts" / "sync_api_types.py",
    )
    return project


def test_sync_api_types_writes_schema_normalized_lf(tmp_path: Path) -> None:
    bin_dir = _sync_fake_tools(tmp_path, dts_output="export type Health = string;\r\n")
    project = _sync_project(tmp_path)

    completed = subprocess.run(
        [sys.executable, str(project / "scripts" / "sync_api_types.py")],
        cwd=project,
        env=_dev_env(bin_dir),
        capture_output=True,
        text=True,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr
    schema = project / "frontend" / "src" / "api" / "schema.d.ts"
    assert schema.read_bytes() == b"export type Health = string;\n"


def test_sync_api_types_check_passes_when_in_sync(tmp_path: Path) -> None:
    bin_dir = _sync_fake_tools(tmp_path, dts_output="export type Health = string;\n")
    project = _sync_project(tmp_path)
    schema = project / "frontend" / "src" / "api" / "schema.d.ts"
    schema.parent.mkdir(parents=True)
    schema.write_text("export type Health = string;\n", encoding="utf-8")

    completed = subprocess.run(
        [sys.executable, str(project / "scripts" / "sync_api_types.py"), "--check"],
        cwd=project,
        env=_dev_env(bin_dir),
        capture_output=True,
        text=True,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr


def test_sync_api_types_check_fails_when_stale_or_missing(tmp_path: Path) -> None:
    bin_dir = _sync_fake_tools(tmp_path, dts_output="export type Health = string;\n")
    project = _sync_project(tmp_path)

    missing = subprocess.run(
        [sys.executable, str(project / "scripts" / "sync_api_types.py"), "--check"],
        cwd=project,
        env=_dev_env(bin_dir),
        capture_output=True,
        text=True,
        check=False,
    )
    assert missing.returncode == 1
    assert "uv run scripts/sync_api_types.py" in missing.stderr

    schema = project / "frontend" / "src" / "api" / "schema.d.ts"
    schema.parent.mkdir(parents=True)
    schema.write_text("export type Health = number;\n", encoding="utf-8")
    stale = subprocess.run(
        [sys.executable, str(project / "scripts" / "sync_api_types.py"), "--check"],
        cwd=project,
        env=_dev_env(bin_dir),
        capture_output=True,
        text=True,
        check=False,
    )
    assert stale.returncode == 1
    assert "out of sync" in stale.stderr


def test_sync_api_types_errors_when_backend_package_missing(tmp_path: Path) -> None:
    bin_dir = _sync_fake_tools(tmp_path)
    project = tmp_path / "project"
    (project / "scripts").mkdir(parents=True)
    (project / "backend" / "src").mkdir(parents=True)
    (project / "frontend").mkdir()
    shutil.copyfile(
        TEMPLATES / "web" / "sync_api_types.py",
        project / "scripts" / "sync_api_types.py",
    )

    completed = subprocess.run(
        [sys.executable, str(project / "scripts" / "sync_api_types.py")],
        cwd=project,
        env=_dev_env(bin_dir),
        capture_output=True,
        text=True,
        check=False,
    )

    assert completed.returncode != 0
    assert "backend package" in completed.stderr.lower()


def test_fake_tools_log_is_safe_under_concurrent_writes(tmp_path: Path) -> None:
    bin_dir, log = _fake_tools(tmp_path)
    work = tmp_path / "work"
    work.mkdir()
    env = _dev_env(bin_dir)
    procs: list[subprocess.Popen[str]] = []
    expected: list[str] = []
    for idx in range(8):
        for tool in ("uv", "npm"):
            exe = shutil.which(tool, path=str(bin_dir))
            assert exe is not None
            arg = f"call-{tool}-{idx}"
            expected.append(f"{tool} {arg} | cwd=work | venv=/caller/venv")
            procs.append(
                subprocess.Popen(
                    [exe, arg],
                    cwd=work,
                    env=env,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                )
            )
    for proc in procs:
        _, stderr = proc.communicate(timeout=10)
        assert proc.returncode == 0, stderr
    calls = _calls(log)
    assert len(calls) == 16
    assert sorted(calls) == sorted(expected)
