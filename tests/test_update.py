import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pytest

import reposeed.check
import reposeed.cli
import reposeed.create
import reposeed.merge
import reposeed.metadata
import reposeed.rollback
import reposeed.update
from reposeed.cli import Options, main
from reposeed.create import create
from reposeed.metadata import METADATA_FILE, load_metadata
from reposeed.profiles import PROFILES
from reposeed.render import UnsafePathError, read_template
from reposeed.rollback import MARKER_NAME, RollbackTracker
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


def _git_env() -> dict[str, str]:
    env = dict(os.environ)
    env["GIT_CONFIG_GLOBAL"] = os.devnull
    env["GIT_CONFIG_SYSTEM"] = os.devnull
    env["GIT_AUTHOR_NAME"] = "Test User"
    env["GIT_AUTHOR_EMAIL"] = "test@example.com"
    env["GIT_COMMITTER_NAME"] = "Test User"
    env["GIT_COMMITTER_EMAIL"] = "test@example.com"
    return env


def _init_git_repo(project: Path) -> None:
    git = shutil.which("git")
    assert git is not None, "git is required for git-guard tests"
    git_dir = project / ".git"
    if git_dir.is_dir() and not (git_dir / "HEAD").is_file():
        shutil.rmtree(git_dir)
    env = _git_env()
    subprocess.run([git, "init"], cwd=project, env=env, check=True, capture_output=True)
    subprocess.run([git, "add", "-A"], cwd=project, env=env, check=True, capture_output=True)
    subprocess.run(
        [git, "commit", "-m", "Initial commit"],
        cwd=project,
        env=env,
        check=True,
        capture_output=True,
    )


def _commit_all(project: Path, message: str = "Update") -> None:
    git = shutil.which("git")
    assert git is not None
    env = _git_env()
    subprocess.run([git, "add", "-A"], cwd=project, env=env, check=True, capture_output=True)
    subprocess.run(
        [git, "commit", "-m", message],
        cwd=project,
        env=env,
        check=True,
        capture_output=True,
    )


