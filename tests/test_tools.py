from collections.abc import Sequence
from pathlib import Path

import pytest

from reposeed.tools import (
    CommandError,
    SetupError,
    SubprocessRunner,
    extract_version,
    require_node,
    require_uv,
    version_at_least,
)


class StubRunner:
    def __init__(self, tools: dict[str, str], outputs: dict[str, str] | None = None) -> None:
        self.tools = tools
        self.outputs = outputs or {}

    def run(self, command: Sequence[str], cwd: Path) -> None:
        raise AssertionError("run must not be called")

    def which(self, name: str) -> str | None:
        return self.tools.get(name)

    def output(self, command: Sequence[str]) -> str:
        return self.outputs.get(command[0], "")


def test_version_at_least() -> None:
    assert version_at_least("0.13.3", "0.5.0")
    assert not version_at_least("21.9.0", "22.13.0")
    assert version_at_least("22.13.0", "22.13.0")
    assert version_at_least("1.10", "1.9.9")


def test_extract_version() -> None:
    assert extract_version("uv 0.13.3 (x86_64-unknown-linux-gnu)") == "0.13.3"
    assert extract_version("v22.13.0") == "22.13.0"
    assert extract_version("no digits") is None


def test_require_uv_missing() -> None:
    with pytest.raises(SetupError) as info:
        require_uv(StubRunner({}), "0.5.0")
    assert str(info.value) == (
        "uv was not found on PATH. Install uv from https://docs.astral.sh/uv/, then rerun reposeed."
    )


def test_require_uv_unreadable_version() -> None:
    runner = StubRunner({"uv": "/bin/uv"}, {"uv": "garbage"})
    with pytest.raises(SetupError) as info:
        require_uv(runner, "0.5.0")
    assert str(info.value) == "Could not read the uv version from 'uv --version'."


def test_require_uv_too_old() -> None:
    runner = StubRunner({"uv": "/bin/uv"}, {"uv": "uv 0.4.0"})
    with pytest.raises(SetupError) as info:
        require_uv(runner, "0.5.0")
    assert str(info.value) == (
        "uv 0.4.0 is too old. RepoSeed needs uv 0.5.0 or newer. Run 'uv self update' and retry."
    )


def test_require_uv_ok() -> None:
    require_uv(StubRunner({"uv": "/bin/uv"}, {"uv": "uv 0.13.3 (abc)"}), "0.5.0")


@pytest.mark.parametrize(
    ("tools", "expected"),
    [
        (
            {},
            "node and npm were not found on PATH. "
            "Install Node.js from https://nodejs.org/, then rerun reposeed.",
        ),
        (
            {"node": "/bin/node"},
            "npm was not found on PATH. "
            "Install Node.js from https://nodejs.org/, then rerun reposeed.",
        ),
        (
            {"npm": "/bin/npm"},
            "node was not found on PATH. "
            "Install Node.js from https://nodejs.org/, then rerun reposeed.",
        ),
    ],
    ids=["both-missing", "npm-missing", "node-missing"],
)
def test_require_node_missing(tools: dict[str, str], expected: str) -> None:
    with pytest.raises(SetupError) as info:
        require_node(StubRunner(tools), "22.13.0", "web")
    assert str(info.value) == expected


def test_require_node_unreadable_version() -> None:
    runner = StubRunner({"node": "/bin/node", "npm": "/bin/npm"}, {"node": ""})
    with pytest.raises(SetupError) as info:
        require_node(runner, "22.13.0", "web")
    assert str(info.value) == "Could not read the Node.js version from 'node --version'."


def test_require_node_too_old() -> None:
    runner = StubRunner({"node": "/bin/node", "npm": "/bin/npm"}, {"node": "v21.0.0"})
    with pytest.raises(SetupError) as info:
        require_node(runner, "22.13.0", "web")
    assert str(info.value) == (
        "Node.js 21.0.0 is too old. RepoSeed needs Node.js 22.13.0 or newer for the web profile."
    )


def test_require_node_ok() -> None:
    runner = StubRunner({"node": "/bin/node", "npm": "/bin/npm"}, {"node": "v22.13.0"})
    require_node(runner, "22.13.0", "game")


def test_command_error_fields() -> None:
    error = CommandError(["uv", "init"], 3)
    assert error.command == ("uv", "init")
    assert error.code == 3


def test_subprocess_runner_missing_tool(tmp_path: Path) -> None:
    with pytest.raises(SetupError) as info:
        SubprocessRunner().run(["definitely-not-a-real-tool-xyz"], tmp_path)
    assert str(info.value) == "'definitely-not-a-real-tool-xyz' was not found on PATH."


