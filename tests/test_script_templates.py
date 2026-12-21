"""Contract for the generated scripts/check.py and scripts/fix.py templates.

Each template runs as a real subprocess against fake ``uv`` and ``npm`` tools,
written in Python and placed alone on PATH. Every fake logs
``<tool> <args> | cwd=<folder name> | venv=<VIRTUAL_ENV or unset>`` and exits 3
when ``<tool> <args>`` matches a line in ``$FAKE_FAIL_ON``.
"""

import os
import shutil
import signal
import subprocess
import sys
import time
from collections.abc import Sequence
from pathlib import Path

import pytest

from reposeed.profiles import PROFILES as SCAFFOLD_PROFILES

ROOT = Path(__file__).resolve().parent.parent
TEMPLATES = ROOT / "src" / "reposeed" / "templates" / "scripts"
PROFILES = ("base", "web", "game")
SPLIT_PROFILES = ("web", "game")
TASKS = ("check", "fix")
CASES = [(profile, task) for profile in PROFILES for task in TASKS]
CASE_IDS = [f"{profile}-{task}" for profile, task in CASES]
SPLIT_CASES = [(profile, task) for profile in SPLIT_PROFILES for task in TASKS]
SPLIT_CASE_IDS = [f"{profile}-{task}" for profile, task in SPLIT_CASES]

HELPER_START = "# --- shared helper ---"
HELPER_END = "# --- end shared helper ---"

FAKE_TOOL = """\
import os
import sys
import time
from pathlib import Path

line = " ".join([{tool!r}, *sys.argv[1:]])
venv = os.environ.get("VIRTUAL_ENV", "unset")
with open({log!r}, "a", encoding="utf-8") as log:
    log.write(f"{{line}} | cwd={{Path.cwd().name}} | venv={{venv}}\\n")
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
fail_on = {{item for item in os.environ.get("FAKE_FAIL_ON", "").splitlines() if item}}
sys.exit(3 if line in fail_on else 0)
"""


def _fake_tools(case_dir: Path, tools: tuple[str, ...] = ("uv", "npm")) -> tuple[Path, Path]:
    """Write the fakes and return the folder to put on PATH and the call log."""
    bin_dir = case_dir / "bin"
    source_dir = case_dir / "fakes"  # Kept off PATH so a .PY in PATHEXT cannot match.
    log = case_dir / "calls.log"
    bin_dir.mkdir(parents=True)
    source_dir.mkdir()
    log.write_text("", encoding="utf-8")
    for tool in tools:
        body = FAKE_TOOL.format(tool=tool, log=str(log))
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


def _project(case_dir: Path, profile: str, task: str) -> Path:
    project = case_dir / "project"
    (project / "scripts").mkdir(parents=True)
    (project / "backend").mkdir()
    (project / "frontend").mkdir()
    shutil.copyfile(TEMPLATES / profile / f"{task}.py", project / "scripts" / f"{task}.py")
    return project


def _run(
    bin_dir: Path,
    project: Path,
    task: str,
    fail_on: str = "",
    args: Sequence[str] = (),
    extra_env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run a template from backend/ with only the fakes on PATH and a caller VIRTUAL_ENV."""
    env = {"PATH": str(bin_dir), "VIRTUAL_ENV": "/caller/venv", "FAKE_FAIL_ON": fail_on}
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


def _assert_scope_order(calls: list[str], profile: str, task: str, project_name: str) -> None:
    expected_py = _expected_python_steps(profile, task, project_name)
    expected_fe = _expected_frontend_steps(profile, task)
    if profile == "base":
        assert calls == expected_py
        return
    py_calls = [call for call in calls if call.startswith("uv ")]
    fe_calls = [call for call in calls if call.startswith("npm ")]
    assert py_calls == expected_py
    assert fe_calls == expected_fe
    assert len(calls) == len(expected_py) + len(expected_fe)


def _calls(log: Path) -> list[str]:
    return log.read_text(encoding="utf-8").splitlines()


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
    python_steps += ["uv run pyright", "uv run pytest"]
    return [f"{step} | cwd={python_cwd} | venv=unset" for step in python_steps]


def _expected_frontend_steps(profile: str, task: str) -> list[str]:
    prefix = ["npm run lint:fix"] if task == "fix" else []
    npm_steps = {
        "base": [],
        "web": [*prefix, "npm run lint", "npm run typecheck", "npm run test", "npm run build"],
        "game": [
            *prefix,
            "npm run lint",
            "npm run typecheck",
            "npm run test --if-present",
            "npm run test:e2e --if-present",
            "npm run build",
        ],
    }[profile]
    return [f"{step} | cwd=frontend | venv=unset" for step in npm_steps]


def _expected_steps(profile: str, task: str, project_name: str) -> list[str]:
    return _expected_python_steps(profile, task, project_name) + _expected_frontend_steps(
        profile, task
    )


@pytest.mark.parametrize(("profile", "task"), CASES, ids=CASE_IDS)
def test_template_exists(profile: str, task: str) -> None:
    assert (TEMPLATES / profile / f"{task}.py").is_file()


def test_every_profile_uses_a_tested_template() -> None:
    # desktop has no scripts/desktop/; it ships the base scripts, covered as "base" here.
    tested = {f"scripts/{profile}/{task}.py" for profile, task in CASES} | {
        "scripts/base/dev.py",
        "scripts/web/dev.py",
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
        *(f"scripts/{profile}/{task}.py" for profile, task in CASES),
        "scripts/base/dev.py",
        "scripts/web/dev.py",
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


def _shared_helper(path: Path) -> list[str]:
    lines = path.read_text(encoding="utf-8").splitlines()
    assert HELPER_START in lines, f"No shared helper block in {path}"
    assert HELPER_END in lines, f"No shared helper block in {path}"
    return lines[lines.index(HELPER_START) : lines.index(HELPER_END) + 1]


def test_shared_helper_identical() -> None:
    reference = _shared_helper(TEMPLATES / "base" / "check.py")
    for profile, task in CASES:
        assert _shared_helper(TEMPLATES / profile / f"{task}.py") == reference, (profile, task)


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
    _assert_scope_order(_calls(log), profile, task, project.name)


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
    assert "Failed steps (4):" in completed.stderr
    assert _calls(log) == _expected_frontend_steps("web", "check")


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
    # 8 steps * (1 header line + 3 output lines) = 32 contiguous lines.
    assert len(lines) == 32
    for offset in range(0, len(lines), 4):
        header = lines[offset]
        assert header.startswith(("[backend] > ", "[frontend] > "))
        tool = "uv" if header.startswith("[backend] > ") else "npm"
        cmd = header.split(" > ", 1)[1]
        assert lines[offset + 1 : offset + 4] == [
            f"{tool}|{cmd}|line-0",
            f"{tool}|{cmd}|line-1",
            f"{tool}|{cmd}|line-2",
        ]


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
