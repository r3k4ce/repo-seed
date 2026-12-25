import re
from pathlib import Path

import pytest

from reposeed.create import SCRIPT_RUNNER_TEMPLATE
from reposeed.profiles import PROFILES, docker_context, playwright_context
from reposeed.render import (
    TemplateError,
    UnsafePathError,
    append_file,
    normalize_lf,
    read_template,
    render,
    write_file,
)
from reposeed.versions import bundled_versions

TEMPLATES = Path(__file__).resolve().parent.parent / "src" / "reposeed" / "templates"


def test_render_replaces_known_tokens() -> None:
    assert render("a __PROJECT_NAME__ b", {"PROJECT_NAME": "x"}, source="t") == "a x b"


def test_render_leaves_dunders_and_github_expressions() -> None:
    text = "__init__ __name__ __file__ ${{ secrets.X }}"
    assert render(text, {}, source="t") == text


@pytest.mark.parametrize(
    "text",
    [
        "from __NOT_A_KEY___x import y",
        "__FOO__BAR__",
        "__FOO___x",
    ],
)
def test_render_rejects_tokens_glued_to_more_text(text: str) -> None:
    # A known key followed by more token text must not render to silent residue.
    with pytest.raises(TemplateError):
        render(text, {"FOO": "f"}, source="t")


def _full_context() -> dict[str, str]:
    context = {
        "PROFILE": "web",
        "PROJECT_NAME": "demo-app",
        "PACKAGE_NAME": "demo_app",
        "BACKEND_PACKAGE_NAME": "demo_app_backend",
        "PYTHON_VERSION": "3.12",
        "RUFF_TARGET": "py312",
        "TYPE_MODE": "strict",
        "INITIAL_VERSION": "0.0.0",
        "NPM_INITIAL_VERSION": "0.0.0",
        "SCRIPT_RUNNER": normalize_lf(read_template(SCRIPT_RUNNER_TEMPLATE)).rstrip("\n"),
    }
    versions = bundled_versions()
    context.update({f"PIN_{key}": value for key, value in versions.items()})
    for profile in PROFILES.values():
        context.update(profile.template_context)
    context.update(playwright_context(PROFILES["web"], enabled=True, versions=versions))
    context.update(docker_context(PROFILES["web"], enabled=True, python="3.12", project="demo-app"))
    return context


@pytest.mark.parametrize(
    ("template", "slot_key"),
    [
        ("base/ci.yml", "CI_EXTRA_STEPS"),
        ("base/gitattributes", "GITATTRIBUTES_EXTRA_LF"),
        ("web/README.md", "README_EXTRA_SETUP"),
        ("web/tsconfig.app.json", "TSCONFIG_JSX_OPTION"),
        ("web/ci.yml", "CI_FRONTEND_TEST_STEPS"),
        ("scripts/base/check.py", "SCRIPT_RUNNER"),
        ("scripts/base/fix.py", "SCRIPT_RUNNER"),
        ("scripts/web/check.py", "SCRIPT_RUNNER"),
        ("scripts/web/fix.py", "SCRIPT_RUNNER"),
        ("scripts/game/check.py", "SCRIPT_RUNNER"),
        ("scripts/game/fix.py", "SCRIPT_RUNNER"),
    ],
)
def test_render_missing_profile_slot_raises(template: str, slot_key: str) -> None:
    context = _full_context()
    del context[slot_key]
    with pytest.raises(TemplateError) as info:
        render(read_template(template), context, source=template)
    assert f"__{slot_key}__" in str(info.value)


@pytest.mark.parametrize(
    "name",
    sorted(
        path.relative_to(TEMPLATES).as_posix() for path in TEMPLATES.rglob("*") if path.is_file()
    ),
)
def test_every_template_renders_with_the_full_context(name: str) -> None:
    rendered = render(read_template(name), _full_context(), source=name)
    assert re.search(r"__[A-Z][A-Z0-9_]*__", rendered) is None


def test_render_unknown_token_raises() -> None:
    with pytest.raises(TemplateError) as info:
        render("x __NOT_A_KEY__ y", {"PROJECT_NAME": "x"}, source="t")
    assert "t" in str(info.value)
    assert "__NOT_A_KEY__" in str(info.value)


def test_render_does_not_rescan_substituted_values() -> None:
    assert render("__A__", {"A": "__B__", "B": "no"}, source="t") == "__B__"


def test_read_template() -> None:
    expected = (TEMPLATES / "scripts" / "base" / "check.py").read_text(encoding="utf-8")
    assert read_template("scripts/base/check.py") == expected
    assert expected


def test_write_file_normalizes_and_creates_parents(tmp_path: Path) -> None:
    target = tmp_path / "a" / "b" / "f.txt"
    write_file(target, "a\r\nb\n\n\n")
    assert target.read_bytes() == b"a\nb\n"


def test_write_file_cr_only_and_no_bom(tmp_path: Path) -> None:
    target = tmp_path / "f.txt"
    write_file(target, "é\rx")
    assert target.read_bytes() == "é\nx\n".encode()


