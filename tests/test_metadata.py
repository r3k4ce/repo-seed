import json
from dataclasses import replace
from pathlib import Path

import pytest

from reposeed import __version__
from reposeed.cli import Options
from reposeed.create import create
from reposeed.metadata import (
    METADATA_FILE,
    SCHEMA_VERSION,
    MetadataError,
    load_metadata,
)
from reposeed.profiles import PROFILES
from reposeed.versions import bundled_versions
from tests.fakes import FakeRunner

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
def test_metadata_written_and_deterministic(tmp_path: Path, profile: str) -> None:
    options = replace(BASE, profile=profile)
    project = _scaffold(tmp_path, options)
    path = project / METADATA_FILE
    raw_bytes = path.read_bytes()

    assert b"\r" not in raw_bytes
    text = raw_bytes.decode("utf-8")
    assert text.endswith("\n")
    assert not text.endswith("\n\n")

    parsed = json.loads(text)
    assert text == json.dumps(parsed, indent=2, sort_keys=True) + "\n"
    assert parsed["schema_version"] == SCHEMA_VERSION
    assert parsed["reposeed_version"] == __version__
    assert parsed["profile"] == profile
    assert parsed["options"] == {
        "name": "demo-app",
        "python": "3.12",
        "type_mode": "standard",
        "no_git": False,
        "no_install_hooks": False,
        "no_github_actions": False,
        "version_format": "0.0.0",
    }

    metadata = load_metadata(project)
    assert metadata.schema_version == SCHEMA_VERSION == 2
    assert metadata.reposeed_version == __version__
    assert metadata.profile == profile
    assert metadata.options == options
    assert ".editorconfig" in metadata.files
    assert "scripts/check.py" in metadata.files
    assert "README.md" not in metadata.files
    assert "pyproject.toml" not in metadata.files
    assert "backend/pyproject.toml" not in metadata.files


def test_profile_applied_versions_are_scoped(tmp_path: Path) -> None:
    versions = bundled_versions()

    base_meta = load_metadata(_scaffold(tmp_path / "base", BASE))
    assert "UV_MIN" in base_meta.versions
    assert "PY_RUFF" in base_meta.versions
    assert "PY_PYSIDE6" not in base_meta.versions
    assert "NODE_MIN" not in base_meta.versions
    assert "NPM_REACT" not in base_meta.versions

    desktop_meta = load_metadata(_scaffold(tmp_path / "desktop", replace(BASE, profile="desktop")))
    assert desktop_meta.versions["PY_PYSIDE6"] == versions["PY_PYSIDE6"]
    assert "NODE_MIN" not in desktop_meta.versions

    web_meta = load_metadata(_scaffold(tmp_path / "web", replace(BASE, profile="web")))
    assert web_meta.versions["NODE_MIN"] == versions["NODE_MIN"]
    assert web_meta.versions["PY_FASTAPI"] == versions["PY_FASTAPI"]
    assert web_meta.versions["NPM_REACT"] == versions["NPM_REACT"]
    assert "NPM_PHASER" not in web_meta.versions
    assert "PY_PYSIDE6" not in web_meta.versions

    game_meta = load_metadata(_scaffold(tmp_path / "game", replace(BASE, profile="game")))
    assert game_meta.versions["NODE_MIN"] == versions["NODE_MIN"]
    assert game_meta.versions["NPM_PHASER"] == versions["NPM_PHASER"]
    assert game_meta.versions["NPM_PLAYWRIGHT_TEST"] == versions["NPM_PLAYWRIGHT_TEST"]
    assert "NPM_REACT" not in game_meta.versions


def test_load_metadata_missing_file(tmp_path: Path) -> None:
    with pytest.raises(MetadataError, match=r"Missing \.reposeed\.json"):
        load_metadata(tmp_path)


def test_load_metadata_nonexistent_dir(tmp_path: Path) -> None:
    with pytest.raises(MetadataError, match="Directory does not exist"):
        load_metadata(tmp_path / "nope")


def test_load_metadata_not_a_dir(tmp_path: Path) -> None:
    file_path = tmp_path / "file.txt"
    file_path.write_text("hi", encoding="utf-8")
    with pytest.raises(MetadataError, match="Not a directory"):
        load_metadata(file_path)


