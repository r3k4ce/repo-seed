import json
import os
import shutil
import subprocess
from dataclasses import replace
from pathlib import Path

import pytest

import reposeed.check
import reposeed.create
import reposeed.update
from reposeed.cli import Options, main
from reposeed.create import create
from reposeed.metadata import METADATA_FILE, load_metadata
from reposeed.profiles import PROFILES
from reposeed.render import read_template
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
    capsys.readouterr()

    assert main(["update", str(project)]) == 0
    out = capsys.readouterr().out
    assert "scripts/check.py" in out
    assert ".editorconfig" in out
    assert "PY_RUFF" in out
    assert METADATA_FILE in out

    assert (project / ".editorconfig").is_file()
    assert (project / "scripts/check.py").read_text(encoding="utf-8") != "# drifted\n"
    refreshed = load_metadata(project)
    assert refreshed.versions["PY_RUFF"] == "9.9.9"
    assert refreshed.reposeed_version == reposeed.__version__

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
    assert "overwrite  scripts/check.py" in out
    assert "create  .editorconfig" in out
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

    assert main(["update", str(project), "--only", r"scripts\*.py"]) == 0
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

    # With --allow-dirty, the update proceeds.
    assert main(["update", str(project), "--allow-dirty"]) == 0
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
    (project / "scripts/check.py").write_text("# drifted\n", encoding="utf-8")

    updated_versions = dict(bundled_versions())
    old_ruff = updated_versions["PY_RUFF"]
    updated_versions["PY_RUFF"] = "9.9.9"
    monkeypatch.setattr(reposeed.check, "bundled_versions", lambda: updated_versions)
    meta_before = (project / METADATA_FILE).read_bytes()
    capsys.readouterr()

    # Dry-run also reports the conflict and exits 1 without modifying disk.
    before = tree(project)
    assert main(["update", str(project), "--dry-run"]) == 1
    dry_out = capsys.readouterr().out
    assert "conflict (skip)  pyproject.toml" in dry_out
    assert tree(project) == before

    # Apply skips pyproject.toml, updates non-conflicting files, keeps .reposeed.json stale.
    assert main(["update", str(project)]) == 1
    out = capsys.readouterr().out
    assert "conflict (skipped)  pyproject.toml" in out
    assert "kept unchanged due to unresolved conflicts" in out
    assert pyproject.read_text(encoding="utf-8") == custom_pyproject
    assert (project / "scripts/check.py").read_text(encoding="utf-8") != "# drifted\n"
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
    (project / "Dockerfile").write_text("# drifted\n", encoding="utf-8")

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
    (project / "scripts/check.py").write_text("# drifted\n", encoding="utf-8")

    meta_path = project / METADATA_FILE
    meta_data = json.loads(meta_path.read_text(encoding="utf-8"))
    meta_data["reposeed_version"] = "0.1.0"
    meta_path.write_text(json.dumps(meta_data, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    updated_versions = dict(bundled_versions())
    updated_versions["PY_RUFF"] = "9.9.9"
    monkeypatch.setattr(reposeed.check, "bundled_versions", lambda: updated_versions)
    capsys.readouterr()

    assert main(["update", str(project)]) == 0
    out = capsys.readouterr().out
    assert "updated  scripts/check.py" in out
    assert f"refreshed  {METADATA_FILE}" in out
    assert "Excluded files (2):" in out
    assert "  Dockerfile" in out
    assert "  .github/workflows/ci.yml" in out

    # Excluded files must not be overwritten; other drifted files are updated.
    assert (project / "Dockerfile").read_text(encoding="utf-8") == "# custom docker\n"
    assert (project / ".github/workflows/ci.yml").read_text(encoding="utf-8") == "# custom ci\n"
    assert (project / "scripts/check.py").read_text(encoding="utf-8") != "# drifted\n"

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
    (project / "README.md").write_text("# custom readme\n", encoding="utf-8")
    (project / "scripts/check.py").write_text("# drifted check\n", encoding="utf-8")

    updated_versions = dict(bundled_versions())
    updated_versions["PY_RUFF"] = "9.9.9"
    monkeypatch.setattr(reposeed.check, "bundled_versions", lambda: updated_versions)
    meta_before = (project / METADATA_FILE).read_bytes()
    capsys.readouterr()

    assert main(["update", str(project), "--exclude", "README.md"]) == 0
    out = capsys.readouterr().out
    assert "updated  scripts/check.py" in out
    assert "kept unchanged (partial update with --exclude)" in out
    assert "Excluded files (1):" in out
    assert "  README.md" in out

    assert (project / "README.md").read_text(encoding="utf-8") == "# custom readme\n"
    assert (project / "scripts/check.py").read_text(encoding="utf-8") != "# drifted check\n"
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
    (project / "README.md").write_text("# custom readme\n", encoding="utf-8")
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
                "README.md",
                "--save-exclude",
            ]
        )
        == 0
    )
    refreshed = load_metadata(project)
    assert refreshed.exclude == ("Dockerfile", "README.md")
    assert refreshed.versions["PY_RUFF"] == "9.9.9"


def test_update_save_exclude_keeps_metadata_unchanged_on_conflict_and_rejects_invalid(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    project = _scaffold(tmp_path)
    (project / "README.md").write_text("# custom readme\n", encoding="utf-8")
    pyproject = project / "pyproject.toml"
    pyproject.write_text(
        pyproject.read_text(encoding="utf-8").replace("line-length = 100", "line-length = 88"),
        encoding="utf-8",
    )
    meta_before = (project / METADATA_FILE).read_bytes()
    capsys.readouterr()

    assert main(["update", str(project), "--exclude", "README.md", "--save-exclude"]) == 1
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
    project = _scaffold(tmp_path, replace(BASE, exclude=("README.md",)))
    (project / "README.md").write_text("# custom readme\n", encoding="utf-8")
    capsys.readouterr()

    assert main(["update", str(project)]) == 0
    out = capsys.readouterr().out
    assert out == "Already up to date.\n\nExcluded files (1):\n  README.md\n"