@pytest.mark.parametrize(
    ("existing", "appended", "expected"),
    [
        ("a\n", "\nb", "a\nb\n"),
        ("a", "b", "a\nb\n"),
        ("  \n", "b", "b\n"),
        ("", "b", "b\n"),
        ("a\r\nb\r\n", "c", "a\nb\nc\n"),
        # Bash `$(<file)` strips every trailing newline of the existing text.
        ("a\n\n", "b\n", "a\nb\n"),
        ("a\n\n\n", "\n\nb\n\n", "a\nb\n"),
    ],
)
def test_append_file_matches_add_text_file(
    tmp_path: Path, existing: str, appended: str, expected: str
) -> None:
    target = tmp_path / "f.txt"
    target.write_bytes(existing.encode())
    append_file(target, appended)
    assert target.read_bytes() == expected.encode()


def test_append_file_missing_file_behaves_like_write(tmp_path: Path) -> None:
    target = tmp_path / "x" / "f.txt"
    append_file(target, "\n\nb\r\n\n")
    assert target.read_bytes() == b"b\n"


def _symlink_or_skip(link: Path, target: Path, *, target_is_directory: bool = False) -> None:
    try:
        link.symlink_to(target, target_is_directory=target_is_directory)
    except OSError:
        pytest.skip("symlinks are not supported in this environment")


def test_write_file_rejects_file_symlink(tmp_path: Path) -> None:
    outside = tmp_path / "outside.txt"
    outside.write_text("canary\n", encoding="utf-8")
    root = tmp_path / "repo"
    root.mkdir()
    link = root / ".editorconfig"
    _symlink_or_skip(link, outside)

    with pytest.raises(UnsafePathError):
        write_file(link, "overwritten\n", root=root)
    with pytest.raises(UnsafePathError):
        write_file(link, "overwritten\n")
    assert outside.read_text(encoding="utf-8") == "canary\n"


def test_write_file_rejects_broken_symlink(tmp_path: Path) -> None:
    outside = tmp_path / "missing.txt"
    root = tmp_path / "repo"
    root.mkdir()
    link = root / ".editorconfig"
    _symlink_or_skip(link, outside)

    with pytest.raises(UnsafePathError):
        write_file(link, "created\n", root=root)
    assert not outside.exists()


def test_write_file_rejects_directory_symlink(tmp_path: Path) -> None:
    outside_dir = tmp_path / "outside_scripts"
    outside_dir.mkdir()
    root = tmp_path / "repo"
    root.mkdir()
    _symlink_or_skip(root / "scripts", outside_dir, target_is_directory=True)

    with pytest.raises(UnsafePathError):
        write_file(root / "scripts" / "sub" / "check.py", "print('hi')\n", root=root)
    assert list(outside_dir.iterdir()) == []


def test_write_file_rejects_path_outside_root(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    escaped = root / ".." / "escaped.txt"

    with pytest.raises(UnsafePathError):
        write_file(escaped, "nope\n", root=root)
    assert not (tmp_path / "escaped.txt").exists()


def test_append_file_rejects_symlinks_and_escape(tmp_path: Path) -> None:
    outside = tmp_path / "outside.txt"
    outside.write_text("canary\n", encoding="utf-8")
    outside_dir = tmp_path / "outside_dir"
    outside_dir.mkdir()
    missing = tmp_path / "missing.txt"

    root = tmp_path / "repo"
    root.mkdir()
    file_link = root / ".gitignore"
    broken_link = root / "broken.txt"
    dir_link = root / "scripts"
    _symlink_or_skip(file_link, outside)
    _symlink_or_skip(broken_link, missing)
    _symlink_or_skip(dir_link, outside_dir, target_is_directory=True)

    with pytest.raises(UnsafePathError):
        append_file(file_link, "extra\n", root=root)
    with pytest.raises(UnsafePathError):
        append_file(broken_link, "extra\n", root=root)
    with pytest.raises(UnsafePathError):
        append_file(dir_link / "check.py", "extra\n", root=root)
    with pytest.raises(UnsafePathError):
        append_file(root / ".." / "escape.txt", "extra\n", root=root)

    assert outside.read_text(encoding="utf-8") == "canary\n"
    assert not missing.exists()
    assert list(outside_dir.iterdir()) == []
    assert not (tmp_path / "escape.txt").exists()


def test_write_file_allows_regular_file_under_symlinked_root_ancestor(tmp_path: Path) -> None:
    real_parent = tmp_path / "real_parent"
    real_parent.mkdir()
    link_parent = tmp_path / "link_parent"
    _symlink_or_skip(link_parent, real_parent, target_is_directory=True)

    root = link_parent / "repo"
    root.mkdir()
    target = root / "scripts" / "check.py"
    write_file(target, "print('ok')\n", root=root)
    assert target.read_text(encoding="utf-8") == "print('ok')\n"
