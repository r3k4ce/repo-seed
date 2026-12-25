"""Real scaffolds: every profile is created with the real tools and its checks pass.

Slow and network-bound, so deselected by default; run with ``uv run pytest -m e2e``.
The game profile downloads Playwright Chromium and runs only with ``REPOSEED_E2E_GAME=1``.
"""

import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from reposeed.profiles import PROFILES

pytestmark = pytest.mark.e2e

# Folder below the project root to run check.py from, to show that the scripts
# resolve paths from their own location rather than the caller's.
SUBFOLDER = {"base": "tests", "desktop": "tests", "web": "backend", "game": "backend"}


def _env(profile: str) -> dict[str, str]:
    # The outer `uv run pytest` points VIRTUAL_ENV at RepoSeed's own environment;
    # uv inside the generated project must use the project's.
    env = {key: value for key, value in os.environ.items() if key != "VIRTUAL_ENV"}
    if profile == "desktop":
        env["QT_QPA_PLATFORM"] = "offscreen"
    return env


def _run(command: list[str], cwd: Path, env: dict[str, str]) -> None:
    completed = subprocess.run(command, cwd=cwd, env=env, check=False)
    assert completed.returncode == 0, f"{command} failed in {cwd}"


@pytest.mark.parametrize("profile", list(PROFILES))
def test_scaffold_checks_pass(profile: str, tmp_path: Path) -> None:
    if profile == "game" and os.environ.get("REPOSEED_E2E_GAME") != "1":
        pytest.skip("set REPOSEED_E2E_GAME=1 to run the game e2e")
    uv = shutil.which("uv")
    assert uv is not None, "uv is not on PATH"
    name = f"{profile}-demo"
    project = tmp_path / name
    project.mkdir()
    env = _env(profile)

    _run(
        [
            sys.executable,
            "-m",
            "reposeed",
            "--profile",
            profile,
            "--name",
            name,
            "--no-git",
            "--no-install-hooks",
            "--no-github-actions",
        ],
        project,
        env,
    )
    for script in ("scripts/check.py", "scripts/fix.py", "scripts/check.py"):
        _run([uv, "run", script], project, env)
    _run([uv, "run", "../scripts/check.py"], project / SUBFOLDER[profile], env)
    if profile == "base":
        completed = subprocess.run(
            [uv, "run", "scripts/dev.py"],
            cwd=project,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert completed.returncode == 0, completed.stderr
        assert "base-demo" in completed.stdout


def test_scaffold_target_directory_mode(tmp_path: Path) -> None:
    uv = shutil.which("uv")
    assert uv is not None, "uv is not on PATH"
    env = _env("base")
    project = tmp_path / "target-demo"

    _run(
        [
            sys.executable,
            "-m",
            "reposeed",
            "target-demo",
            "--no-git",
            "--no-install-hooks",
            "--no-github-actions",
        ],
        tmp_path,
        env,
    )
    assert project.is_dir()
    _run([uv, "run", "scripts/check.py"], project, env)


@pytest.mark.parametrize("profile", ["base", "web", "game"])
def test_scaffold_docker_checks_pass(profile: str, tmp_path: Path) -> None:
    if profile == "game" and os.environ.get("REPOSEED_E2E_GAME") != "1":
        pytest.skip("set REPOSEED_E2E_GAME=1 to run the game e2e")
    uv = shutil.which("uv")
    assert uv is not None, "uv is not on PATH"
    name = f"{profile}-docker-check"
    project = tmp_path / name
    project.mkdir()
    env = _env(profile)

    _run(
        [
            sys.executable,
            "-m",
            "reposeed",
            "--profile",
            profile,
            "--name",
            name,
            "--docker",
            "--no-git",
            "--no-install-hooks",
        ],
        project,
        env,
    )
    assert (project / "Dockerfile").is_file()
    assert (project / ".dockerignore").is_file()
    assert (project / ".github/workflows/ci.yml").is_file()
    _run([uv, "run", "scripts/check.py"], project, env)


def _fetch_text(url: str) -> tuple[int, str]:
    try:
        with urllib.request.urlopen(url, timeout=5) as response:
            return int(response.status), response.read().decode("utf-8")
    except urllib.error.HTTPError as error:
        return int(error.code), error.read().decode("utf-8", errors="replace")


def _wait_for_health(base_url: str, expected_project: str) -> None:
    deadline = time.monotonic() + 15.0
    last_error = ""
    while time.monotonic() < deadline:
        try:
            status, body = _fetch_text(f"{base_url}/api/health")
            if status == 200 and json.loads(body) == {"status": "ok", "project": expected_project}:
                return
            last_error = f"HTTP {status}: {body}"
        except (OSError, json.JSONDecodeError) as error:
            last_error = str(error)
        time.sleep(0.25)
    raise AssertionError(f"Container health check did not pass: {last_error}")


def _verify_web_container(docker: str, tag: str, name: str) -> None:
    cid = ""
    try:
        started = subprocess.run(
            [docker, "run", "-d", "-p", "127.0.0.1::8000", tag],
            check=True,
            capture_output=True,
            text=True,
        )
        cid = started.stdout.strip()
        port_output = subprocess.run(
            [docker, "port", cid, "8000"],
            check=True,
            capture_output=True,
            text=True,
        )
        host_port = port_output.stdout.strip().splitlines()[0].rsplit(":", 1)[-1]
        base_url = f"http://127.0.0.1:{host_port}"
        _wait_for_health(base_url, name)

        root_status, root_body = _fetch_text(f"{base_url}/")
        assert root_status == 200
        assert '<div id="root"></div>' in root_body

        spa_status, spa_body = _fetch_text(f"{base_url}/some/client/route")
        assert spa_status == 200
        assert '<div id="root"></div>' in spa_body

        missing_status, _ = _fetch_text(f"{base_url}/api/does-not-exist")
        assert missing_status == 404
    finally:
        if cid:
            subprocess.run([docker, "rm", "-f", cid], check=False, capture_output=True)


@pytest.mark.parametrize("profile", ["base", "web", "game"])
def test_scaffold_docker_container_smoke(profile: str, tmp_path: Path) -> None:
    if os.environ.get("REPOSEED_E2E_DOCKER") != "1":
        pytest.skip("set REPOSEED_E2E_DOCKER=1 to run Docker container e2e")
    docker = shutil.which("docker")
    assert docker is not None, "docker is not on PATH"

    name = f"{profile}-docker-demo"
    project = tmp_path / name
    project.mkdir()
    env = _env(profile)
    scaffold_cmd = [
        sys.executable,
        "-m",
        "reposeed",
        "--profile",
        profile,
        "--name",
        name,
        "--docker",
        "--no-git",
        "--no-install-hooks",
    ]
    if profile in ("web", "game"):
        scaffold_cmd.append("--no-playwright")
    _run(scaffold_cmd, project, env)

    tag = f"reposeed-e2e-{profile}-{os.getpid()}"
    try:
        _run([docker, "build", "-t", tag, "."], project, env)
        if profile == "base":
            completed = subprocess.run(
                [docker, "run", "--rm", tag],
                check=False,
                capture_output=True,
                text=True,
            )
            assert completed.returncode == 0, completed.stderr
            assert name in completed.stdout
        else:
            _verify_web_container(docker, tag, name)
    finally:
        subprocess.run([docker, "rmi", "-f", tag], check=False, capture_output=True)