def test_help_documents_update_subcommand(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as root_info:
        main(["--help"])
    assert root_info.value.code == 0
    root_out = capsys.readouterr().out
    assert "reposeed update [PATH]" in root_out

    with pytest.raises(SystemExit) as update_info:
        main(["update", "--help"])
    assert update_info.value.code == 0
    update_out = capsys.readouterr().out
    assert "reposeed update" in update_out
    assert "[PATH]" in update_out
    assert "--dry-run" in update_out
    assert "--only" in update_out
    assert "--exclude" in update_out
    assert "--save-exclude" in update_out
    assert "--allow-dirty" in update_out
    assert "--force" in update_out
    assert "--conflict" in update_out
    assert "--no-sync-deps" in update_out
    assert "--python" in update_out
    assert "--type-mode" in update_out
    assert "--version-format" in update_out
    assert "--github-actions" in update_out
    assert "--no-github-actions" in update_out
    assert "--playwright" in update_out
    assert "--no-playwright" in update_out
    assert "--reconfigure" in update_out
    assert "-i" in update_out


def test_update_clean_project_is_noop(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    project = _scaffold(tmp_path)
    capsys.readouterr()
    before = tree(project)

    assert main(["update", str(project)]) == 0
    assert capsys.readouterr().out == "Already up to date.\n"
    assert tree(project) == before


def test_update_defaults_to_cwd(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    project = _scaffold(tmp_path)
    (project / ".editorconfig").unlink()
    capsys.readouterr()
    monkeypatch.chdir(project)

    assert main(["update"]) == 0
    assert (project / ".editorconfig").is_file()
    assert main(["check"]) == 0


@pytest.mark.parametrize("profile", list(PROFILES))
def test_update_all_profiles_refreshes_files_and_metadata(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    profile: str,
) -> None:
    project = _scaffold(tmp_path, replace(BASE, profile=profile))
    _init_git_repo(project)

    # Introduce drifted write-mode files and stale metadata version, then commit cleanly.
    (project / "scripts/check.py").write_text("# drifted\n", encoding="utf-8")
    (project / ".editorconfig").unlink()
    meta_path = project / METADATA_FILE
    meta_data = json.loads(meta_path.read_text(encoding="utf-8"))
    meta_data["reposeed_version"] = "0.1.0"
    meta_path.write_text(json.dumps(meta_data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    _commit_all(project, "Simulate older scaffold state")

    updated_versions = dict(bundled_versions())
    updated_versions["PY_RUFF"] = "9.9.9"
    monkeypatch.setattr(reposeed.check, "bundled_versions", lambda: updated_versions)
    uv_calls: list[tuple[tuple[str, ...], Path]] = []
    monkeypatch.setattr(
        reposeed.update,
        "_run_uv_command",
        lambda cmd, cwd: uv_calls.append((tuple(cmd), cwd)),
    )
    capsys.readouterr()

    assert main(["update", str(project)]) == 0
    out = capsys.readouterr().out
    assert "kept  scripts/check.py" in out
    assert "created  .editorconfig" in out
    assert "PY_RUFF" in out
    assert METADATA_FILE in out

    # Missing managed file was recreated; local-only edit to scripts/check.py was preserved.
    assert (project / ".editorconfig").is_file()
    assert (project / "scripts/check.py").read_text(encoding="utf-8") == "# drifted\n"
    expected_cwd = project / "backend" if PROFILES[profile].layout == "split" else project
    assert uv_calls == [(("uv", "add", "--dev", "ruff==9.9.9"), expected_cwd)]
    refreshed = load_metadata(project)
    assert refreshed.versions["PY_RUFF"] == "9.9.9"
    assert refreshed.reposeed_version == reposeed.__version__

    # Re-running check still reports the intentional local-only modification to scripts/check.py,
    # and passing --force resets it to clean.
    assert (
        main(["update", str(project), "--allow-dirty", "--force", "--only", "scripts/check.py"])
        == 0
    )
    capsys.readouterr()
    assert main(["check", str(project)]) == 0
    assert capsys.readouterr().out == "No drift detected.\n"


def test_update_dry_run_previews_without_modifying_disk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    project = _scaffold(tmp_path)
    (project / "scripts/check.py").write_text("# modified\n", encoding="utf-8")
    (project / ".editorconfig").unlink()

    updated_versions = dict(bundled_versions())
    old_ruff = updated_versions["PY_RUFF"]
    updated_versions["PY_RUFF"] = "9.9.9"
    monkeypatch.setattr(reposeed.check, "bundled_versions", lambda: updated_versions)
    capsys.readouterr()

    before = tree(project)
    assert main(["update", str(project), "--dry-run"]) == 0
    out = capsys.readouterr().out

    assert tree(project) == before
    assert "Dry run: no files will be modified." in out
    assert "keep  scripts/check.py" in out
    assert "create  .editorconfig" in out
    assert "uv add --dev ruff==9.9.9" in out
    assert f"PY_RUFF: {old_ruff} -> 9.9.9" in out
    assert f"refresh  {METADATA_FILE}" in out


def test_update_only_updates_matching_paths_and_preserves_metadata(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    project = _scaffold(tmp_path)
    (project / "scripts/check.py").write_text("# drifted check\n", encoding="utf-8")
    (project / "README.md").write_text("# Custom README\n", encoding="utf-8")

    updated_versions = dict(bundled_versions())
    updated_versions["PY_RUFF"] = "9.9.9"
    monkeypatch.setattr(reposeed.check, "bundled_versions", lambda: updated_versions)
    meta_before = (project / METADATA_FILE).read_bytes()
    capsys.readouterr()

    assert main(["update", str(project), "--only", r"scripts\*.py", "--force"]) == 0
    out = capsys.readouterr().out
    assert "scripts/check.py" in out
    assert "README.md" not in out
    assert "kept unchanged (partial update with --only)" in out

    assert (project / "scripts/check.py").read_text(encoding="utf-8") != "# drifted check\n"
    assert (project / "README.md").read_text(encoding="utf-8") == "# Custom README\n"
    assert (project / METADATA_FILE).read_bytes() == meta_before


def test_update_dirty_git_tree_rejected_unless_allow_dirty(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    project = _scaffold(tmp_path)
    _init_git_repo(project)

    # Make working tree dirty with an uncommitted edit.
    (project / "scripts/check.py").write_text("# uncommitted edit\n", encoding="utf-8")
    before = tree(project)
    capsys.readouterr()

    assert main(["update", str(project)]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "uncommitted git changes" in captured.err
    assert "--allow-dirty" in captured.err
    assert tree(project) == before

    # Dry-run still works on a dirty tree without modifying files.
    assert main(["update", str(project), "--dry-run"]) == 0
    assert tree(project) == before
    capsys.readouterr()

    # With --allow-dirty and --force, the update proceeds.
    assert main(["update", str(project), "--allow-dirty", "--force"]) == 0
    assert (project / "scripts/check.py").read_text(encoding="utf-8") != "# uncommitted edit\n"
    assert main(["check", str(project)]) == 0


def test_update_skips_git_check_for_no_git_and_missing_git_binary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # --no-git repository has no .git directory.
    no_git_project = _scaffold(tmp_path / "nogit", replace(BASE, no_git=True))
    (no_git_project / ".editorconfig").unlink()
    capsys.readouterr()

    assert main(["update", str(no_git_project)]) == 0
    assert (no_git_project / ".editorconfig").is_file()

    # Real dirty git repo when git binary is unavailable on PATH.
    git_project = _scaffold(tmp_path / "missing_git", BASE)
    _init_git_repo(git_project)
    (git_project / ".editorconfig").unlink()
    monkeypatch.setattr(reposeed.update.shutil, "which", lambda _name: None)
    capsys.readouterr()

    assert main(["update", str(git_project)]) == 0
    assert (git_project / ".editorconfig").is_file()


def test_update_append_missing_file_is_created(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    project = _scaffold(tmp_path)
    (project / ".gitignore").unlink()
    capsys.readouterr()

    assert main(["update", str(project)]) == 0
    out = capsys.readouterr().out
    assert "created  .gitignore" in out
    assert (project / ".gitignore").is_file()
    assert main(["check", str(project)]) == 0


@pytest.mark.parametrize(
    ("profile", "pyproject_rel", "template_name"),
    [
        ("base", "pyproject.toml", "base/pyproject.append.toml"),
        ("web", "backend/pyproject.toml", "web/pyproject.append.toml"),
    ],
)
def test_update_append_replaces_block_preserving_user_additions(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    profile: str,
    pyproject_rel: str,
    template_name: str,
) -> None:
    # Simulate an append template that references a bundled pin so recorded vs current blocks differ
    real_read_template = read_template

    def pin_aware_read_template(name: str) -> str:
        text = real_read_template(name)
        if name == template_name:
            return text + "\n# managed-ruff-pin = __PIN_PY_RUFF__\n"
        if name in ("base/gitignore.append", "web/gitignore.append"):
            return text + "\n# managed-uv-min = __PIN_UV_MIN__\n"
        return text

    monkeypatch.setattr(reposeed.create, "read_template", pin_aware_read_template)
    monkeypatch.setattr(reposeed.check, "read_template", pin_aware_read_template)
    monkeypatch.setattr(reposeed.update, "read_template", pin_aware_read_template)

    project = _scaffold(tmp_path, replace(BASE, profile=profile))

    # Add user content outside the managed append blocks.
    pyproject = project / pyproject_rel
    pyproject.write_text(
        pyproject.read_text(encoding="utf-8") + "\n[tool.custom]\nflag = true\n",
        encoding="utf-8",
    )
    gitignore = project / ".gitignore"
    gitignore.write_text(
        gitignore.read_text(encoding="utf-8") + "custom-local.log\n",
        encoding="utf-8",
    )

    updated_versions = dict(bundled_versions())
    old_ruff = updated_versions["PY_RUFF"]
    updated_versions["PY_RUFF"] = "9.9.9"
    updated_versions["UV_MIN"] = "9.0.0"
    monkeypatch.setattr(reposeed.check, "bundled_versions", lambda: updated_versions)
    monkeypatch.setattr(reposeed.update, "_run_uv_command", lambda _cmd, _cwd: None)
    capsys.readouterr()

    # Dry-run shows append-block replacements without mutating files.
    before = tree(project)
    assert main(["update", str(project), "--dry-run"]) == 0
    dry_out = capsys.readouterr().out
    assert f"update (append block)  {pyproject_rel}" in dry_out
    assert "update (append block)  .gitignore" in dry_out
    assert tree(project) == before

    # Apply update.
    assert main(["update", str(project)]) == 0
    out = capsys.readouterr().out
    assert f"updated (append block)  {pyproject_rel}" in out
    assert "updated (append block)  .gitignore" in out

    new_pyproject = pyproject.read_text(encoding="utf-8")
    assert "[project]" in new_pyproject
    assert "[tool.custom]\nflag = true\n" in new_pyproject
    assert "# managed-ruff-pin = 9.9.9" in new_pyproject
    assert f"# managed-ruff-pin = {old_ruff}" not in new_pyproject

    new_gitignore = gitignore.read_text(encoding="utf-8")
    assert "custom-local.log\n" in new_gitignore
    assert "# managed-uv-min = 9.0.0" in new_gitignore

    assert main(["check", str(project)]) == 0
    assert capsys.readouterr().out == "No drift detected.\n"


def test_update_append_conflict_skips_file_keeps_metadata_stale_and_exits_1(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    project = _scaffold(tmp_path)
    pyproject = project / "pyproject.toml"
    custom_pyproject = pyproject.read_text(encoding="utf-8").replace(
        "line-length = 100", "line-length = 88"
    )
    pyproject.write_text(custom_pyproject, encoding="utf-8")
    (project / ".editorconfig").unlink()

    updated_versions = dict(bundled_versions())
    old_ruff = updated_versions["PY_RUFF"]
    updated_versions["PY_RUFF"] = "9.9.9"
    monkeypatch.setattr(reposeed.check, "bundled_versions", lambda: updated_versions)
    uv_calls: list[object] = []
    monkeypatch.setattr(reposeed.update, "_run_uv_command", lambda cmd, cwd: uv_calls.append(cmd))
    meta_before = (project / METADATA_FILE).read_bytes()
    capsys.readouterr()

    # Dry-run also reports the conflict and exits 1 without modifying disk.
    before = tree(project)
    assert main(["update", str(project), "--dry-run"]) == 1
    dry_out = capsys.readouterr().out
    assert "conflict (skip)  pyproject.toml" in dry_out
    assert tree(project) == before

    # Apply skips pyproject.toml, updates non-conflicting files, skips uv add, keeps metadata stale.
    assert main(["update", str(project)]) == 1
    out = capsys.readouterr().out
    assert "conflict (skipped)  pyproject.toml" in out
    assert "kept unchanged due to unresolved conflicts" in out
    assert pyproject.read_text(encoding="utf-8") == custom_pyproject
    assert (project / ".editorconfig").is_file()
    assert uv_calls == []
    assert (project / METADATA_FILE).read_bytes() == meta_before
    assert load_metadata(project).versions["PY_RUFF"] == old_ruff


def test_update_missing_or_invalid_metadata_exits_2(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["update", str(tmp_path)]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "error: Missing .reposeed.json" in captured.err

    (tmp_path / METADATA_FILE).write_text("{broken", encoding="utf-8")
    assert main(["update", str(tmp_path)]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "error: Invalid JSON" in captured.err


def test_update_keyboard_interrupt_exits_130(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def interrupted(*_args: object, **_kwargs: object) -> int:
        raise KeyboardInterrupt

    monkeypatch.setattr(reposeed.update, "run_update", interrupted)
    assert main(["update", str(tmp_path)]) == 130
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == ""


def test_update_docker_project_refreshes_dockerfile_and_pins(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    project = _scaffold(tmp_path, replace(BASE, profile="web", docker=True))

    updated_versions = dict(bundled_versions())
    updated_versions["DOCKER_UV"] = "99.0.0"
    monkeypatch.setattr(reposeed.check, "bundled_versions", lambda: updated_versions)
    capsys.readouterr()

    assert main(["update", str(project)]) == 0
    out = capsys.readouterr().out
    assert "Dockerfile" in out
    assert "DOCKER_UV" in out
    assert "99.0.0" in (project / "Dockerfile").read_text(encoding="utf-8")
    assert load_metadata(project).versions["DOCKER_UV"] == "99.0.0"
    assert main(["check", str(project)]) == 0
    assert capsys.readouterr().out == "No drift detected.\n"


def test_update_preserves_persistent_exclude_and_refreshes_metadata(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    options = replace(BASE, docker=True, exclude=("Dockerfile", ".github/workflows/ci.yml"))
    project = _scaffold(tmp_path, options)

    (project / "Dockerfile").write_text("# custom docker\n", encoding="utf-8")
    (project / ".github/workflows/ci.yml").write_text("# custom ci\n", encoding="utf-8")
    (project / "scripts/check.py").unlink()

    meta_path = project / METADATA_FILE
    meta_data = json.loads(meta_path.read_text(encoding="utf-8"))
    meta_data["reposeed_version"] = "0.1.0"
    meta_path.write_text(json.dumps(meta_data, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    uv_calls: list[tuple[tuple[str, ...], Path]] = []
    monkeypatch.setattr(
        reposeed.update,
        "_run_uv_command",
        lambda cmd, cwd: uv_calls.append((tuple(cmd), cwd)),
    )
    updated_versions = dict(bundled_versions())
    updated_versions["PY_RUFF"] = "9.9.9"
    monkeypatch.setattr(reposeed.check, "bundled_versions", lambda: updated_versions)
    capsys.readouterr()

    assert main(["update", str(project)]) == 0
    out = capsys.readouterr().out
    assert "created  scripts/check.py" in out
    assert f"refreshed  {METADATA_FILE}" in out
    assert "Excluded files (2):" in out
    assert "  Dockerfile" in out
    assert "  .github/workflows/ci.yml" in out
    assert uv_calls

    # Excluded files must not be overwritten; missing managed files are recreated.
    assert (project / "Dockerfile").read_text(encoding="utf-8") == "# custom docker\n"
    assert (project / ".github/workflows/ci.yml").read_text(encoding="utf-8") == "# custom ci\n"
    assert (project / "scripts/check.py").is_file()

    # Metadata refreshes pins and version while preserving exclude.
    refreshed = load_metadata(project)
    assert refreshed.reposeed_version == reposeed.__version__
    assert refreshed.versions["PY_RUFF"] == "9.9.9"
    assert refreshed.exclude == ("Dockerfile", ".github/workflows/ci.yml")

    assert main(["check", str(project)]) == 0


def test_update_ephemeral_cli_exclude_is_partial_and_keeps_metadata_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    project = _scaffold(tmp_path)
    (project / ".editorconfig").write_text("# custom editorconfig\n", encoding="utf-8")
    (project / "scripts/check.py").unlink()

    uv_calls: list[tuple[tuple[str, ...], Path]] = []
    monkeypatch.setattr(
        reposeed.update,
        "_run_uv_command",
        lambda cmd, cwd: uv_calls.append((tuple(cmd), cwd)),
    )
    updated_versions = dict(bundled_versions())
    updated_versions["PY_RUFF"] = "9.9.9"
    monkeypatch.setattr(reposeed.check, "bundled_versions", lambda: updated_versions)
    meta_before = (project / METADATA_FILE).read_bytes()
    capsys.readouterr()

    assert main(["update", str(project), "--exclude", ".editorconfig"]) == 0
    out = capsys.readouterr().out
    assert "created  scripts/check.py" in out
    assert "kept unchanged (partial update with --exclude)" in out
    assert "Excluded files (1):" in out
    assert "  .editorconfig" in out
    assert uv_calls == []

    assert (project / ".editorconfig").read_text(encoding="utf-8") == "# custom editorconfig\n"
    assert (project / "scripts/check.py").is_file()
    assert (project / METADATA_FILE).read_bytes() == meta_before


def test_update_save_exclude_persists_patterns_and_refreshes_metadata(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    project = _scaffold(tmp_path, replace(BASE, docker=True))
    (project / "Dockerfile").write_text("# custom docker\n", encoding="utf-8")
    capsys.readouterr()

    # Dry-run previews persisting exclude without mutating .reposeed.json.
    before = tree(project)
    assert (
        main(["update", str(project), "--exclude", "./Dockerfile", "--save-exclude", "--dry-run"])
        == 0
    )
    dry_out = capsys.readouterr().out
    assert "exclude: +Dockerfile" in dry_out
    assert f"refresh  {METADATA_FILE}" in dry_out
    assert "Excluded files (1):" in dry_out
    assert tree(project) == before

    # Apply persists Dockerfile into .reposeed.json even when no other drift exists.
    assert main(["update", str(project), "--exclude", "./Dockerfile", "--save-exclude"]) == 0
    out = capsys.readouterr().out
    assert "exclude: +Dockerfile" in out
    assert f"refreshed  {METADATA_FILE}" in out
    assert load_metadata(project).exclude == ("Dockerfile",)
    assert (project / "Dockerfile").read_text(encoding="utf-8") == "# custom docker\n"

    # Subsequent check exits 0 automatically.
    assert main(["check", str(project)]) == 0
    capsys.readouterr()

    # Adding another exclude merges without duplicating existing patterns and refreshes pins.
    (project / ".editorconfig").write_text("# custom editorconfig\n", encoding="utf-8")
    uv_calls: list[tuple[tuple[str, ...], Path]] = []
    monkeypatch.setattr(
        reposeed.update,
        "_run_uv_command",
        lambda cmd, cwd: uv_calls.append((tuple(cmd), cwd)),
    )
    updated_versions = dict(bundled_versions())
    updated_versions["PY_RUFF"] = "9.9.9"
    monkeypatch.setattr(reposeed.check, "bundled_versions", lambda: updated_versions)

    assert (
        main(
            [
                "update",
                str(project),
                "--exclude",
                "Dockerfile",
                "--exclude",
                ".editorconfig",
                "--save-exclude",
            ]
        )
        == 0
    )
    refreshed = load_metadata(project)
    assert refreshed.exclude == ("Dockerfile", ".editorconfig")
    assert refreshed.versions["PY_RUFF"] == "9.9.9"
    assert uv_calls


def test_update_save_exclude_keeps_metadata_unchanged_on_conflict_and_rejects_invalid(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    project = _scaffold(tmp_path)
    (project / ".editorconfig").write_text("# custom editorconfig\n", encoding="utf-8")
    pyproject = project / "pyproject.toml"
    pyproject.write_text(
        pyproject.read_text(encoding="utf-8").replace("line-length = 100", "line-length = 88"),
        encoding="utf-8",
    )
    meta_before = (project / METADATA_FILE).read_bytes()
    capsys.readouterr()

    assert main(["update", str(project), "--exclude", ".editorconfig", "--save-exclude"]) == 1
    out = capsys.readouterr().out
    assert "conflict (skipped)  pyproject.toml" in out
    assert "kept unchanged due to unresolved conflicts" in out
    assert (project / METADATA_FILE).read_bytes() == meta_before

    # Invalid exclude pattern exits 2 with a clear error.
    assert main(["update", str(project), "--exclude", "../outside", "--save-exclude"]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "must not contain '..'" in captured.err


def test_update_already_up_to_date_reports_excluded_files(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    project = _scaffold(tmp_path, replace(BASE, exclude=(".editorconfig",)))
    (project / ".editorconfig").write_text("# custom editorconfig\n", encoding="utf-8")
    capsys.readouterr()

    assert main(["update", str(project)]) == 0
    out = capsys.readouterr().out
    assert out == "Already up to date.\n\nExcluded files (1):\n  .editorconfig\n"


def test_update_save_exclude_with_schema_v2_and_option_override(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    project = _scaffold(tmp_path)
    ci_path = project / ".github/workflows/ci.yml"
    custom_ci = ci_path.read_text(encoding="utf-8") + "\n# local workflow\n"
    ci_path.write_text(custom_ci, encoding="utf-8")
    capsys.readouterr()

    assert (
        main(
            [
                "update",
                str(project),
                "--exclude",
                ".github/workflows/ci.yml",
                "--save-exclude",
                "--no-github-actions",
                "--python",
                "3.13",
            ]
        )
        == 0
    )
    out = capsys.readouterr().out
    assert "exclude: +.github/workflows/ci.yml" in out
    assert "options.python: 3.12 -> 3.13" in out
    assert "options.no_github_actions: false -> true" in out
    assert "deleted  .github/workflows/ci.yml" not in out
    assert ci_path.read_text(encoding="utf-8") == custom_ci

    meta = load_metadata(project)
    assert meta.schema_version == 2
    assert meta.exclude == (".github/workflows/ci.yml",)
    assert meta.options.python == "3.13"
    assert meta.options.no_github_actions is True
    assert ".editorconfig" in meta.files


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
        ("desktop", ("src/demo_app/__main__.py", "src/demo_app/ui/main_window.py", "README.md")),
        ("web", ("backend/src/demo_app_backend/main.py", "frontend/package.json", "README.md")),
        ("game", ("backend/src/demo_app_backend/main.py", "frontend/package.json", "README.md")),
    ],
)
def test_update_leaves_starter_files_untouched_unless_only_and_force(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    profile: str,
    starter_files: tuple[str, ...],
) -> None:
    project = _scaffold(tmp_path, replace(BASE, profile=profile))
    _init_git_repo(project)
    for rel in starter_files:
        (project / rel).write_text("# user code\n", encoding="utf-8")
    _commit_all(project, "User edits to starter files")
    capsys.readouterr()

    assert main(["update", str(project)]) == 0
    assert capsys.readouterr().out == "Already up to date.\n"
    for rel in starter_files:
        assert (project / rel).read_text(encoding="utf-8") == "# user code\n"

    # Opting in with --only + --force resets README.md cleanly.
    assert main(["update", str(project), "--only", "README.md", "--force"]) == 0
    assert (project / "README.md").read_text(encoding="utf-8") != "# user code\n"


def test_update_unmatched_only_exits_2(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    project = _scaffold(tmp_path)
    capsys.readouterr()

    assert main(["update", str(project), "--only", "does-not-exist"]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "error: --only pattern 'does-not-exist' matched no managed files." in captured.err


@pytest.mark.parametrize("git_available", [True, False])
def test_update_three_way_merge_clean_and_keep(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    git_available: bool,
) -> None:
    if not git_available:
        monkeypatch.setattr(reposeed.merge.shutil, "which", lambda _name: None)

    project = _scaffold(tmp_path)
    ci_path = project / ".github/workflows/ci.yml"
    original_ci = ci_path.read_text(encoding="utf-8")

    # Non-overlapping local edit (append custom comment at end) + upstream edit (change job name).
    ci_path.write_text(original_ci + "# local custom comment\n", encoding="utf-8")
    real_read_template = read_template

    def upstream_v2(name: str) -> str:
        text = real_read_template(name)
        if name == "base/ci.yml":
            return text.replace("name: ci", "name: ci-v2", 1)
        return text

    monkeypatch.setattr(reposeed.check, "read_template", upstream_v2)
    monkeypatch.setattr(reposeed.metadata, "read_template", upstream_v2)
    capsys.readouterr()

    # Dry-run previews merge without modifying disk.
    before = tree(project)
    assert main(["update", str(project), "--dry-run"]) == 0
    assert "merge  .github/workflows/ci.yml" in capsys.readouterr().out
    assert tree(project) == before

    # Apply performs clean 3-way merge and refreshes .reposeed.json baseline.
    assert main(["update", str(project)]) == 0
    assert "merged  .github/workflows/ci.yml" in capsys.readouterr().out
    merged_ci = ci_path.read_text(encoding="utf-8")
    assert "name: ci-v2" in merged_ci
    assert "# local custom comment" in merged_ci

    # Subsequent update with same upstream keeps the merged file untouched and exits 0.
    assert main(["update", str(project)]) == 0
    assert "kept  .github/workflows/ci.yml" in capsys.readouterr().out
    assert ci_path.read_text(encoding="utf-8") == merged_ci


@pytest.mark.parametrize("git_available", [True, False])
def test_update_three_way_merge_conflict_modes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    git_available: bool,
) -> None:
    if not git_available:
        monkeypatch.setattr(reposeed.merge.shutil, "which", lambda _name: None)

    project = _scaffold(tmp_path)
    ci_path = project / ".github/workflows/ci.yml"
    original_ci = ci_path.read_text(encoding="utf-8")
    real_read_template = read_template

    def upstream_v2(name: str) -> str:
        text = real_read_template(name)
        if name == "base/ci.yml":
            return text.replace("name: ci", "name: ci-upstream", 1)
        return text

    monkeypatch.setattr(reposeed.check, "read_template", upstream_v2)
    monkeypatch.setattr(reposeed.metadata, "read_template", upstream_v2)
    ci_local_conflict = original_ci.replace("name: ci", "name: ci-local", 1)
    ci_path.write_text(ci_local_conflict, encoding="utf-8")
    meta_before = (project / METADATA_FILE).read_bytes()
    capsys.readouterr()

    # --conflict skip: leaves local file untouched, metadata unchanged, exit 1.
    assert main(["update", str(project), "--conflict", "skip"]) == 1
    assert "conflict (skipped)  .github/workflows/ci.yml" in capsys.readouterr().out
    assert ci_path.read_text(encoding="utf-8") == ci_local_conflict
    assert not (project / ".github/workflows/ci.yml.rej").exists()
    assert (project / METADATA_FILE).read_bytes() == meta_before

    # --conflict rej: leaves local file untouched, writes .rej unified diff, metadata unchanged.
    assert main(["update", str(project), "--conflict", "rej"]) == 1
    assert "conflict (wrote .rej)  .github/workflows/ci.yml" in capsys.readouterr().out
    assert ci_path.read_text(encoding="utf-8") == ci_local_conflict
    rej_path = project / ".github/workflows/ci.yml.rej"
    assert rej_path.is_file()
    rej_text = rej_path.read_text(encoding="utf-8")
    assert "-name: ci" in rej_text
    assert "+name: ci-upstream" in rej_text
    assert (project / METADATA_FILE).read_bytes() == meta_before
    rej_path.unlink()

    # --conflict inline (default): writes conflict markers into target file, metadata unchanged.
    assert main(["update", str(project)]) == 1
    assert "conflict (markers written)  .github/workflows/ci.yml" in capsys.readouterr().out
    marked = ci_path.read_text(encoding="utf-8")
    assert "<<<<<<<" in marked
    assert "=======" in marked
    assert ">>>>>>>" in marked
    assert (project / METADATA_FILE).read_bytes() == meta_before

    # --force overrides conflict and updates baseline in .reposeed.json.
    assert main(["update", str(project), "--force"]) == 0
    assert "name: ci-upstream" in ci_path.read_text(encoding="utf-8")
    assert "<<<<<<<" not in ci_path.read_text(encoding="utf-8")
    assert (project / METADATA_FILE).read_bytes() != meta_before


def test_update_schema_v1_never_overwrites_local_edits_without_force(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    project = _scaffold(tmp_path)
    meta_path = project / METADATA_FILE
    v2_data = json.loads(meta_path.read_text(encoding="utf-8"))
    v1_data = {k: v for k, v in v2_data.items() if k != "files"}
    v1_data["schema_version"] = 1
    meta_path.write_text(json.dumps(v1_data, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    check_script = project / "scripts/check.py"
    check_script.write_text("# local edit in v1 repo\n", encoding="utf-8")
    meta_before = meta_path.read_bytes()
    capsys.readouterr()

    # Without --force: conflict, file untouched, metadata stays v1, exit 1.
    assert main(["update", str(project)]) == 1
    out = capsys.readouterr().out
    assert "conflict (skipped)  scripts/check.py" in out
    assert check_script.read_text(encoding="utf-8") == "# local edit in v1 repo\n"
    assert meta_path.read_bytes() == meta_before
    assert load_metadata(project).schema_version == 1

    # With --force: overwrites and upgrades .reposeed.json to schema_version 2.
    assert main(["update", str(project), "--force"]) == 0
    assert check_script.read_text(encoding="utf-8") != "# local edit in v1 repo\n"
    upgraded = load_metadata(project)
    assert upgraded.schema_version == 2
    assert "scripts/check.py" in upgraded.files


def test_update_no_sync_deps_and_uv_failure_atomicity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    project = _scaffold(tmp_path, replace(BASE, docker=True))
    updated_versions = dict(bundled_versions())
    old_ruff = updated_versions["PY_RUFF"]
    updated_versions["PY_RUFF"] = "9.9.9"
    updated_versions["DOCKER_UV"] = "99.0.0"
    monkeypatch.setattr(reposeed.check, "bundled_versions", lambda: updated_versions)

    # 1. If uv add fails, .reposeed.json is NOT updated and exit code is 1.
    def fail_uv(_cmd: object, _cwd: object) -> None:
        raise reposeed.update.UpdateError("uv add failed")

    monkeypatch.setattr(reposeed.update, "_run_uv_command", fail_uv)
    meta_before = (project / METADATA_FILE).read_bytes()
    capsys.readouterr()

    assert main(["update", str(project)]) == 1
    assert "uv add failed" in capsys.readouterr().err
    assert (project / METADATA_FILE).read_bytes() == meta_before
    assert load_metadata(project).versions["PY_RUFF"] == old_ruff

    # 2. --no-sync-deps skips uv add, refreshes non-uv pins (DOCKER_UV), keeps PY_RUFF unchanged.
    uv_called = False

    def spy_uv(_cmd: object, _cwd: object) -> None:
        nonlocal uv_called
        uv_called = True

    monkeypatch.setattr(reposeed.update, "_run_uv_command", spy_uv)
    assert main(["update", str(project), "--no-sync-deps"]) == 0
    out = capsys.readouterr().out
    assert not uv_called
    assert "--no-sync-deps" in out
    meta_after = load_metadata(project)
    assert meta_after.versions["PY_RUFF"] == old_ruff
    assert meta_after.versions["DOCKER_UV"] == "99.0.0"

    # Subsequent check still reports PY_RUFF drift!
    assert main(["check", str(project)]) == 1
    assert f"PY_RUFF: {old_ruff} -> 9.9.9" in capsys.readouterr().out


def test_update_python_and_type_mode_updates_templates_append_block_and_metadata(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    project = _scaffold(tmp_path, replace(BASE, python="3.12", type_mode="strict"))
    pyproject = project / "pyproject.toml"
    pyproject.write_text(
        pyproject.read_text(encoding="utf-8") + "\n[tool.custom]\nflag = true\n",
        encoding="utf-8",
    )
    capsys.readouterr()

    before = tree(project)
    assert (
        main(["update", str(project), "--python", "3.13", "--type-mode", "standard", "--dry-run"])
        == 0
    )
    dry_out = capsys.readouterr().out
    assert tree(project) == before
    assert "Dry run: no files will be modified." in dry_out
    assert "update (append block)  pyproject.toml" in dry_out
    assert "options.python: 3.12 -> 3.13" in dry_out
    assert "options.type_mode: strict -> standard" in dry_out
    assert f"refresh  {METADATA_FILE}" in dry_out

    assert main(["update", str(project), "--python", "3.13", "--type-mode", "standard"]) == 0
    out = capsys.readouterr().out
    assert "updated (append block)  pyproject.toml" in out
    assert "options.python: 3.12 -> 3.13" in out
    assert "options.type_mode: strict -> standard" in out
    assert "'uv sync'" in out

    updated_pyproject = pyproject.read_text(encoding="utf-8")
    assert 'target-version = "py313"' in updated_pyproject
    assert 'pythonVersion = "3.13"' in updated_pyproject
    assert 'typeCheckingMode = "standard"' in updated_pyproject
    assert "[tool.custom]\nflag = true\n" in updated_pyproject

    meta = load_metadata(project)
    assert meta.options.python == "3.13"
    assert meta.options.type_mode == "standard"
    assert main(["check", str(project)]) == 0
    assert capsys.readouterr().out == "No drift detected.\n"


def test_update_version_format_updates_templates_and_metadata(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    project = _scaffold(tmp_path, replace(BASE, version_format="0.0.0"))
    capsys.readouterr()

    assert main(["update", str(project), "--version-format", "0.0"]) == 0
    out = capsys.readouterr().out
    assert "options.version_format: 0.0.0 -> 0.0" in out
    assert load_metadata(project).options.version_format == "0.0"
    assert main(["check", str(project)]) == 0
    assert capsys.readouterr().out == "No drift detected.\n"


def test_update_no_github_actions_deletes_unmodified_workflow_and_reenables(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    project = _scaffold(tmp_path, replace(BASE, no_github_actions=False))
    ci_path = project / ".github/workflows/ci.yml"
    assert ci_path.is_file()
    capsys.readouterr()

    before = tree(project)
    assert main(["update", str(project), "--no-github-actions", "--dry-run"]) == 0
    dry_out = capsys.readouterr().out
    assert tree(project) == before
    assert "delete  .github/workflows/ci.yml" in dry_out
    assert "options.no_github_actions: false -> true" in dry_out

    assert main(["update", str(project), "--no-github-actions"]) == 0
    out = capsys.readouterr().out
    assert "deleted  .github/workflows/ci.yml" in out
    assert not ci_path.exists()
    assert load_metadata(project).options.no_github_actions is True
    assert main(["check", str(project)]) == 0
    assert capsys.readouterr().out == "No drift detected.\n"

    assert main(["update", str(project), "--github-actions"]) == 0
    re_out = capsys.readouterr().out
    assert "created  .github/workflows/ci.yml" in re_out
    assert "options.no_github_actions: true -> false" in re_out
    assert ci_path.is_file()
    assert load_metadata(project).options.no_github_actions is False
    assert main(["check", str(project)]) == 0


def test_update_no_github_actions_conflicts_on_locally_edited_workflow(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    project = _scaffold(tmp_path, replace(BASE, no_github_actions=False))
    ci_path = project / ".github/workflows/ci.yml"
    edited = ci_path.read_text(encoding="utf-8") + "\n# local edit\n"
    ci_path.write_text(edited, encoding="utf-8")
    meta_before = (project / METADATA_FILE).read_bytes()
    capsys.readouterr()

    assert main(["update", str(project), "--no-github-actions"]) == 1
    out = capsys.readouterr().out
    assert "conflict (skipped)  .github/workflows/ci.yml" in out
    assert "deactivated conditional file was modified locally" in out
    assert "kept unchanged due to unresolved conflicts" in out
    assert ci_path.read_text(encoding="utf-8") == edited
    assert (project / METADATA_FILE).read_bytes() == meta_before
    assert load_metadata(project).options.no_github_actions is False


def test_update_playwright_enable_and_disable_on_web_profile(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    project = _scaffold(tmp_path, replace(BASE, profile="web"))
    pw_config = project / "frontend/playwright.config.ts"
    pw_spec = project / "frontend/tests/web-smoke.spec.ts"
    assert not pw_config.exists()
    assert not pw_spec.exists()
    assert "NPM_PLAYWRIGHT_TEST" not in load_metadata(project).versions
    capsys.readouterr()

    assert main(["update", str(project), "--playwright"]) == 0
    out = capsys.readouterr().out
    assert "created  frontend/playwright.config.ts" in out
    assert "created  frontend/tests/web-smoke.spec.ts" in out
    assert "updated  scripts/check.py" in out
    assert "updated  scripts/fix.py" in out
    assert "updated (append block)  .gitignore" in out
    assert "options.playwright: false -> true" in out
    assert "NPM_PLAYWRIGHT_TEST" in out
    assert "'npm --prefix frontend install'" in out
    assert "'npm --prefix frontend exec playwright install chromium'" in out

    assert pw_config.is_file()
    assert pw_spec.is_file()
    assert "playwright-report/" in (project / ".gitignore").read_text(encoding="utf-8")
    assert "test:e2e" in (project / "scripts/check.py").read_text(encoding="utf-8")
    meta = load_metadata(project)
    assert meta.options.playwright is True
    assert meta.versions["NPM_PLAYWRIGHT_TEST"] == bundled_versions()["NPM_PLAYWRIGHT_TEST"]
    assert main(["check", str(project)]) == 0
    assert capsys.readouterr().out == "No drift detected.\n"

    # Disabling Playwright removes unmodified Playwright files and removes pin.
    assert main(["update", str(project), "--no-playwright"]) == 0
    off_out = capsys.readouterr().out
    assert "deleted  frontend/playwright.config.ts" in off_out
    assert "deleted  frontend/tests/web-smoke.spec.ts" in off_out
    assert "options.playwright: true -> false" in off_out
    assert not pw_config.exists()
    assert not pw_spec.exists()
    off_meta = load_metadata(project)
    assert off_meta.options.playwright is False
    assert "NPM_PLAYWRIGHT_TEST" not in off_meta.versions
    assert main(["check", str(project)]) == 0
    assert capsys.readouterr().out == "No drift detected.\n"


def test_update_no_playwright_conflicts_on_edited_spec_in_game_profile(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    project = _scaffold(tmp_path, replace(BASE, profile="game"))
    spec_path = project / "frontend/tests/game-smoke.spec.ts"
    edited = spec_path.read_text(encoding="utf-8") + "\n// custom test\n"
    spec_path.write_text(edited, encoding="utf-8")
    meta_before = (project / METADATA_FILE).read_bytes()
    capsys.readouterr()

    assert main(["update", str(project), "--no-playwright"]) == 1
    out = capsys.readouterr().out
    assert "conflict (skipped)  frontend/tests/game-smoke.spec.ts" in out
    assert spec_path.read_text(encoding="utf-8") == edited
    assert (project / METADATA_FILE).read_bytes() == meta_before


@pytest.mark.parametrize(
    ("profile", "flag"),
    [
        ("base", "--playwright"),
        ("base", "--no-playwright"),
        ("desktop", "--playwright"),
        ("desktop", "--no-playwright"),
    ],
)
def test_update_rejects_playwright_flags_on_non_node_profiles(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], profile: str, flag: str
) -> None:
    project = _scaffold(tmp_path, replace(BASE, profile=profile))
    capsys.readouterr()

    assert main(["update", str(project), flag]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "--playwright/--no-playwright only applies to profiles with a frontend" in captured.err


def test_update_rejects_invalid_python_version_and_conflicting_flags(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    project = _scaffold(tmp_path)
    capsys.readouterr()

    assert main(["update", str(project), "--python", "not-a-version"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "Invalid Python version" in captured.err

    for bad_args in (
        ["update", str(project), "--github-actions", "--no-github-actions"],
        ["update", str(project), "--playwright", "--no-playwright"],
    ):
        with pytest.raises(SystemExit) as info:
            main(bad_args)
        assert info.value.code == 2


@pytest.mark.parametrize("flag", ["--reconfigure", "-i"])
def test_update_reconfigure_requires_interactive_terminal(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    flag: str,
) -> None:
    project = _scaffold(tmp_path)
    monkeypatch.setattr(reposeed.cli, "_is_interactive", lambda: False)
    capsys.readouterr()

    assert main(["update", str(project), flag]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "--reconfigure requires an interactive terminal" in captured.err


def test_update_reconfigure_interactive_applies_aborts_and_noops(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    project = _scaffold(tmp_path, replace(BASE, profile="web"))
    monkeypatch.setattr(reposeed.cli, "_is_interactive", lambda: True)
    capsys.readouterr()

    # Pressing Enter on every prompt keeps saved options and is a no-op.
    before = tree(project)
    noop_answers = iter(["", "", "", "", "", "y"])
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(noop_answers))
    assert main(["update", str(project), "--reconfigure"]) == 0
    noop_out = capsys.readouterr().out
    assert "Summary:" in noop_out
    assert "Already up to date." in noop_out
    assert tree(project) == before

    # Declining confirmation aborts cleanly with exit code 130.
    abort_answers = iter(["3.13", "strict", "0.0", "y", "y", "n"])
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(abort_answers))
    assert main(["update", str(project), "-i"]) == 130
    abort_out = capsys.readouterr().out
    assert "Aborted." in abort_out
    assert tree(project) == before

    # Confirming changes applies updates and persists .reposeed.json.
    apply_answers = iter(["3.13", "", "", "y", "y", "y"])
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(apply_answers))
    assert main(["update", str(project), "--reconfigure"]) == 0
    apply_out = capsys.readouterr().out
    assert "options.python: 3.12 -> 3.13" in apply_out
    assert "options.playwright: false -> true" in apply_out
    assert (project / "frontend/playwright.config.ts").is_file()
    meta = load_metadata(project)
    assert meta.options.python == "3.13"
    assert meta.options.playwright is True
    assert main(["check", str(project)]) == 0


def test_update_deactivated_symlink_refused_without_unlinking_outside_target(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    project = _scaffold(tmp_path, replace(BASE, no_github_actions=False))
    ci_path = project / ".github/workflows/ci.yml"
    outside = tmp_path / "outside_ci.yml"
    outside.write_bytes(ci_path.read_bytes())
    ci_path.unlink()
    try:
        ci_path.symlink_to(outside)
    except (OSError, NotImplementedError) as error:
        pytest.skip(f"symlinks unavailable on this platform: {error}")
    capsys.readouterr()

    assert main(["update", str(project), "--no-github-actions"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "error: Refusing to follow symlink" in captured.err
    assert outside.is_file()


def test_update_only_with_option_flags_preserves_metadata(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    project = _scaffold(tmp_path, replace(BASE, python="3.12"))
    meta_before = (project / METADATA_FILE).read_bytes()
    capsys.readouterr()

    assert main(["update", str(project), "--python", "3.13", "--only", "pyproject.toml"]) == 0
    out = capsys.readouterr().out
    assert "updated (append block)  pyproject.toml" in out
    assert "kept unchanged (partial update with --only)" in out
    assert 'pythonVersion = "3.13"' in (project / "pyproject.toml").read_text(encoding="utf-8")
    assert (project / METADATA_FILE).read_bytes() == meta_before
    assert load_metadata(project).options.python == "3.12"


def test_apply_update_rejects_symlinked_parent_directory(tmp_path: Path) -> None:
    project = _scaffold(tmp_path)
    (project / "scripts/check.py").write_text("# drifted\n", encoding="utf-8")
    plan = reposeed.update.plan_update(project, reposeed.update.UpdateOptions(force=True))

    outside_scripts = tmp_path / "outside_scripts"
    outside_scripts.mkdir()
    shutil.rmtree(project / "scripts")
    try:
        (project / "scripts").symlink_to(outside_scripts, target_is_directory=True)
    except OSError:
        pytest.skip("symlinks are not supported in this environment")

    with pytest.raises(UnsafePathError):
        reposeed.update.apply_update(project, plan)

    assert list(outside_scripts.iterdir()) == []


def test_update_option_overrides_preserve_local_edits_with_schema_v2(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    project = _scaffold(tmp_path, replace(BASE, profile="web", python="3.12", playwright=False))
    editorconfig = project / ".editorconfig"
    custom_editorconfig = editorconfig.read_text(encoding="utf-8") + "\n# local team tweak\n"
    editorconfig.write_text(custom_editorconfig, encoding="utf-8")
    capsys.readouterr()

    assert main(["update", str(project), "--python", "3.13", "--playwright"]) == 0
    out = capsys.readouterr().out
    assert "kept  .editorconfig" in out
    assert "created  frontend/tests/web-smoke.spec.ts" in out
    assert "options.python: 3.12 -> 3.13" in out
    assert "options.playwright: false -> true" in out
    assert editorconfig.read_text(encoding="utf-8") == custom_editorconfig
    assert (project / "frontend/tests/web-smoke.spec.ts").is_file()

    meta = load_metadata(project)
    assert meta.schema_version == 2
    assert meta.options.python == "3.13"
    assert meta.options.playwright is True
    assert ".editorconfig" in meta.files


def _set_tty(monkeypatch: pytest.MonkeyPatch, *, stdin: bool, stdout: bool) -> None:
    monkeypatch.setattr(reposeed.cli.sys.stdin, "isatty", lambda: stdin)
    monkeypatch.setattr(reposeed.cli.sys.stdout, "isatty", lambda: stdout)


def _forbid_input(monkeypatch: pytest.MonkeyPatch) -> None:
    def _boom(_prompt: str = "") -> str:
        raise AssertionError("must not prompt")

    monkeypatch.setattr("builtins.input", _boom)


def test_help_documents_update_confirmation_bypass_flags(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit) as info:
        main(["update", "--help"])
    assert info.value.code == 0
    out = capsys.readouterr().out
    assert "-y" in out
    assert "--yes" in out
    assert "--no-input" in out


def test_update_interactive_tty_confirm_and_abort(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    project = _scaffold(tmp_path)
    (project / ".editorconfig").unlink()
    monkeypatch.setattr(reposeed.cli, "_is_interactive", lambda: True)
    before = tree(project)
    capsys.readouterr()

    # Invalid input re-prompts, then 'n' aborts with exit code 130 without touching disk.
    abort_answers = iter(["invalid", "", "n"])
    monkeypatch.setattr("builtins.input", lambda _p="": next(abort_answers))
    assert main(["update", str(project)]) == 130
    abort_out = capsys.readouterr().out
    assert "Planned template updates:" in abort_out
    assert "create  .editorconfig" in abort_out
    assert "Please answer 'y' (yes), 'n' (no), 'd' (diff), or 's' (select)." in abort_out
    assert "Aborted." in abort_out
    assert tree(project) == before

    # Answering 'y' applies the update.
    monkeypatch.setattr("builtins.input", lambda _p="": "y")
    assert main(["update", str(project)]) == 0
    apply_out = capsys.readouterr().out
    assert "Planned template updates:" in apply_out
    assert "Applying template updates:" in apply_out
    assert "created  .editorconfig" in apply_out
    assert (project / ".editorconfig").is_file()


@pytest.mark.parametrize("error", [KeyboardInterrupt(), EOFError()], ids=["sigint", "eof"])
def test_update_interactive_cancel_at_top_prompt_exits_130(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    error: BaseException,
) -> None:
    project = _scaffold(tmp_path)
    (project / ".editorconfig").unlink()
    monkeypatch.setattr(reposeed.cli, "_is_interactive", lambda: True)
    before = tree(project)
    capsys.readouterr()

    def _raise(_prompt: str = "") -> str:
        raise error

    monkeypatch.setattr("builtins.input", _raise)
    assert main(["update", str(project)]) == 130
    out = capsys.readouterr().out
    assert "Aborted." in out
    assert tree(project) == before


def test_update_interactive_diff_shows_unified_diffs_and_deletions_then_reprompts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    project = _scaffold(tmp_path, replace(BASE, no_github_actions=False, python="3.12"))
    (project / ".editorconfig").unlink()
    monkeypatch.setattr(reposeed.cli, "_is_interactive", lambda: True)
    capsys.readouterr()

    answers = iter(["d", "y"])
    monkeypatch.setattr("builtins.input", lambda _p="": next(answers))
    assert main(["update", str(project), "--python", "3.13", "--no-github-actions"]) == 0
    out = capsys.readouterr().out

    # Unified diff for created file, append diff for pyproject.toml, and deletion notice for CI.
    assert "+++ b/.editorconfig" in out
    assert "pyproject.toml" in out
    assert "# .github/workflows/ci.yml (delete): file will be deleted" in out
    assert "created  .editorconfig" in out
    assert "deleted  .github/workflows/ci.yml" in out
    assert not (project / ".github/workflows/ci.yml").exists()
    assert (project / ".editorconfig").is_file()


def test_update_interactive_select_partial_skips_metadata_and_uv_sync(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    project = _scaffold(tmp_path)
    (project / ".editorconfig").unlink()
    (project / ".gitattributes").unlink()
    # Local-only edit produces a 'keep' action which must NOT be prompted in select mode.
    (project / "scripts/check.py").write_text("# local tweak\n", encoding="utf-8")

    updated_versions = dict(bundled_versions())
    updated_versions["PY_RUFF"] = "9.9.9"
    monkeypatch.setattr(reposeed.check, "bundled_versions", lambda: updated_versions)
    uv_calls: list[tuple[tuple[str, ...], Path]] = []
    monkeypatch.setattr(
        reposeed.update,
        "_run_uv_command",
        lambda cmd, cwd: uv_calls.append((tuple(cmd), cwd)),
    )
    monkeypatch.setattr(reposeed.cli, "_is_interactive", lambda: True)
    meta_before = (project / METADATA_FILE).read_bytes()
    capsys.readouterr()

    # Enter select mode: inspect diff on first file, accept it, then skip second file.
    answers = iter(["s", "d", "invalid", "y", "n"])
    monkeypatch.setattr("builtins.input", lambda _p="": next(answers))
    assert main(["update", str(project)]) == 0
    out = capsys.readouterr().out

    assert "[1/2]" in out
    assert "[2/2]" in out
    assert "scripts/check.py" in out
    assert "kept unchanged (partial update with interactive selection)" in out
    assert (project / ".editorconfig").is_file() or (project / ".gitattributes").is_file()
    assert not ((project / ".editorconfig").is_file() and (project / ".gitattributes").is_file())
    assert (project / METADATA_FILE).read_bytes() == meta_before
    assert uv_calls == []


def test_update_interactive_select_all_applies_remaining_and_refreshes_when_none_skipped(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    project = _scaffold(tmp_path)
    (project / ".editorconfig").unlink()
    (project / ".gitattributes").unlink()

    updated_versions = dict(bundled_versions())
    updated_versions["PY_RUFF"] = "9.9.9"
    monkeypatch.setattr(reposeed.check, "bundled_versions", lambda: updated_versions)
    uv_calls: list[tuple[tuple[str, ...], Path]] = []
    monkeypatch.setattr(
        reposeed.update,
        "_run_uv_command",
        lambda cmd, cwd: uv_calls.append((tuple(cmd), cwd)),
    )
    monkeypatch.setattr(reposeed.cli, "_is_interactive", lambda: True)
    capsys.readouterr()

    answers = iter(["s", "a"])
    monkeypatch.setattr("builtins.input", lambda _p="": next(answers))
    assert main(["update", str(project)]) == 0
    capsys.readouterr()

    assert (project / ".editorconfig").is_file()
    assert (project / ".gitattributes").is_file()
    assert uv_calls == [(("uv", "add", "--dev", "ruff==9.9.9"), project)]
    assert load_metadata(project).versions["PY_RUFF"] == "9.9.9"


def test_update_interactive_select_skip_all_aborts_without_disk_or_uv_changes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    project = _scaffold(tmp_path)
    (project / ".editorconfig").unlink()
    (project / ".gitattributes").unlink()

    updated_versions = dict(bundled_versions())
    updated_versions["PY_RUFF"] = "9.9.9"
    monkeypatch.setattr(reposeed.check, "bundled_versions", lambda: updated_versions)
    uv_calls: list[tuple[tuple[str, ...], Path]] = []
    monkeypatch.setattr(
        reposeed.update,
        "_run_uv_command",
        lambda cmd, cwd: uv_calls.append((tuple(cmd), cwd)),
    )
    monkeypatch.setattr(reposeed.cli, "_is_interactive", lambda: True)
    before = tree(project)
    capsys.readouterr()

    answers = iter(["s", "n", "n"])
    monkeypatch.setattr("builtins.input", lambda _p="": next(answers))
    assert main(["update", str(project)]) == 130
    assert "Aborted." in capsys.readouterr().out
    assert tree(project) == before
    assert uv_calls == []


@pytest.mark.parametrize(
    "second_input",
    ["q", KeyboardInterrupt(), EOFError()],
    ids=["quit", "sigint", "eof"],
)
def test_update_interactive_select_quit_or_interrupt_aborts_entire_update(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    second_input: str | BaseException,
) -> None:
    project = _scaffold(tmp_path)
    (project / ".editorconfig").unlink()
    (project / ".gitattributes").unlink()
    monkeypatch.setattr(reposeed.cli, "_is_interactive", lambda: True)
    before = tree(project)
    capsys.readouterr()

    inputs: list[str | BaseException] = ["s", "y", second_input]
    idx = 0

    def _fake_input(_prompt: str = "") -> str:
        nonlocal idx
        val = inputs[idx]
        idx += 1
        if isinstance(val, BaseException):
            raise val
        return val

    monkeypatch.setattr("builtins.input", _fake_input)
    assert main(["update", str(project)]) == 130
    assert "Aborted." in capsys.readouterr().out
    assert tree(project) == before


def test_update_interactive_select_skipping_conflict_returns_exit_0(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    project = _scaffold(tmp_path, replace(BASE, no_github_actions=False))
    ci_path = project / ".github/workflows/ci.yml"
    edited_ci = ci_path.read_text(encoding="utf-8") + "\n# local edit\n"
    ci_path.write_text(edited_ci, encoding="utf-8")
    (project / ".editorconfig").unlink()
    monkeypatch.setattr(reposeed.cli, "_is_interactive", lambda: True)
    meta_before = (project / METADATA_FILE).read_bytes()
    capsys.readouterr()

    # Plan has .editorconfig (create) and ci.yml (conflict from --no-github-actions).
    # Accept .editorconfig, skip the conflict on ci.yml -> exit 0, partial metadata kept.
    answers = iter(["s", "y", "d", "n"])
    monkeypatch.setattr("builtins.input", lambda _p="": next(answers))
    assert main(["update", str(project), "--no-github-actions"]) == 0
    out = capsys.readouterr().out
    assert "created  .editorconfig" in out
    assert "deactivated conditional file was modified locally" in out
    assert (project / ".editorconfig").is_file()
    assert ci_path.read_text(encoding="utf-8") == edited_ci
    assert (project / METADATA_FILE).read_bytes() == meta_before


def test_update_interactive_select_with_no_file_changes_reprompts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    project = _scaffold(tmp_path)
    meta_path = project / METADATA_FILE
    meta_data = json.loads(meta_path.read_text(encoding="utf-8"))
    meta_data["reposeed_version"] = "0.1.0"
    meta_path.write_text(json.dumps(meta_data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    monkeypatch.setattr(reposeed.cli, "_is_interactive", lambda: True)
    capsys.readouterr()

    answers = iter(["d", "s", "y"])
    monkeypatch.setattr("builtins.input", lambda _p="": next(answers))
    assert main(["update", str(project)]) == 0
    out = capsys.readouterr().out
    assert "No file diffs to display." in out
    assert "No file changes to select." in out
    assert load_metadata(project).reposeed_version == reposeed.__version__


@pytest.mark.parametrize("flag", ["-y", "--yes", "--no-input"])
def test_update_bypass_flags_skip_prompt_and_preserve_exit_codes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    flag: str,
) -> None:
    project = _scaffold(tmp_path, replace(BASE, no_github_actions=False))
    (project / ".editorconfig").unlink()
    monkeypatch.setattr(reposeed.cli, "_is_interactive", lambda: True)
    _forbid_input(monkeypatch)

    # Clean update returns 0 without prompting.
    assert main(["update", str(project), flag]) == 0
    assert (project / ".editorconfig").is_file()

    # Conflict update returns 1 without prompting.
    ci_path = project / ".github/workflows/ci.yml"
    ci_path.write_text(ci_path.read_text(encoding="utf-8") + "\n# local edit\n", encoding="utf-8")
    assert main(["update", str(project), "--no-github-actions", flag]) == 1


@pytest.mark.parametrize(
    ("stdin_tty", "stdout_tty"),
    [(False, False), (True, False), (False, True)],
    ids=["neither-tty", "stdin-only", "stdout-only"],
)
def test_update_non_tty_applies_without_prompting(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    stdin_tty: bool,
    stdout_tty: bool,
) -> None:
    project = _scaffold(tmp_path)
    (project / ".editorconfig").unlink()
    _set_tty(monkeypatch, stdin=stdin_tty, stdout=stdout_tty)
    _forbid_input(monkeypatch)

    assert main(["update", str(project)]) == 0
    assert (project / ".editorconfig").is_file()


def test_update_tty_does_not_prompt_on_dry_run_noop_or_dirty_tree(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    project = _scaffold(tmp_path)
    _init_git_repo(project)
    monkeypatch.setattr(reposeed.cli, "_is_interactive", lambda: True)
    _forbid_input(monkeypatch)

    # 1. Clean no-op project never prompts.
    assert main(["update", str(project)]) == 0
    assert "Already up to date." in capsys.readouterr().out

    # 2. --dry-run never prompts even when changes exist.
    (project / ".editorconfig").unlink()
    assert main(["update", str(project), "--dry-run"]) == 0
    assert "Dry run: no files will be modified." in capsys.readouterr().out

    # 3. Dirty git tree fails fast before prompting.
    assert main(["update", str(project)]) == 1
    assert "uncommitted git changes" in capsys.readouterr().err


def test_update_reconfigure_uses_single_final_confirmation_prompt(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    project = _scaffold(tmp_path, replace(BASE, profile="base"))
    monkeypatch.setattr(reposeed.cli, "_is_interactive", lambda: True)
    capsys.readouterr()

    prompts_seen: list[str] = []
    # Base profile has 4 option prompts (python, type_mode, version_format, github_actions),
    # followed by exactly ONE final confirmation prompt ('Apply update? [y/n/d/s]: ').
    answers = iter(["3.13", "", "", "y", "y"])

    def _capture_input(prompt: str = "") -> str:
        prompts_seen.append(prompt)
        return next(answers)

    monkeypatch.setattr("builtins.input", _capture_input)
    assert main(["update", str(project), "--reconfigure"]) == 0
    capsys.readouterr()

    assert len(prompts_seen) == 5
    assert prompts_seen[-1].strip() == "Apply update? [y/n/d/s]:"
    assert not any("Proceed with update?" in p for p in prompts_seen)
    assert load_metadata(project).options.python == "3.13"


def test_help_documents_recopy_and_force_behavior(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as root_info:
        main(["--help"])
    assert root_info.value.code == 0
    root_out = capsys.readouterr().out
    assert "reposeed recopy [PATH]" in root_out

    with pytest.raises(SystemExit) as update_info:
        main(["update", "--help"])
    assert update_info.value.code == 0
    update_out = capsys.readouterr().out
    assert "append-mode" in update_out
    assert "deactivated" in update_out

    with pytest.raises(SystemExit) as recopy_info:
        main(["recopy", "--help"])
    assert recopy_info.value.code == 0
    recopy_out = capsys.readouterr().out
    assert "reposeed recopy" in recopy_out
    assert "--dry-run" in recopy_out
    assert "--only" in recopy_out
    assert "--exclude" in recopy_out
    assert "--save-exclude" in recopy_out
    assert "--allow-dirty" in recopy_out
    assert "--no-sync-deps" in recopy_out
    assert "--no-github-actions" in recopy_out
    assert "--no-playwright" in recopy_out
    assert "--reconfigure" in recopy_out
    assert "--force" not in recopy_out
    assert "--conflict" not in recopy_out


@pytest.mark.parametrize(
    ("profile", "pyproject_rel"),
    [
        ("base", "pyproject.toml"),
        ("web", "backend/pyproject.toml"),
    ],
)
@pytest.mark.parametrize("mode", ["update_force", "recopy"])
def test_force_and_recopy_reconcile_edited_pyproject_toml(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    profile: str,
    pyproject_rel: str,
    mode: str,
) -> None:
    project = _scaffold(tmp_path, replace(BASE, profile=profile))
    pyproject = project / pyproject_rel
    original = pyproject.read_text(encoding="utf-8")
    edited = (
        original.replace("line-length = 100", "line-length = 88", 1)
        + "\n[tool.custom]\nflag = true\n"
    )
    pyproject.write_text(edited, encoding="utf-8")
    _init_git_repo(project)

    updated_versions = dict(bundled_versions())
    old_ruff = updated_versions["PY_RUFF"]
    updated_versions["PY_RUFF"] = "9.9.9"
    monkeypatch.setattr(reposeed.check, "bundled_versions", lambda: updated_versions)
    uv_calls: list[tuple[tuple[str, ...], Path]] = []
    monkeypatch.setattr(
        reposeed.update,
        "_run_uv_command",
        lambda cmd, cwd: uv_calls.append((tuple(cmd), cwd)),
    )
    capsys.readouterr()

    # Default update without --force still conflicts, skips uv sync, and keeps metadata stale.
    assert main(["update", str(project)]) == 1
    assert f"conflict (skipped)  {pyproject_rel}" in capsys.readouterr().out
    assert uv_calls == []
    assert load_metadata(project).versions["PY_RUFF"] == old_ruff

    # Forced update or recopy reconciles pyproject.toml cleanly and refreshes uv/metadata.
    cmd = (
        ["update", str(project), "--force"] if mode == "update_force" else ["recopy", str(project)]
    )
    assert main(cmd) == 0
    out = capsys.readouterr().out
    assert f"updated (append block)  {pyproject_rel}" in out
    assert f"refreshed  {METADATA_FILE}" in out

    reconciled = pyproject.read_text(encoding="utf-8")
    assert "[project]" in reconciled
    assert "[build-system]" in reconciled
    assert "[tool.custom]\nflag = true" in reconciled
    assert "line-length = 100" in reconciled
    assert "line-length = 88" not in reconciled

    # Ensure no duplicate [tool.*] table headers and valid TOML.
    tool_headers = re.findall(r"(?m)^\s*(\[tool\.[^\]]+\])\s*$", reconciled)
    assert len(tool_headers) == len(set(tool_headers))
    if sys.version_info >= (3, 11):
        import tomllib

        parsed = tomllib.loads(reconciled)
        assert parsed["tool"]["ruff"]["line-length"] == 100
        assert parsed["tool"]["custom"]["flag"] is True
        assert "build-system" in parsed

    expected_cwd = project / "backend" if PROFILES[profile].layout == "split" else project
    assert uv_calls == [(("uv", "add", "--dev", "ruff==9.9.9"), expected_cwd)]
    assert load_metadata(project).versions["PY_RUFF"] == "9.9.9"
    assert main(["check", str(project)]) == 0
    assert capsys.readouterr().out == "No drift detected.\n"


@pytest.mark.parametrize("mode", ["update_force", "recopy"])
def test_force_and_recopy_reconcile_edited_gitignore(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], mode: str
) -> None:
    # 1. Interior edit with boundary lines intact replaces the matched span in place.
    project = _scaffold(tmp_path / "span")
    gitignore = project / ".gitignore"
    original = gitignore.read_text(encoding="utf-8")
    edited = (
        "before-local.log\n" + original.replace("*.pyo", "# edited-inside", 1) + "after-local.log\n"
    )
    gitignore.write_text(edited, encoding="utf-8")
    capsys.readouterr()

    assert main(["update", str(project)]) == 1
    assert "conflict (skipped)  .gitignore" in capsys.readouterr().out

    cmd = (
        ["update", str(project), "--force"] if mode == "update_force" else ["recopy", str(project)]
    )
    assert main(cmd) == 0
    assert "updated (append block)  .gitignore" in capsys.readouterr().out
    updated = gitignore.read_text(encoding="utf-8")
    assert "before-local.log\n" in updated
    assert "after-local.log\n" in updated
    assert "*.pyo\n" in updated
    assert "# edited-inside" not in updated
    assert updated.count("# Python\n") == 1
    assert main(["check", str(project)]) == 0

    # 2. Removed boundary line falls back to cleanly appending the expected block.
    fallback_project = _scaffold(tmp_path / "fallback")
    fallback_gitignore = fallback_project / ".gitignore"
    fallback_gitignore.write_text("custom-only.log\n", encoding="utf-8")
    capsys.readouterr()

    fallback_cmd = (
        ["update", str(fallback_project), "--force"]
        if mode == "update_force"
        else ["recopy", str(fallback_project)]
    )
    assert main(fallback_cmd) == 0
    assert "updated (append block)  .gitignore" in capsys.readouterr().out
    fallback_text = fallback_gitignore.read_text(encoding="utf-8")
    assert "custom-only.log\n" in fallback_text
    assert "# Python\n" in fallback_text
    assert "Thumbs.db\n" in fallback_text
    assert main(["check", str(fallback_project)]) == 0


@pytest.mark.parametrize("mode", ["update_force", "recopy"])
def test_force_and_recopy_delete_modified_deactivated_files(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    mode: str,
) -> None:
    project = _scaffold(tmp_path / "base_ci", replace(BASE, no_github_actions=False))
    ci_path = project / ".github/workflows/ci.yml"
    ci_path.write_text(ci_path.read_text(encoding="utf-8") + "\n# local edit\n", encoding="utf-8")
    _init_git_repo(project)

    updated_versions = dict(bundled_versions())
    updated_versions["PY_RUFF"] = "9.9.9"
    monkeypatch.setattr(reposeed.check, "bundled_versions", lambda: updated_versions)
    uv_calls: list[tuple[tuple[str, ...], Path]] = []
    monkeypatch.setattr(
        reposeed.update,
        "_run_uv_command",
        lambda cmd, cwd: uv_calls.append((tuple(cmd), cwd)),
    )
    capsys.readouterr()

    # Default update without --force conflicts on locally modified deactivated workflow.
    assert main(["update", str(project), "--no-github-actions"]) == 1
    assert "conflict (skipped)  .github/workflows/ci.yml" in capsys.readouterr().out
    assert ci_path.is_file()
    assert uv_calls == []

    cmd = (
        ["update", str(project), "--force", "--no-github-actions"]
        if mode == "update_force"
        else ["recopy", str(project), "--no-github-actions"]
    )
    assert main(cmd) == 0
    out = capsys.readouterr().out
    assert "deleted  .github/workflows/ci.yml" in out
    assert f"refreshed  {METADATA_FILE}" in out
    assert not ci_path.exists()
    assert uv_calls == [(("uv", "add", "--dev", "ruff==9.9.9"), project)]
    meta = load_metadata(project)
    assert meta.options.no_github_actions is True
    assert meta.versions["PY_RUFF"] == "9.9.9"
    assert main(["check", str(project)]) == 0

    # Also verify modified deactivated Playwright spec in game profile.
    game_project = _scaffold(tmp_path / "game_pw", replace(BASE, profile="game"))
    spec_path = game_project / "frontend/tests/game-smoke.spec.ts"
    spec_path.write_text(
        spec_path.read_text(encoding="utf-8") + "\n// local spec edit\n", encoding="utf-8"
    )
    capsys.readouterr()

    game_cmd = (
        ["update", str(game_project), "--force", "--no-playwright"]
        if mode == "update_force"
        else ["recopy", str(game_project), "--no-playwright"]
    )
    assert main(game_cmd) == 0
    assert "deleted  frontend/tests/game-smoke.spec.ts" in capsys.readouterr().out
    assert not spec_path.exists()
    assert load_metadata(game_project).options.playwright is False
    assert main(["check", str(game_project)]) == 0


def test_recopy_dirty_git_guard_and_dry_run(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    project = _scaffold(tmp_path)
    _init_git_repo(project)
    (project / "scripts/check.py").write_text("# uncommitted edit\n", encoding="utf-8")
    before = tree(project)
    capsys.readouterr()

    # Dirty git tree must abort without --allow-dirty.
    assert main(["recopy", str(project)]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "uncommitted git changes" in captured.err
    assert "--allow-dirty" in captured.err
    assert tree(project) == before

    # Dry-run succeeds on dirty tree without modifying disk.
    assert main(["recopy", str(project), "--dry-run"]) == 0
    assert "overwrite  scripts/check.py" in capsys.readouterr().out
    assert tree(project) == before

    # --allow-dirty allows recopy to proceed.
    assert main(["recopy", str(project), "--allow-dirty"]) == 0
    assert (project / "scripts/check.py").read_text(encoding="utf-8") != "# uncommitted edit\n"
    assert main(["check", str(project)]) == 0


def test_recopy_preserves_starter_files_unless_targeted_with_only(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    project = _scaffold(tmp_path)
    _init_git_repo(project)
    (project / "scripts/check.py").write_text("# managed local edit\n", encoding="utf-8")
    (project / "README.md").write_text("# Custom README\n", encoding="utf-8")
    (project / "src/demo_app/__main__.py").write_text("# Custom main\n", encoding="utf-8")
    _commit_all(project, "Local edits to managed and starter files")
    capsys.readouterr()

    assert main(["recopy", str(project)]) == 0
    out = capsys.readouterr().out
    assert "updated  scripts/check.py" in out
    assert "README.md" not in out
    assert (project / "scripts/check.py").read_text(encoding="utf-8") != "# managed local edit\n"
    assert (project / "README.md").read_text(encoding="utf-8") == "# Custom README\n"
    assert (project / "src/demo_app/__main__.py").read_text(encoding="utf-8") == "# Custom main\n"
    _commit_all(project, "Commit recopy result")

    # Explicitly targeting a starter file with --only recopies only that starter file.
    assert main(["recopy", str(project), "--only", "README.md"]) == 0
    assert (project / "README.md").read_text(encoding="utf-8") != "# Custom README\n"
    assert (project / "src/demo_app/__main__.py").read_text(encoding="utf-8") == "# Custom main\n"


def test_update_rollback_on_write_file_oserror_restores_all_and_cleans_created(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    project = _scaffold(tmp_path, replace(BASE, python="3.12", no_github_actions=False))
    # Delete .editorconfig so update plans a "create", and drift scripts/check.py for "--force".
    (project / ".editorconfig").unlink()
    (project / "scripts/check.py").write_text("# local edit\n", encoding="utf-8")
    before = tree(project)

    real_write = reposeed.update.write_file
    write_calls = 0

    def failing_write(path: Path, text: str, *, root: Path | None = None) -> None:
        nonlocal write_calls
        write_calls += 1
        if write_calls == 2:
            raise OSError("simulated disk full")
        real_write(path, text, root=root)

    monkeypatch.setattr(reposeed.update, "write_file", failing_write)
    capsys.readouterr()

    assert main(["update", str(project), "--force", "--python", "3.13", "--no-github-actions"]) == 1
    err = capsys.readouterr().err
    assert "error: simulated disk full" in err
    assert "Rolled back update changes" in err
    assert tree(project) == before
    assert not (project / MARKER_NAME).exists()


def test_update_rollback_on_write_file_oserror_removes_rej_and_created_dirs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    project = _scaffold(tmp_path, replace(BASE, python="3.12", no_github_actions=False))
    # Create a 3-way conflict on pyproject.toml (via --conflict rej) and remove .github/workflows/.
    shutil.rmtree(project / ".github")
    editorconfig = project / ".editorconfig"
    editorconfig.write_text("root = false\nindent_size = 2\n", encoding="utf-8")
    # Alter stored baseline so both_changed triggers a merge conflict on .editorconfig.
    meta_path = project / METADATA_FILE
    meta_data = json.loads(meta_path.read_text(encoding="utf-8"))
    meta_data["files"][".editorconfig"] = {
        "sha256": reposeed.metadata.sha256_text("root = true\nindent_size = 8\n"),
        "content_zlib_b64": reposeed.metadata.encode_baseline(
            "root = true\nindent_size = 8\n"
        ).content_zlib_b64,
    }
    meta_path.write_text(json.dumps(meta_data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    before = tree(project)

    real_write = reposeed.update.write_file
    wrote_rej = False

    def fail_after_rej(path: Path, text: str, *, root: Path | None = None) -> None:
        nonlocal wrote_rej
        real_write(path, text, root=root)
        if path.name.endswith(".rej"):
            wrote_rej = True
        elif wrote_rej:
            raise OSError("simulated write failure after rej")

    monkeypatch.setattr(reposeed.update, "write_file", fail_after_rej)
    capsys.readouterr()

    assert main(["update", str(project), "--conflict", "rej", "--python", "3.13"]) == 1
    assert wrote_rej
    err = capsys.readouterr().err
    assert "simulated write failure after rej" in err
    assert "Rolled back update changes" in err
    assert tree(project) == before
    assert not (project / ".editorconfig.rej").exists()
    assert not (project / ".github").exists()
    assert not (project / MARKER_NAME).exists()


def test_update_rollback_on_append_file_oserror(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    project = _scaffold(tmp_path, replace(BASE, python="3.12"))
    (project / ".gitignore").unlink()
    before = tree(project)

    def fail_append(_path: Path, _text: str, *, root: Path | None = None) -> None:
        raise OSError("simulated append error")

    monkeypatch.setattr(reposeed.update, "append_file", fail_append)
    capsys.readouterr()

    assert main(["update", str(project), "--python", "3.13"]) == 1
    err = capsys.readouterr().err
    assert "error: simulated append error" in err
    assert "Rolled back update changes" in err
    assert tree(project) == before
    assert not (project / ".gitignore").exists()
    assert not (project / MARKER_NAME).exists()


def test_update_rollback_on_delete_contained_file_oserror(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    project = _scaffold(tmp_path, replace(BASE, python="3.12", no_github_actions=False))
    before = tree(project)

    def fail_delete(_root_real: Path, _rel_path: str | Path) -> bool:
        raise OSError("simulated unlink error")

    monkeypatch.setattr(reposeed.update, "delete_contained_file", fail_delete)
    capsys.readouterr()

    assert main(["update", str(project), "--python", "3.13", "--no-github-actions"]) == 1
    err = capsys.readouterr().err
    assert "error: simulated unlink error" in err
    assert "Rolled back update changes" in err
    assert tree(project) == before
    assert (project / ".github/workflows/ci.yml").is_file()
    assert not (project / MARKER_NAME).exists()


@pytest.mark.parametrize("profile", ["base", "web"])
def test_update_rollback_on_uv_command_failure_restores_files_and_deps(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    profile: str,
) -> None:
    project = _scaffold(tmp_path, replace(BASE, profile=profile, docker=True))
    sync_dir = project / "backend" if PROFILES[profile].layout == "split" else project
    uv_lock = sync_dir / "uv.lock"
    uv_lock.write_text("# pre-existing lock\n", encoding="utf-8")
    before = tree(project)

    updated_versions = dict(bundled_versions())
    updated_versions["PY_RUFF"] = "9.9.9"
    updated_versions["DOCKER_UV"] = "99.0.0"
    monkeypatch.setattr(reposeed.check, "bundled_versions", lambda: updated_versions)

    def mutate_then_fail_uv(_cmd: object, cwd: Path) -> None:
        (cwd / "pyproject.toml").write_text("# mutated by uv add\n", encoding="utf-8")
        (cwd / "uv.lock").write_text("# mutated lock\n", encoding="utf-8")
        raise reposeed.update.UpdateError("uv add failed mid-sync")

    monkeypatch.setattr(reposeed.update, "_run_uv_command", mutate_then_fail_uv)
    capsys.readouterr()

    assert main(["update", str(project)]) == 1
    err = capsys.readouterr().err
    assert "error: uv add failed mid-sync" in err
    assert "Rolled back update changes" in err
    assert tree(project) == before
    assert not (project / MARKER_NAME).exists()


def test_update_rollback_on_write_metadata_oserror(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    project = _scaffold(tmp_path, replace(BASE, python="3.12"))
    before = tree(project)

    def fail_metadata(*_args: object, **_kwargs: object) -> None:
        raise OSError("metadata disk error")

    monkeypatch.setattr(reposeed.update, "write_metadata", fail_metadata)
    capsys.readouterr()

    assert main(["update", str(project), "--python", "3.13"]) == 1
    err = capsys.readouterr().err
    assert "error: metadata disk error" in err
    assert "Rolled back update changes" in err
    assert tree(project) == before
    assert not (project / MARKER_NAME).exists()


def test_update_rollback_on_keyboard_interrupt_exits_130(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    project = _scaffold(tmp_path, replace(BASE, python="3.12", no_github_actions=False))
    (project / ".editorconfig").unlink()
    before = tree(project)

    real_write = reposeed.update.write_file
    calls = 0

    def interrupt_second_write(path: Path, text: str, *, root: Path | None = None) -> None:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise KeyboardInterrupt
        real_write(path, text, root=root)

    monkeypatch.setattr(reposeed.update, "write_file", interrupt_second_write)
    capsys.readouterr()

    assert main(["update", str(project), "--python", "3.13", "--no-github-actions"]) == 130
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "error:" not in captured.err
    assert "Rolled back update changes" in captured.err
    assert tree(project) == before
    assert not (project / MARKER_NAME).exists()


def test_update_clean_commit_and_dry_run_leave_no_marker_or_backup_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    project = _scaffold(tmp_path, replace(BASE, python="3.12"))
    created_trackers: list[RollbackTracker] = []
    seen_backup_dirs: list[Path] = []
    real_tracker_cls = RollbackTracker

    class SpyTracker(real_tracker_cls):
        def __init__(
            self,
            root: Path,
            *,
            watch_scopes: tuple[str, ...] | None = None,
            temp_backups: bool = False,
        ) -> None:
            super().__init__(root, watch_scopes=watch_scopes, temp_backups=temp_backups)
            created_trackers.append(self)

        def backup(self, path: Path) -> None:
            super().backup(path)
            if self.backup_dir is not None and self.backup_dir not in seen_backup_dirs:
                seen_backup_dirs.append(self.backup_dir)

    monkeypatch.setattr(reposeed.update, "RollbackTracker", SpyTracker)
    capsys.readouterr()

    # 1. --dry-run must never create a RollbackTracker, marker, or temp backup dir.
    assert main(["update", str(project), "--python", "3.13", "--dry-run"]) == 0
    assert created_trackers == []
    assert seen_backup_dirs == []
    assert not (project / MARKER_NAME).exists()

    # 2. Real update creates temp backup dir during execution and cleans up both on commit.
    assert main(["update", str(project), "--python", "3.13"]) == 0
    assert len(created_trackers) == 1
    assert len(seen_backup_dirs) == 1
    assert not seen_backup_dirs[0].exists()
    assert not (project / MARKER_NAME).exists()
    assert load_metadata(project).options.python == "3.13"


def test_update_failed_rollback_preserves_marker_and_reports_recovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    project = _scaffold(tmp_path, replace(BASE, python="3.12"))
    pyproject_before = (project / "pyproject.toml").read_bytes()
    meta_before = (project / METADATA_FILE).read_bytes()

    def fail_metadata(*_args: object, **_kwargs: object) -> None:
        raise OSError("metadata write boom")

    real_restore = reposeed.rollback._restore_backup_file
    failed_once = False

    def fail_one_restore(target: Path, snapshot: Path) -> str | None:
        nonlocal failed_once
        if target.name == "pyproject.toml" and not failed_once:
            failed_once = True
            return "permission denied"
        return real_restore(target, snapshot)

    monkeypatch.setattr(reposeed.update, "write_metadata", fail_metadata)
    monkeypatch.setattr(reposeed.rollback, "_restore_backup_file", fail_one_restore)
    capsys.readouterr()

    assert main(["update", str(project), "--python", "3.13"]) == 1
    err = capsys.readouterr().err
    assert "error: metadata write boom" in err
    assert "Rollback failed" in err
    assert "permission denied" in err
    assert MARKER_NAME in err
    assert "Backup snapshots remain at " in err
    assert (project / MARKER_NAME).is_file()
    # Other backed-up files were still restored even though pyproject.toml failed.
    assert (project / METADATA_FILE).read_bytes() == meta_before
    assert (project / "pyproject.toml").read_bytes() != pyproject_before

    # Extract and clean up the preserved temp backup directory from stderr.
    marker_phrase = "Backup snapshots remain at "
    backup_path_str = err.split(marker_phrase, 1)[1].strip().rstrip(".")
    backup_dir = Path(backup_path_str)
    assert backup_dir.is_dir()
    reposeed.rollback._remove_tree(backup_dir)


@pytest.mark.parametrize("repo_mode", ["clean_git", "dirty_git", "non_git"])
def test_update_rollback_across_clean_allow_dirty_and_non_git_repos(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    repo_mode: str,
) -> None:
    no_git = repo_mode == "non_git"
    project = _scaffold(tmp_path, replace(BASE, no_git=no_git, docker=True))
    if not no_git:
        _init_git_repo(project)
    if repo_mode == "dirty_git":
        (project / "README.md").write_text("# Dirty uncommitted edit\n", encoding="utf-8")

    before = tree(project)
    updated_versions = dict(bundled_versions())
    updated_versions["PY_RUFF"] = "9.9.9"
    updated_versions["DOCKER_UV"] = "99.0.0"
    monkeypatch.setattr(reposeed.check, "bundled_versions", lambda: updated_versions)

    def fail_uv(_cmd: object, cwd: Path) -> None:
        (cwd / "pyproject.toml").write_text("# corrupted by uv\n", encoding="utf-8")
        raise reposeed.update.UpdateError("uv sync failed")

    monkeypatch.setattr(reposeed.update, "_run_uv_command", fail_uv)
    capsys.readouterr()

    cli_args = ["update", str(project)]
    if repo_mode == "dirty_git":
        cli_args.append("--allow-dirty")

    assert main(cli_args) == 1
    err = capsys.readouterr().err
    assert "error: uv sync failed" in err
    assert "Rolled back update changes" in err
    assert tree(project) == before
    assert not (project / MARKER_NAME).exists()
