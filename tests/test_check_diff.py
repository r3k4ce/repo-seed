import json
from dataclasses import replace
from pathlib import Path

import pytest

import reposeed.check
import reposeed.create
from reposeed import __version__
from reposeed.cli import Options, main
from reposeed.create import create
from reposeed.metadata import METADATA_FILE
from reposeed.profiles import PROFILES
from reposeed.versions import bundled_versions
from tests.fakes import FakeRunner, tree

BASE = Options(
    name="demo-app",
    python="3.12",
    type_mode="standard",
    profile="base",
    no_git=False,
    no_install_hooks=False,
    no_github_actions=False,
)


def _scaffold(tmp_path: Path, options: Options = BASE) -> Path:
    project = tmp_path / "project"
    project.mkdir(parents=True)
    create(options, FakeRunner(project), project, tmp_path / "home")
    return project


@pytest.mark.parametrize("profile", list(PROFILES))
def test_check_clean_after_scaffold(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], profile: str
) -> None:
    project = _scaffold(tmp_path, replace(BASE, profile=profile))
    capsys.readouterr()

    assert main(["check", str(project)]) == 0
    captured = capsys.readouterr()
    assert captured.out == "No drift detected.\n"
    assert captured.err == ""


@pytest.mark.parametrize(
    ("profile", "playwright", "detects_pin"),
    [
        ("web", False, False),
        ("web", True, True),
        ("game", True, True),
        ("game", False, False),
    ],
)
def test_check_playwright_clean_and_pin_scoping(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    profile: str,
    playwright: bool,
    detects_pin: bool,
) -> None:
    project = _scaffold(tmp_path, replace(BASE, profile=profile, playwright=playwright))
    capsys.readouterr()

    assert main(["check", str(project)]) == 0
    assert capsys.readouterr().out == "No drift detected.\n"

    updated = dict(bundled_versions())
    updated["NPM_PLAYWRIGHT_TEST"] = "99.0.0"
    monkeypatch.setattr(reposeed.check, "bundled_versions", lambda: updated)
    expected_code = 1 if detects_pin else 0
    assert main(["check", str(project)]) == expected_code
    out = capsys.readouterr().out
    if detects_pin:
        assert "NPM_PLAYWRIGHT_TEST" in out
    else:
        assert out == "No drift detected.\n"


@pytest.mark.parametrize(
    ("profile", "docker", "detects_uv", "detects_node"),
    [
        ("base", False, False, False),
        ("base", True, True, False),
        ("web", False, False, False),
        ("web", True, True, True),
        ("game", False, False, False),
        ("game", True, True, True),
    ],
)
def test_check_docker_clean_and_pin_scoping(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    profile: str,
    docker: bool,
    detects_uv: bool,
    detects_node: bool,
) -> None:
    project = _scaffold(tmp_path, replace(BASE, profile=profile, docker=docker))
    capsys.readouterr()

    assert main(["check", str(project)]) == 0
    assert capsys.readouterr().out == "No drift detected.\n"

    updated = dict(bundled_versions())
    updated["DOCKER_UV"] = "99.0.0"
    monkeypatch.setattr(reposeed.check, "bundled_versions", lambda: updated)
    assert main(["check", str(project)]) == (1 if detects_uv else 0)
    out = capsys.readouterr().out
    if detects_uv:
        assert "DOCKER_UV" in out
    else:
        assert out == "No drift detected.\n"

    updated_node = dict(bundled_versions())
    updated_node["DOCKER_NODE"] = "99"
    monkeypatch.setattr(reposeed.check, "bundled_versions", lambda: updated_node)
    assert main(["check", str(project)]) == (1 if detects_node else 0)
    out = capsys.readouterr().out
    if detects_node:
        assert "DOCKER_NODE" in out
    else:
        assert out == "No drift detected.\n"

    if docker:
        monkeypatch.setattr(reposeed.check, "bundled_versions", bundled_versions)
        (project / "Dockerfile").write_text("# modified\n", encoding="utf-8")
        assert main(["check", str(project)]) == 1
        assert "Dockerfile (modified)" in capsys.readouterr().out