def test_load_metadata_invalid_json(tmp_path: Path) -> None:
    (tmp_path / METADATA_FILE).write_text("{not valid json", encoding="utf-8")
    with pytest.raises(MetadataError, match="Invalid JSON"):
        load_metadata(tmp_path)


def _valid_payload() -> dict[str, object]:
    return {
        "schema_version": 1,
        "reposeed_version": "0.2.0",
        "profile": "base",
        "options": {
            "name": "demo-app",
            "python": "3.12",
            "type_mode": "standard",
            "no_git": False,
            "no_install_hooks": False,
            "no_github_actions": False,
        },
        "versions": {"UV_MIN": "0.5.0"},
    }


@pytest.mark.parametrize(
    ("mutator", "pattern"),
    [
        (lambda _d: ["not", "an", "object"], "root must be a JSON object"),
        (lambda d: {**d, "schema_version": True}, "schema_version"),
        (lambda d: {**d, "schema_version": 99}, "unsupported schema_version"),
        (lambda d: {**d, "reposeed_version": ""}, "reposeed_version"),
        (lambda d: {**d, "profile": "unknown"}, "unknown profile"),
        (lambda d: {**d, "options": "bad"}, "'options' must be a JSON object"),
        (
            lambda d: {**d, "options": {**d["options"], "type_mode": "loose"}},  # type: ignore[dict-item]
            "invalid options.type_mode",
        ),
        (
            lambda d: {**d, "options": {**d["options"], "no_git": "yes"}},  # type: ignore[dict-item]
            "'no_git' must be a boolean",
        ),
        (
            lambda d: {**d, "options": {**d["options"], "playwright": "yes"}},  # type: ignore[dict-item]
            "'playwright' must be a boolean",
        ),
        (
            lambda d: {**d, "options": {**d["options"], "docker": "yes"}},  # type: ignore[dict-item]
            "'docker' must be a boolean",
        ),
        (
            lambda d: {**d, "options": {**d["options"], "version_format": "1.0"}},  # type: ignore[dict-item]
            "invalid options.version_format",
        ),
        (lambda d: {**d, "versions": {"PY_RUFF": 123}}, "versions\\['PY_RUFF'\\]"),
    ],
)
def test_load_metadata_rejects_invalid_schema(
    tmp_path: Path, mutator: object, pattern: str
) -> None:
    assert callable(mutator)
    payload = mutator(_valid_payload())
    (tmp_path / METADATA_FILE).write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(MetadataError, match=pattern):
        load_metadata(tmp_path)


def test_metadata_playwright_explicit_and_legacy(tmp_path: Path) -> None:
    versions = bundled_versions()

    web_pw = _scaffold(tmp_path / "web-pw", replace(BASE, profile="web", playwright=True))
    web_pw_raw = json.loads((web_pw / METADATA_FILE).read_text(encoding="utf-8"))
    assert web_pw_raw["options"]["playwright"] is True
    web_pw_meta = load_metadata(web_pw)
    assert web_pw_meta.options.playwright is True
    assert web_pw_meta.versions["NPM_PLAYWRIGHT_TEST"] == versions["NPM_PLAYWRIGHT_TEST"]

    web_default = _scaffold(tmp_path / "web-def", replace(BASE, profile="web"))
    web_default_meta = load_metadata(web_default)
    assert web_default_meta.options.playwright is None
    assert "NPM_PLAYWRIGHT_TEST" not in web_default_meta.versions

    game_no_pw = _scaffold(tmp_path / "game-no-pw", replace(BASE, profile="game", playwright=False))
    game_no_pw_raw = json.loads((game_no_pw / METADATA_FILE).read_text(encoding="utf-8"))
    assert game_no_pw_raw["options"]["playwright"] is False
    game_no_pw_meta = load_metadata(game_no_pw)
    assert game_no_pw_meta.options.playwright is False
    assert "NPM_PLAYWRIGHT_TEST" not in game_no_pw_meta.versions

    legacy_dir = tmp_path / "legacy"
    legacy_dir.mkdir()
    payload = _valid_payload()
    payload["profile"] = "game"
    (legacy_dir / METADATA_FILE).write_text(json.dumps(payload), encoding="utf-8")
    legacy_meta = load_metadata(legacy_dir)
    assert legacy_meta.options.playwright is None
    assert legacy_meta.options.version_format == "0.0.0"