def test_subprocess_runner_run_and_failure(tmp_path: Path) -> None:
    import sys

    runner = SubprocessRunner()
    runner.run([sys.executable, "-c", "import sys; sys.exit(0)"], tmp_path)
    with pytest.raises(CommandError) as info:
        runner.run([sys.executable, "-c", "import sys; sys.exit(7)"], tmp_path)
    assert info.value.code == 7
    assert info.value.command[1:] == ("-c", "import sys; sys.exit(7)")


def test_subprocess_runner_output_and_which() -> None:
    import sys

    runner = SubprocessRunner()
    assert runner.output([sys.executable, "-c", "print('hi')"]).strip() == "hi"
    assert runner.output(["definitely-not-a-real-tool-xyz"]) == ""
    assert runner.which("definitely-not-a-real-tool-xyz") is None


def test_subprocess_runner_run_prefixed_missing_tool(tmp_path: Path) -> None:
    with pytest.raises(SetupError) as info:
        SubprocessRunner().run_prefixed(["definitely-not-a-real-tool-xyz"], tmp_path, "backend")
    assert str(info.value) == "'definitely-not-a-real-tool-xyz' was not found on PATH."


def test_subprocess_runner_run_prefixed_failure(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    import sys

    runner = SubprocessRunner()
    with pytest.raises(CommandError) as info:
        runner.run_prefixed(
            [sys.executable, "-c", "import sys; print('boom', file=sys.stderr); sys.exit(9)"],
            tmp_path,
            "frontend",
        )
    assert info.value.code == 9
    assert capsys.readouterr().out == "[frontend] boom\n"


def test_subprocess_runner_run_prefixed_concurrent_output(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    import sys
    from concurrent.futures import ThreadPoolExecutor

    runner = SubprocessRunner()
    script = (
        "import sys, time\n"
        "label = sys.argv[1]\n"
        "for i in range(10):\n"
        "    stream = sys.stderr if i % 2 else sys.stdout\n"
        "    print(f'{label}-line-{i}', file=stream, flush=True)\n"
        "    time.sleep(0.005)\n"
        "sys.stdout.write(f'{label}-tail')\n"
        "sys.stdout.flush()\n"
    )
    with ThreadPoolExecutor(max_workers=2) as executor:
        f1 = executor.submit(
            runner.run_prefixed, [sys.executable, "-c", script, "b"], tmp_path, "backend"
        )
        f2 = executor.submit(
            runner.run_prefixed, [sys.executable, "-c", script, "f"], tmp_path, "frontend"
        )
        f1.result()
        f2.result()

    lines = capsys.readouterr().out.splitlines()
    backend_lines = [line for line in lines if line.startswith("[backend] ")]
    frontend_lines = [line for line in lines if line.startswith("[frontend] ")]
    assert len(lines) == len(backend_lines) + len(frontend_lines)
    assert backend_lines == [f"[backend] b-line-{i}" for i in range(10)] + ["[backend] b-tail"]
    assert frontend_lines == [f"[frontend] f-line-{i}" for i in range(10)] + ["[frontend] f-tail"]


def test_subprocess_runner_terminate_active(tmp_path: Path) -> None:
    import sys
    import threading
    import time

    runner = SubprocessRunner()
    errors: list[BaseException] = []

    def worker() -> None:
        try:
            runner.run_prefixed(
                [sys.executable, "-c", "import time; print('ready', flush=True); time.sleep(30)"],
                tmp_path,
                "backend",
            )
        except BaseException as exc:
            errors.append(exc)

    thread = threading.Thread(target=worker)
    thread.start()
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        with runner._active_lock:  # pyright: ignore[reportPrivateUsage]
            if runner._active_procs:  # pyright: ignore[reportPrivateUsage]
                break
        time.sleep(0.01)
    runner.terminate_active()
    thread.join(timeout=5.0)
    assert not thread.is_alive()
    assert len(errors) == 1
    assert isinstance(errors[0], CommandError)


def test_subprocess_runner_run_prefixed_cp1252_stdout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import io
    import sys

    buffer = io.BytesIO()
    stream = io.TextIOWrapper(buffer, encoding="cp1252", errors="strict", newline="\n")
    monkeypatch.setattr(sys, "stdout", stream)

    SubprocessRunner().run_prefixed(
        [
            sys.executable,
            "-c",
            "import sys; sys.stdout.buffer.write('|\\u25a0| \\u2713\\n'.encode('utf-8'))",
        ],
        tmp_path,
        "frontend",
    )

    stream.flush()
    assert buffer.getvalue().decode("cp1252") == "[frontend] |?| ?\n"