def test_check_clean_with_custom_options_and_cwd_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    options = Options(
        name="My Custom App",
        python="3.13",
        type_mode="strict",
        profile="base",
        no_git=True,
        no_install_hooks=True,
        no_github_actions=True,
    )
    project = _scaffold(tmp_path, options)
    capsys.readouterr()
    monkeypatch.chdir(project)

    assert main(["check"]) == 0
    assert capsys.readouterr().out == "No drift detected.\n"


def test_check_detects_modified_and_missing_write_files(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    project = _scaffold(tmp_path)
    (project / "scripts/check.py").write_text("# modified\n", encoding="utf-8")
    (project / ".editorconfig").unlink()
    capsys.readouterr()

    assert main(["check", str(project)]) == 1
    out = capsys.readouterr().out
    assert "Drift detected" in out
    assert "scripts/check.py (modified)" in out
    assert ".editorconfig (missing)" in out


def test_check_handles_append_files_safely(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    project = _scaffold(tmp_path)

    # User additions outside the appended block must NOT trigger drift.
    pyproject = project / "pyproject.toml"
    pyproject.write_text(
        pyproject.read_text(encoding="utf-8") + "\n[tool.custom]\nflag = true\n",
        encoding="utf-8",
    )
    gitignore = project / ".gitignore"
    gitignore.write_text(
        gitignore.read_text(encoding="utf-8") + "custom-local.log\n",
        encoding="utf-8",
    )
    capsys.readouterr()

    assert main(["check", str(project)]) == 0
    assert capsys.readouterr().out == "No drift detected.\n"

    # Modifying the appended block itself MUST trigger drift.
    pyproject.write_text(
        pyproject.read_text(encoding="utf-8").replace("line-length = 100", "line-length = 88"),
        encoding="utf-8",
    )
    assert main(["check", str(project)]) == 1
    out = capsys.readouterr().out
    assert "pyproject.toml (append block missing or modified)" in out


def test_check_detects_bundled_pin_drift(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    project = _scaffold(tmp_path)
    updated = dict(bundled_versions())
    old_ruff = updated["PY_RUFF"]
    updated["PY_RUFF"] = "9.9.9"
    monkeypatch.setattr(reposeed.check, "bundled_versions", lambda: updated)
    capsys.readouterr()

    assert main(["check", str(project)]) == 1
    out = capsys.readouterr().out
    assert "Outdated pins:" in out
    assert f"PY_RUFF: {old_ruff} -> 9.9.9" in out


def test_check_ignores_unrelated_profile_pin_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    project = _scaffold(tmp_path, BASE)
    updated = dict(bundled_versions())
    updated["NPM_PHASER"] = "99.0.0"
    monkeypatch.setattr(reposeed.check, "bundled_versions", lambda: updated)
    capsys.readouterr()

    assert main(["check", str(project)]) == 0
    assert capsys.readouterr().out == "No drift detected.\n"


def test_check_normalizes_crlf_line_endings(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    project = _scaffold(tmp_path)
    ci = project / ".github/workflows/ci.yml"
    ci.write_bytes(ci.read_bytes().replace(b"\n", b"\r\n"))
    capsys.readouterr()

    assert main(["check", str(project)]) == 0


@pytest.mark.parametrize("subcommand", ["check", "diff"])
def test_missing_or_invalid_metadata_exits_2(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], subcommand: str
) -> None:
    assert main([subcommand, str(tmp_path)]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "error: Missing .reposeed.json" in captured.err

    (tmp_path / METADATA_FILE).write_text("{broken", encoding="utf-8")
    assert main([subcommand, str(tmp_path)]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "error: Invalid JSON" in captured.err


def test_diff_clean_outputs_nothing(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    project = _scaffold(tmp_path)
    capsys.readouterr()

    assert main(["diff", str(project)]) == 0
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == ""


def test_diff_outputs_unified_diff_and_pin_table_without_mutating(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    project = _scaffold(tmp_path)
    ci = project / ".github/workflows/ci.yml"
    ci.write_text(
        ci.read_text(encoding="utf-8").replace("name: ci", "name: custom-ci"), encoding="utf-8"
    )
    pyproject = project / "pyproject.toml"
    pyproject.write_text(
        pyproject.read_text(encoding="utf-8").replace("line-length = 100", "line-length = 88"),
        encoding="utf-8",
    )

    updated = dict(bundled_versions())
    old_ruff = updated["PY_RUFF"]
    updated["PY_RUFF"] = "9.9.9"
    monkeypatch.setattr(reposeed.check, "bundled_versions", lambda: updated)
    capsys.readouterr()

    before = tree(project)
    assert main(["diff", str(project)]) == 0
    after = tree(project)

    # Strictly read-only.
    assert after == before

    out = capsys.readouterr().out
    assert "Pin changes:" in out
    assert "PY_RUFF" in out
    assert old_ruff in out
    assert "9.9.9" in out
    assert "--- a/.github/workflows/ci.yml" in out
    assert "+++ b/.github/workflows/ci.yml" in out
    assert "-name: custom-ci" in out
    assert "+name: ci" in out
    assert "# pyproject.toml (append): expected template block not found in target file" in out
    # Append file must not produce a full-file diff deleting [project].
    assert "-[project]" not in out


def test_only_filter_ignores_customized_starter_files(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    project = _scaffold(tmp_path)
    (project / "README.md").write_text("# My customized README\n", encoding="utf-8")
    (project / ".editorconfig").write_text("# modified\n", encoding="utf-8")
    capsys.readouterr()

    # Without --only, starter README.md is skipped while managed .editorconfig drift is reported.
    assert main(["check", str(project)]) == 1
    out = capsys.readouterr().out
    assert ".editorconfig (modified)" in out
    assert "README.md" not in out

    # With --only focusing on CI, .editorconfig is ignored.
    assert main(["check", str(project), "--only", ".github/workflows/ci.yml"]) == 0
    assert capsys.readouterr().out == "No drift detected.\n"

    # Modifying a filtered file triggers drift only for that file.
    (project / "scripts/check.py").write_text("# changed\n", encoding="utf-8")
    assert main(["check", str(project), "--only", "scripts/"]) == 1
    out = capsys.readouterr().out
    assert "scripts/check.py (modified)" in out
    assert ".editorconfig" not in out
    assert "README.md" not in out

    # Diff with --only (including Windows-style separator and glob) shows only matched files.
    assert main(["diff", str(project), "--only", r"scripts\*.py"]) == 0
    diff_out = capsys.readouterr().out
    assert "--- a/scripts/check.py" in diff_out
    assert "README.md" not in diff_out


@pytest.mark.parametrize("subcommand", ["check", "diff"])
def test_subcommand_help(capsys: pytest.CaptureFixture[str], subcommand: str) -> None:
    with pytest.raises(SystemExit) as info:
        main([subcommand, "-h"])
    assert info.value.code == 0
    out = capsys.readouterr().out
    assert f"reposeed {subcommand}" in out
    assert "--only" in out
    assert "--exclude" in out
    assert "--json" in out
    if subcommand == "diff":
        assert "--exit-code" in out
        assert "-e" in out
    else:
        assert "--exit-code" not in out


def _make_symlink(link: Path, target: Path, *, target_is_directory: bool = False) -> None:
    try:
        link.symlink_to(target, target_is_directory=target_is_directory)
    except (OSError, NotImplementedError) as error:
        pytest.skip(f"symlinks unavailable on this platform: {error}")


@pytest.mark.parametrize("subcommand", ["check", "diff"])
def test_inspect_rejects_file_symlink_escaping_root(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], subcommand: str
) -> None:
    project = _scaffold(tmp_path)
    secret = tmp_path / "outside_secret.txt"
    canary = "TOP_SECRET_CANARY_VALUE_98765"
    secret.write_text(f"{canary}\n", encoding="utf-8")

    editorconfig = project / ".editorconfig"
    editorconfig.unlink()
    _make_symlink(editorconfig, secret)
    capsys.readouterr()

    assert main([subcommand, str(project), "--only", ".editorconfig"]) == 1
    captured = capsys.readouterr()
    assert canary not in captured.out
    assert canary not in captured.err
    assert captured.out == ""
    assert "error: Refusing to follow symlink" in captured.err


@pytest.mark.parametrize("subcommand", ["check", "diff"])
def test_inspect_rejects_symlinked_parent_directory_escaping_root(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], subcommand: str
) -> None:
    project = _scaffold(tmp_path)
    outside_scripts = tmp_path / "outside_scripts"
    outside_scripts.mkdir()
    canary = "OUTSIDE_DIR_CANARY_VALUE_54321"
    (outside_scripts / "check.py").write_text(f"# {canary}\n", encoding="utf-8")

    scripts_dir = project / "scripts"
    for child in scripts_dir.iterdir():
        child.unlink()
    scripts_dir.rmdir()
    _make_symlink(scripts_dir, outside_scripts, target_is_directory=True)
    capsys.readouterr()

    assert main([subcommand, str(project), "--only", "scripts/check.py"]) == 1
    captured = capsys.readouterr()
    assert canary not in captured.out
    assert canary not in captured.err
    assert captured.out == ""
    assert "error: Refusing to follow symlink" in captured.err


@pytest.mark.parametrize("subcommand", ["check", "diff"])
def test_inspect_rejects_symlinked_append_file_escaping_root(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], subcommand: str
) -> None:
    project = _scaffold(tmp_path)
    secret = tmp_path / "outside_pyproject.toml"
    canary = "APPEND_CANARY_VALUE_11111"
    secret.write_text(f"# {canary}\n", encoding="utf-8")

    pyproject = project / "pyproject.toml"
    pyproject.unlink()
    _make_symlink(pyproject, secret)
    capsys.readouterr()

    assert main([subcommand, str(project), "--only", "pyproject.toml"]) == 1
    captured = capsys.readouterr()
    assert canary not in captured.out
    assert canary not in captured.err
    assert captured.out == ""
    assert "error: Refusing to follow symlink" in captured.err


@pytest.mark.parametrize("subcommand", ["check", "diff"])
def test_inspect_rejects_dangling_symlink_cleanly(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], subcommand: str
) -> None:
    project = _scaffold(tmp_path)
    editorconfig = project / ".editorconfig"
    editorconfig.unlink()
    _make_symlink(editorconfig, tmp_path / "missing_target.txt")
    capsys.readouterr()

    assert main([subcommand, str(project), "--only", ".editorconfig"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "error: Refusing to follow symlink" in captured.err


@pytest.mark.parametrize("subcommand", ["check", "diff"])
def test_inspect_rejects_symlinked_metadata_escaping_root(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], subcommand: str
) -> None:
    project = _scaffold(tmp_path)
    outside_meta = tmp_path / "outside_reposeed.json"
    outside_meta.write_bytes((project / METADATA_FILE).read_bytes())
    (project / METADATA_FILE).unlink()
    _make_symlink(project / METADATA_FILE, outside_meta)
    capsys.readouterr()

    assert main([subcommand, str(project)]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "error: Refusing to follow symlink" in captured.err


def test_inspect_works_under_symlinked_root_ancestor(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _scaffold(tmp_path / "real_root")
    link_root = tmp_path / "link_root"
    _make_symlink(link_root, tmp_path / "real_root", target_is_directory=True)
    linked_project = link_root / "project"
    capsys.readouterr()

    assert main(["check", str(linked_project)]) == 0
    assert capsys.readouterr().out == "No drift detected.\n"

    assert main(["diff", str(linked_project)]) == 0
    assert capsys.readouterr().out == ""


def test_check_and_diff_respect_persistent_metadata_exclude(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    options = replace(
        BASE,
        docker=True,
        exclude=("Dockerfile", "scripts/", ".github/workflows/*.yml"),
    )
    project = _scaffold(tmp_path, options)
    (project / "Dockerfile").write_text("# custom docker\n", encoding="utf-8")
    (project / "scripts/check.py").write_text("# custom script\n", encoding="utf-8")
    (project / ".github/workflows/ci.yml").write_text("# custom ci\n", encoding="utf-8")
    capsys.readouterr()

    assert main(["check", str(project)]) == 0
    out = capsys.readouterr().out
    assert out.startswith("No drift detected.\n")
    assert "Excluded files (" in out
    assert "  Dockerfile" in out
    assert "  scripts/check.py" in out
    assert "  .github/workflows/ci.yml" in out

    assert main(["diff", str(project)]) == 0
    assert capsys.readouterr().out == ""

    # Editing a non-excluded managed file still fails check and still lists excluded files.
    (project / ".editorconfig").write_text("# custom editorconfig\n", encoding="utf-8")
    assert main(["check", str(project)]) == 1
    out = capsys.readouterr().out
    assert ".editorconfig (modified)" in out
    assert "Dockerfile" in out
    assert "Excluded files (" in out

    assert main(["diff", str(project)]) == 0
    diff_out = capsys.readouterr().out
    assert "--- a/.editorconfig" in diff_out
    assert "--- a/Dockerfile" not in diff_out
    assert "--- a/scripts/check.py" not in diff_out
    assert "--- a/.github/workflows/ci.yml" not in diff_out


def test_check_and_diff_cli_exclude_and_precedence_over_only(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    project = _scaffold(tmp_path)
    (project / "scripts/check.py").write_text("# custom check\n", encoding="utf-8")
    (project / "scripts/fix.py").write_text("# custom fix\n", encoding="utf-8")
    (project / ".editorconfig").write_text("# custom editorconfig\n", encoding="utf-8")
    capsys.readouterr()

    # Repeatable CLI --exclude ignores matching files without modifying .reposeed.json.
    meta_before = (project / METADATA_FILE).read_bytes()
    assert (
        main(
            [
                "check",
                str(project),
                "--exclude",
                r"scripts\*.py",
                "--exclude",
                "./.editorconfig",
            ]
        )
        == 0
    )
    out = capsys.readouterr().out
    assert "No drift detected." in out
    assert "  scripts/check.py" in out
    assert "  scripts/fix.py" in out
    assert "  .editorconfig" in out
    assert (project / METADATA_FILE).read_bytes() == meta_before

    # Exclusion takes precedence over --only when a file matches both.
    assert (
        main(
            [
                "check",
                str(project),
                "--only",
                "scripts/",
                "--exclude",
                "scripts/check.py",
            ]
        )
        == 1
    )
    out = capsys.readouterr().out
    assert "scripts/fix.py (modified)" in out
    assert "scripts/check.py (modified)" not in out
    assert "Excluded files (1):" in out
    assert "  scripts/check.py" in out

    # Excluding all files matched by --only exits 0.
    assert (
        main(
            [
                "check",
                str(project),
                "--only",
                "scripts/check.py",
                "--exclude",
                "scripts/",
            ]
        )
        == 0
    )
    assert "No drift detected." in capsys.readouterr().out

    # Diff with --only and --exclude omits excluded files.
    assert (
        main(
            [
                "diff",
                str(project),
                "--only",
                "scripts/",
                "--exclude",
                "scripts/check.py",
            ]
        )
        == 0
    )
    diff_out = capsys.readouterr().out
    assert "--- a/scripts/fix.py" in diff_out
    assert "scripts/check.py" not in diff_out


@pytest.mark.parametrize(
    ("profile", "starter_files"),
    [
        (
            "base",
            (
                "src/demo_app/__main__.py",
                "tests/test_smoke.py",
                "README.md",
                "CHANGELOG.md",
                "AGENTS.md",
            ),
        ),
        (
            "desktop",
            (
                "src/demo_app/__main__.py",
                "src/demo_app/ui/main_window.py",
                "tests/test_desktop_smoke.py",
                "README.md",
            ),
        ),
        (
            "web",
            (
                "backend/src/demo_app_backend/main.py",
                "frontend/package.json",
                "frontend/src/App.tsx",
                "README.md",
                "AGENTS.md",
            ),
        ),
        (
            "game",
            (
                "backend/src/demo_app_backend/main.py",
                "frontend/package.json",
                "frontend/src/game/GameScene.ts",
                "README.md",
            ),
        ),
    ],
)
def test_starter_files_skipped_by_default_and_opt_in_with_only_and_force(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    profile: str,
    starter_files: tuple[str, ...],
) -> None:
    project = _scaffold(tmp_path, replace(BASE, profile=profile))
    for rel in starter_files:
        (project / rel).write_text("# user customized\n", encoding="utf-8")
    capsys.readouterr()

    # Default check and diff ignore starter files.
    assert main(["check", str(project)]) == 0
    assert capsys.readouterr().out == "No drift detected.\n"
    assert main(["diff", str(project)]) == 0
    assert capsys.readouterr().out == ""

    # Targeting a starter file with --only without --force exits 2.
    assert main(["check", str(project), "--only", "README.md"]) == 2
    assert "starter" in capsys.readouterr().err

    # Targeting a starter file with --only + --force inspects it.
    assert main(["check", str(project), "--only", "README.md", "--force"]) == 1
    assert "README.md (modified)" in capsys.readouterr().out
    assert main(["diff", str(project), "--only", "README.md", "--force"]) == 0
    assert "--- a/README.md" in capsys.readouterr().out


@pytest.mark.parametrize("subcommand", ["check", "diff"])
def test_only_unmatched_pattern_exits_2(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], subcommand: str
) -> None:
    project = _scaffold(tmp_path)
    capsys.readouterr()

    assert main([subcommand, str(project), "--only", "does-not-exist"]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "error: --only pattern 'does-not-exist' matched no managed files." in captured.err

    # Even if one pattern matches, an unmatched second pattern still fails with exit 2.
    assert main([subcommand, str(project), "--only", "scripts/check.py", "--only", "nope.py"]) == 2
    assert "nope.py" in capsys.readouterr().err


def test_diff_append_shows_unified_diff_and_expected_block(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from reposeed.render import read_template

    real_read_template = read_template

    def pin_aware_read_template(name: str) -> str:
        text = real_read_template(name)
        if name == "base/pyproject.append.toml":
            return text + "\n# managed-ruff-pin = __PIN_PY_RUFF__\n"
        return text

    monkeypatch.setattr(reposeed.create, "read_template", pin_aware_read_template)
    monkeypatch.setattr(reposeed.check, "read_template", pin_aware_read_template)

    project = _scaffold(tmp_path)
    pyproject = project / "pyproject.toml"
    pyproject.write_text(
        pyproject.read_text(encoding="utf-8").replace("line-length = 100", "line-length = 88"),
        encoding="utf-8",
    )
    capsys.readouterr()

    # When recorded block == expected block, diff outputs the expected template block.
    assert main(["diff", str(project), "--only", "pyproject.toml"]) == 0
    out_same = capsys.readouterr().out
    assert "# pyproject.toml (append): expected template block not found in target file" in out_same
    assert "# Expected template block:" in out_same
    assert "line-length = 100" in out_same
    assert "-[project]" not in out_same

    # When recorded block != expected block, diff outputs a unified diff between blocks.
    updated = dict(bundled_versions())
    old_ruff = updated["PY_RUFF"]
    updated["PY_RUFF"] = "9.9.9"
    monkeypatch.setattr(reposeed.check, "bundled_versions", lambda: updated)
    assert main(["diff", str(project), "--only", "pyproject.toml"]) == 0
    out_delta = capsys.readouterr().out
    assert "--- a/pyproject.toml (recorded block)" in out_delta
    assert "+++ b/pyproject.toml (expected block)" in out_delta
    assert f"-# managed-ruff-pin = {old_ruff}" in out_delta
    assert "+# managed-ruff-pin = 9.9.9" in out_delta
    assert "-[project]" not in out_delta


@pytest.mark.parametrize("flag", ["--exit-code", "-e"])
def test_check_rejects_exit_code_flag(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], flag: str
) -> None:
    project = _scaffold(tmp_path)
    capsys.readouterr()

    with pytest.raises(SystemExit) as info:
        main(["check", str(project), flag])
    assert info.value.code == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "unrecognized arguments" in captured.err


@pytest.mark.parametrize("flag", ["--exit-code", "-e"])
def test_diff_exit_code_clean_and_drifted(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    flag: str,
) -> None:
    project = _scaffold(tmp_path)
    capsys.readouterr()

    # Clean repo exits 0 with empty stdout.
    assert main(["diff", str(project), flag]) == 0
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == ""

    # Pin drift exits 1 with --exit-code / -e, and 0 by default.
    updated = dict(bundled_versions())
    updated["PY_RUFF"] = "9.9.9"
    monkeypatch.setattr(reposeed.check, "bundled_versions", lambda: updated)

    assert main(["diff", str(project)]) == 0
    assert "PY_RUFF" in capsys.readouterr().out

    assert main(["diff", str(project), flag]) == 1
    assert "PY_RUFF" in capsys.readouterr().out

    # File drift only also exits 1 with --exit-code / -e, and 0 by default.
    monkeypatch.setattr(reposeed.check, "bundled_versions", bundled_versions)
    (project / ".editorconfig").write_text("# modified\n", encoding="utf-8")

    assert main(["diff", str(project)]) == 0
    assert "--- a/.editorconfig" in capsys.readouterr().out

    assert main(["diff", str(project), flag]) == 1
    assert "--- a/.editorconfig" in capsys.readouterr().out


@pytest.mark.parametrize("profile", list(PROFILES))
@pytest.mark.parametrize(
    ("subcommand", "extra_args"),
    [
        ("check", ["--json"]),
        ("diff", ["--json"]),
        ("diff", ["--json", "--exit-code"]),
        ("diff", ["--json", "-e"]),
    ],
)
def test_json_clean_all_profiles(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    profile: str,
    subcommand: str,
    extra_args: list[str],
) -> None:
    project = _scaffold(tmp_path, replace(BASE, profile=profile))
    capsys.readouterr()

    assert main([subcommand, str(project), *extra_args]) == 0
    captured = capsys.readouterr()
    assert captured.err == ""
    payload = json.loads(captured.out)
    assert payload == {
        "schema_version": 1,
        "command": subcommand,
        "profile": profile,
        "recorded_version": __version__,
        "current_version": __version__,
        "has_drift": False,
        "pin_deltas": [],
        "file_drifts": [],
        "excluded_files": [],
    }


def test_check_json_drifted_payload_and_omits_raw_contents(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    project = _scaffold(tmp_path)
    (project / "scripts/check.py").write_text("# local edit\n", encoding="utf-8")
    (project / ".editorconfig").unlink()
    pyproject = project / "pyproject.toml"
    pyproject.write_text(
        pyproject.read_text(encoding="utf-8").replace("line-length = 100", "line-length = 88"),
        encoding="utf-8",
    )

    updated = dict(bundled_versions())
    old_ruff = updated["PY_RUFF"]
    updated["PY_RUFF"] = "9.9.9"
    monkeypatch.setattr(reposeed.check, "bundled_versions", lambda: updated)
    capsys.readouterr()

    assert main(["check", str(project), "--json", "--exclude", ".github/workflows/ci.yml"]) == 1
    captured = capsys.readouterr()
    assert captured.err == ""

    payload = json.loads(captured.out)
    assert payload["schema_version"] == 1
    assert payload["command"] == "check"
    assert payload["profile"] == "base"
    assert payload["recorded_version"] == __version__
    assert payload["current_version"] == __version__
    assert payload["has_drift"] is True
    assert payload["pin_deltas"] == [
        {"key": "PY_RUFF", "recorded": old_ruff, "current": "9.9.9"},
    ]
    assert payload["excluded_files"] == [".github/workflows/ci.yml"]

    drifts_by_path = {entry["path"]: entry for entry in payload["file_drifts"]}
    assert set(drifts_by_path) == {"scripts/check.py", ".editorconfig", "pyproject.toml"}
    assert drifts_by_path["scripts/check.py"] == {
        "path": "scripts/check.py",
        "mode": "write",
        "status": "modified",
        "change_kind": "local_only",
    }
    assert drifts_by_path[".editorconfig"] == {
        "path": ".editorconfig",
        "mode": "write",
        "status": "missing",
        "change_kind": "missing",
    }
    assert drifts_by_path["pyproject.toml"] == {
        "path": "pyproject.toml",
        "mode": "append",
        "status": "modified",
        "change_kind": "unknown_baseline",
    }
    for entry in payload["file_drifts"]:
        assert set(entry) == {"path", "mode", "status", "change_kind"}


def test_diff_json_drifted_payload_and_exit_code(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    project = _scaffold(tmp_path)
    ci = project / ".github/workflows/ci.yml"
    ci.write_text(
        ci.read_text(encoding="utf-8").replace("name: ci", "name: custom-ci"),
        encoding="utf-8",
    )
    (project / ".editorconfig").unlink()
    pyproject = project / "pyproject.toml"
    pyproject.write_text(
        pyproject.read_text(encoding="utf-8").replace("line-length = 100", "line-length = 88"),
        encoding="utf-8",
    )

    updated = dict(bundled_versions())
    old_ruff = updated["PY_RUFF"]
    updated["PY_RUFF"] = "9.9.9"
    monkeypatch.setattr(reposeed.check, "bundled_versions", lambda: updated)
    capsys.readouterr()

    before = tree(project)
    assert main(["diff", str(project), "--json", "--exclude", "scripts/fix.py"]) == 0
    assert tree(project) == before
    captured = capsys.readouterr()
    assert captured.err == ""

    payload = json.loads(captured.out)
    assert payload["schema_version"] == 1
    assert payload["command"] == "diff"
    assert payload["has_drift"] is True
    assert payload["pin_deltas"] == [
        {"key": "PY_RUFF", "recorded": old_ruff, "current": "9.9.9"},
    ]
    assert payload["excluded_files"] == ["scripts/fix.py"]

    drifts_by_path = {entry["path"]: entry for entry in payload["file_drifts"]}
    assert set(drifts_by_path) == {
        ".github/workflows/ci.yml",
        ".editorconfig",
        "pyproject.toml",
    }
    for entry in payload["file_drifts"]:
        assert set(entry) == {"path", "mode", "status", "change_kind", "diff"}

    ci_entry = drifts_by_path[".github/workflows/ci.yml"]
    assert ci_entry["change_kind"] == "local_only"
    assert "--- a/.github/workflows/ci.yml" in ci_entry["diff"]
    assert "-name: custom-ci" in ci_entry["diff"]
    assert "+name: ci" in ci_entry["diff"]

    editorconfig_entry = drifts_by_path[".editorconfig"]
    assert editorconfig_entry["status"] == "missing"
    assert editorconfig_entry["change_kind"] == "missing"
    assert "--- /dev/null" in editorconfig_entry["diff"]
    assert "+++ b/.editorconfig" in editorconfig_entry["diff"]

    pyproject_entry = drifts_by_path["pyproject.toml"]
    assert pyproject_entry["mode"] == "append"
    assert "# pyproject.toml (append): expected template block not found" in pyproject_entry["diff"]

    # Combined --json --exit-code and --json -e return 1 on drift with the same JSON payload.
    for flag in ("--exit-code", "-e"):
        assert main(["diff", str(project), "--json", "--exclude", "scripts/fix.py", flag]) == 1
        combined = capsys.readouterr()
        assert combined.err == ""
        assert json.loads(combined.out) == payload


def test_json_filters_clean_after_exclusion(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    project = _scaffold(tmp_path)
    (project / ".editorconfig").write_text("# modified\n", encoding="utf-8")
    capsys.readouterr()

    for args in (
        ["check", str(project), "--only", ".editorconfig", "--exclude", ".editorconfig", "--json"],
        ["diff", str(project), "--only", ".editorconfig", "--exclude", ".editorconfig", "--json"],
        [
            "diff",
            str(project),
            "--only",
            ".editorconfig",
            "--exclude",
            ".editorconfig",
            "--json",
            "--exit-code",
        ],
    ):
        assert main(args) == 0
        captured = capsys.readouterr()
        assert captured.err == ""
        payload = json.loads(captured.out)
        assert payload["has_drift"] is False
        assert payload["pin_deltas"] == []
        assert payload["file_drifts"] == []
        assert payload["excluded_files"] == [".editorconfig"]


@pytest.mark.parametrize(
    ("subcommand", "extra_args"),
    [
        ("check", ["--json"]),
        ("diff", ["--json"]),
        ("diff", ["--json", "--exit-code"]),
    ],
)
def test_json_error_cases_report_on_stderr(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    subcommand: str,
    extra_args: list[str],
) -> None:
    # Missing metadata -> exit 2, empty stdout, error on stderr.
    empty = tmp_path / "empty"
    empty.mkdir()
    assert main([subcommand, str(empty), *extra_args]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "error: Missing .reposeed.json" in captured.err

    # Unmatched --only filter -> exit 2, empty stdout, error on stderr.
    project = _scaffold(tmp_path)
    capsys.readouterr()
    assert main([subcommand, str(project), "--only", "does-not-exist", *extra_args]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "error: --only pattern 'does-not-exist' matched no managed files." in captured.err

    # Symlink runtime error -> exit 1, empty stdout, error on stderr.
    secret = tmp_path / "outside.txt"
    secret.write_text("secret\n", encoding="utf-8")
    editorconfig = project / ".editorconfig"
    editorconfig.unlink()
    _make_symlink(editorconfig, secret)
    capsys.readouterr()

    assert main([subcommand, str(project), "--only", ".editorconfig", *extra_args]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "error: Refusing to follow symlink" in captured.err