def test_metadata_docker_explicit_and_legacy(tmp_path: Path) -> None:
    versions = bundled_versions()

    base_docker = _scaffold(tmp_path / "base-docker", replace(BASE, docker=True))
    base_raw = json.loads((base_docker / METADATA_FILE).read_text(encoding="utf-8"))
    assert base_raw["options"]["docker"] is True
    base_meta = load_metadata(base_docker)
    assert base_meta.options.docker is True
    assert base_meta.versions["DOCKER_UV"] == versions["DOCKER_UV"]
    assert "DOCKER_NODE" not in base_meta.versions

    base_default = _scaffold(tmp_path / "base-default", BASE)
    base_default_raw = json.loads((base_default / METADATA_FILE).read_text(encoding="utf-8"))
    assert "docker" not in base_default_raw["options"]
    base_default_meta = load_metadata(base_default)
    assert base_default_meta.options.docker is None
    assert "DOCKER_UV" not in base_default_meta.versions
    assert "DOCKER_NODE" not in base_default_meta.versions

    web_docker = _scaffold(tmp_path / "web-docker", replace(BASE, profile="web", docker=True))
    web_meta = load_metadata(web_docker)
    assert web_meta.options.docker is True
    assert web_meta.versions["DOCKER_UV"] == versions["DOCKER_UV"]
    assert web_meta.versions["DOCKER_NODE"] == versions["DOCKER_NODE"]

    web_no_docker = _scaffold(
        tmp_path / "web-no-docker", replace(BASE, profile="web", docker=False)
    )
    web_no_docker_raw = json.loads((web_no_docker / METADATA_FILE).read_text(encoding="utf-8"))
    assert web_no_docker_raw["options"]["docker"] is False
    web_no_docker_meta = load_metadata(web_no_docker)
    assert web_no_docker_meta.options.docker is False
    assert "DOCKER_UV" not in web_no_docker_meta.versions
    assert "DOCKER_NODE" not in web_no_docker_meta.versions

    legacy_dir = tmp_path / "legacy-docker"
    legacy_dir.mkdir()
    (legacy_dir / METADATA_FILE).write_text(json.dumps(_valid_payload()), encoding="utf-8")
    assert load_metadata(legacy_dir).options.docker is None


def _make_symlink(link: Path, target: Path, *, target_is_directory: bool = False) -> None:
    try:
        link.symlink_to(target, target_is_directory=target_is_directory)
    except (OSError, NotImplementedError) as error:
        pytest.skip(f"symlinks unavailable on this platform: {error}")


def test_load_metadata_rejects_symlink_escaping_root(tmp_path: Path) -> None:
    outside = tmp_path / "outside.json"
    outside.write_text(json.dumps(_valid_payload()), encoding="utf-8")
    repo = tmp_path / "repo"
    repo.mkdir()
    _make_symlink(repo / METADATA_FILE, outside)

    with pytest.raises(MetadataError, match=r"Refusing to follow symlink"):
        load_metadata(repo)


def test_load_metadata_rejects_dangling_symlink(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _make_symlink(repo / METADATA_FILE, tmp_path / "does_not_exist.json")

    with pytest.raises(MetadataError, match=r"Refusing to follow symlink"):
        load_metadata(repo)


def test_load_metadata_allows_symlinked_root_ancestor(tmp_path: Path) -> None:
    _scaffold(tmp_path / "real_parent")
    link_parent = tmp_path / "link_parent"
    _make_symlink(link_parent, tmp_path / "real_parent", target_is_directory=True)

    metadata = load_metadata(link_parent / "project")
    assert metadata.profile == "base"


def test_metadata_exclude_omitted_when_empty_and_persisted_when_set(tmp_path: Path) -> None:
    default_project = _scaffold(tmp_path / "default", BASE)
    default_raw = json.loads((default_project / METADATA_FILE).read_text(encoding="utf-8"))
    assert "exclude" not in default_raw
    assert load_metadata(default_project).exclude == ()

    excluded_options = replace(
        BASE,
        exclude=("./Dockerfile", r".github\workflows\ci.yml", "scripts/", "Dockerfile"),
    )
    excluded_project = _scaffold(tmp_path / "excluded", excluded_options)
    excluded_raw = json.loads((excluded_project / METADATA_FILE).read_text(encoding="utf-8"))
    assert excluded_raw["exclude"] == ["Dockerfile", ".github/workflows/ci.yml", "scripts"]

    loaded = load_metadata(excluded_project)
    assert loaded.exclude == ("Dockerfile", ".github/workflows/ci.yml", "scripts")


def test_load_metadata_accepts_empty_and_normalizes_exclude(tmp_path: Path) -> None:
    empty_dir = tmp_path / "empty-exclude"
    empty_dir.mkdir()
    payload = _valid_payload()
    payload["exclude"] = []
    (empty_dir / METADATA_FILE).write_text(json.dumps(payload), encoding="utf-8")
    assert load_metadata(empty_dir).exclude == ()

    norm_dir = tmp_path / "norm-exclude"
    norm_dir.mkdir()
    payload = _valid_payload()
    payload["exclude"] = ["./README.md", r"scripts\*.py", "README.md"]
    (norm_dir / METADATA_FILE).write_text(json.dumps(payload), encoding="utf-8")
    assert load_metadata(norm_dir).exclude == ("README.md", "scripts/*.py")


@pytest.mark.parametrize(
    ("bad_exclude", "pattern"),
    [
        ("Dockerfile", "'exclude' must be a list"),
        ({"Dockerfile": True}, "'exclude' must be a list"),
        ([123], "'exclude' entries must be non-empty strings"),
        ([""], "'exclude' entries must be non-empty strings"),
        (["   "], "'exclude' entries must be non-empty strings"),
        (["./"], "'exclude' entries must be non-empty strings"),
        (["../secret.txt"], "must not contain '\\.\\.'"),
        (["scripts/../.env"], "must not contain '\\.\\.'"),
        ([".."], "must not contain '\\.\\.'"),
    ],
)
def test_load_metadata_rejects_invalid_exclude(
    tmp_path: Path, bad_exclude: object, pattern: str
) -> None:
    payload = _valid_payload()
    payload["exclude"] = bad_exclude
    (tmp_path / METADATA_FILE).write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(MetadataError, match=pattern):
        load_metadata(tmp_path)


def test_load_metadata_v1_backward_compatible_and_v2_validates_baselines(tmp_path: Path) -> None:
    v1_dir = tmp_path / "v1"
    v1_dir.mkdir()
    (v1_dir / METADATA_FILE).write_text(json.dumps(_valid_payload()), encoding="utf-8")
    v1_meta = load_metadata(v1_dir)
    assert v1_meta.schema_version == 1
    assert v1_meta.files == {}

    # Schema v2 rejects invalid sha256, corrupt base64/zlib, and mismatched sha256.
    bad_cases = [
        (
            {".editorconfig": {"sha256": "not-a-hash", "content_zlib_b64": "eJw="}},
            "64-char hex digest",
        ),
        (
            {".editorconfig": {"sha256": "a" * 64, "content_zlib_b64": "!!!not-base64!!!"}},
            "corrupt",
        ),
        (
            {
                ".editorconfig": {
                    "sha256": "a" * 64,
                    "content_zlib_b64": "eJzzSM3JyVcIzy/KSQEAGAsEHQ==",
                }
            },
            "does not match baseline content",
        ),
    ]
    for index, (files_payload, pattern) in enumerate(bad_cases):
        bad_dir = tmp_path / f"bad_{index}"
        bad_dir.mkdir()
        payload = {**_valid_payload(), "schema_version": 2, "files": files_payload}
        (bad_dir / METADATA_FILE).write_text(json.dumps(payload), encoding="utf-8")
        with pytest.raises(MetadataError, match=pattern):
            load_metadata(bad_dir)
