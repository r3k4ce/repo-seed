"""Scaffold metadata persisted in ``.reposeed.json``."""

import base64
import binascii
import errno
import hashlib
import json
import os
import re
import stat
import zlib
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import cast

from reposeed import __version__
from reposeed.cli import DEFAULT_VERSION_FORMAT, TYPE_MODES, VERSION_FORMATS, Options
from reposeed.profiles import PROFILES, Profile, include_file, uses_docker, uses_playwright
from reposeed.render import normalize_lf, read_template, render, write_file
from reposeed.versions import VersionsError

METADATA_FILE = ".reposeed.json"
SCHEMA_VERSION = 2
SUPPORTED_SCHEMA_VERSIONS = (1, 2)

_PIN_TOKEN = re.compile(r"__PIN_([A-Z][A-Z0-9_]*)__")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


class MetadataError(ValueError):
    """Raised when ``.reposeed.json`` is missing, unreadable, or invalid."""


class UnsafePathError(OSError):
    """Raised when a repository path traverses a symlink or escapes the root."""


def _validate_contained_path(root_real: Path, rel_path: str | Path) -> Path | None:
    """Validate ``rel_path`` under ``root_real``, rejecting symlinks and escapes.

    Returns the resolved regular file path, or ``None`` if the target does not exist
    or is not a regular file.
    """
    rel = Path(rel_path)
    if rel.is_absolute() or not rel.parts or ".." in rel.parts:
        raise UnsafePathError(f"Refusing to read path outside repository root: {rel_path}")

    current = root_real
    for part in rel.parts:
        current = current / part
        if current.is_symlink():
            raise UnsafePathError(f"Refusing to follow symlink '{rel_path}'.")

    if not current.is_file():
        return None

    try:
        resolved = current.resolve(strict=True)
    except FileNotFoundError:
        return None

    if not resolved.is_relative_to(root_real):
        raise UnsafePathError(f"Refusing to read path outside repository root: {rel_path}")
    return resolved


def read_contained_bytes(root_real: Path, rel_path: str | Path) -> bytes | None:
    """Read raw bytes of ``rel_path`` under ``root_real`` without following symlinks.

    Returns ``None`` if the path does not exist or is not a regular file.
    Raises ``UnsafePathError`` if any relative path component is a symlink or if
    the resolved path escapes ``root_real``.
    """
    resolved = _validate_contained_path(root_real, rel_path)
    if resolved is None:
        return None

    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(resolved, flags)
    except OSError as error:
        if error.errno == errno.ELOOP:
            raise UnsafePathError(f"Refusing to follow symlink '{rel_path}'.") from error
        raise

    try:
        is_reg = stat.S_ISREG(os.fstat(fd).st_mode)
    except OSError:
        os.close(fd)
        raise

    if not is_reg:
        os.close(fd)
        return None

    with os.fdopen(fd, "rb") as handle:
        return handle.read()


@dataclass(frozen=True)
class FileBaseline:
    """Stored baseline snapshot for a managed write-mode template file."""

    sha256: str
    content_zlib_b64: str


def normalize_write_text(text: str) -> str:
    """Normalize write-mode text to LF endings with a single trailing newline."""
    return normalize_lf(text).rstrip("\n") + "\n"


def sha256_text(text: str) -> str:
    """Return the hex SHA-256 digest of ``text`` encoded as UTF-8."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def encode_baseline(text: str) -> FileBaseline:
    """Encode normalized LF text into a ``FileBaseline`` with SHA-256 and zlib+base64."""
    normalized = normalize_write_text(text)
    raw = normalized.encode("utf-8")
    compressed = zlib.compress(raw, level=9)
    return FileBaseline(
        sha256=hashlib.sha256(raw).hexdigest(),
        content_zlib_b64=base64.b64encode(compressed).decode("ascii"),
    )


def decode_baseline(baseline: FileBaseline, *, label: str = "baseline") -> str:
    """Decode and verify a ``FileBaseline``, raising ``MetadataError`` if corrupt."""
    try:
        compressed = base64.b64decode(baseline.content_zlib_b64.encode("ascii"), validate=True)
        raw = zlib.decompress(compressed)
        text = raw.decode("utf-8")
    except (ValueError, binascii.Error, zlib.error, UnicodeDecodeError) as error:
        raise MetadataError(f"{METADATA_FILE}: corrupt {label} baseline data: {error}") from error
    if hashlib.sha256(raw).hexdigest() != baseline.sha256:
        raise MetadataError(f"{METADATA_FILE}: {label} sha256 does not match baseline content.")
    return text


def _empty_baselines() -> dict[str, FileBaseline]:
    return {}


@dataclass(frozen=True)
class Metadata:
    """Parsed contents of a repository's ``.reposeed.json`` file."""

    schema_version: int
    reposeed_version: str
    profile: str
    options: Options
    versions: dict[str, str]
    files: dict[str, FileBaseline] = field(default_factory=_empty_baselines)


def profile_file_baselines(
    profile: Profile,
    options: Options,
    versions: Mapping[str, str],
    *,
    context: Mapping[str, str] | None = None,
) -> dict[str, FileBaseline]:
    """Compute baseline snapshots for all active managed write-mode files."""
    if context is None:
        from reposeed.create import build_context

        context = build_context(profile, options, versions)
    playwright_enabled = uses_playwright(profile, options.playwright)
    docker_enabled = uses_docker(profile, options.docker)
    baselines: dict[str, FileBaseline] = {}
    for spec in profile.files:
        if spec.mode != "write" or spec.ownership != "managed":
            continue
        if not include_file(
            spec,
            no_github_actions=options.no_github_actions,
            playwright=playwright_enabled,
            docker=docker_enabled,
        ):
            continue
        rel_path = render(spec.dest, context, source=spec.dest)
        rendered = render(read_template(spec.template), context, source=spec.template)
        baselines[rel_path] = encode_baseline(rendered)
    return dict(sorted(baselines.items()))


def profile_versions(
    profile: Profile, options: Options, versions: Mapping[str, str]
) -> dict[str, str]:
    """Return the subset of ``versions.env`` pins applied to ``profile``."""
    keys: set[str] = {"UV_MIN"}
    if profile.needs_node:
        keys.add("NODE_MIN")
    playwright_enabled = uses_playwright(profile, options.playwright)
    docker_enabled = uses_docker(profile, options.docker)
    if playwright_enabled:
        keys.add("NPM_PLAYWRIGHT_TEST")
    for add in profile.uv_adds:
        keys.update(add.pins)
    for spec in profile.files:
        if not include_file(
            spec,
            no_github_actions=options.no_github_actions,
            playwright=playwright_enabled,
            docker=docker_enabled,
        ):
            continue
        for text in (read_template(spec.template), spec.dest):
            keys.update(_PIN_TOKEN.findall(text))

    applied: dict[str, str] = {}
    for key in sorted(keys):
        if key not in versions:
            raise VersionsError(f"versions.env is missing {key}.")
        applied[key] = versions[key]
    return applied


def build_metadata(
    profile: Profile,
    options: Options,
    versions: Mapping[str, str],
    *,
    context: Mapping[str, str] | None = None,
) -> Metadata:
    """Construct the metadata object for a scaffolded repository."""
    applied_versions = profile_versions(profile, options, versions)
    resolved_files = profile_file_baselines(profile, options, versions, context=context)
    return Metadata(
        schema_version=SCHEMA_VERSION,
        reposeed_version=__version__,
        profile=profile.name,
        options=options,
        versions=applied_versions,
        files=resolved_files,
    )


def format_metadata(metadata: Metadata) -> str:
    """Serialize ``metadata`` deterministically with sorted keys and 2-space indent."""
    options_payload: dict[str, object] = {
        "name": metadata.options.name,
        "python": metadata.options.python,
        "type_mode": metadata.options.type_mode,
        "no_git": metadata.options.no_git,
        "no_install_hooks": metadata.options.no_install_hooks,
        "no_github_actions": metadata.options.no_github_actions,
        "version_format": metadata.options.version_format,
    }
    if metadata.options.playwright is not None:
        options_payload["playwright"] = metadata.options.playwright
    if metadata.options.docker is not None:
        options_payload["docker"] = metadata.options.docker
    payload: dict[str, object] = {
        "schema_version": metadata.schema_version,
        "reposeed_version": metadata.reposeed_version,
        "profile": metadata.profile,
        "options": options_payload,
        "versions": dict(sorted(metadata.versions.items())),
    }
    if metadata.schema_version >= 2:
        payload["files"] = {
            rel_path: {
                "sha256": baseline.sha256,
                "content_zlib_b64": baseline.content_zlib_b64,
            }
            for rel_path, baseline in sorted(metadata.files.items())
        }
    return json.dumps(payload, indent=2, sort_keys=True)


def write_metadata(
    root: Path,
    profile: Profile,
    options: Options,
    versions: Mapping[str, str],
    *,
    context: Mapping[str, str] | None = None,
) -> None:
    """Write ``.reposeed.json`` at ``root`` using normalized UTF-8 LF output."""
    metadata = build_metadata(profile, options, versions, context=context)
    write_file(root / METADATA_FILE, format_metadata(metadata), root=root)


def _require_str(mapping: Mapping[str, object], key: str, *, non_empty: bool = True) -> str:
    value = mapping.get(key)
    if not isinstance(value, str) or (non_empty and not value.strip()):
        raise MetadataError(f"{METADATA_FILE}: '{key}' must be a non-empty string.")
    return value


def _require_bool(mapping: Mapping[str, object], key: str) -> bool:
    value = mapping.get(key)
    if not isinstance(value, bool):
        raise MetadataError(f"{METADATA_FILE}: '{key}' must be a boolean.")
    return value


def _require_mapping(value: object, label: str) -> dict[str, object]:
    if not isinstance(value, dict):
        raise MetadataError(f"{METADATA_FILE}: {label} must be a JSON object.")
    raw = cast(dict[object, object], value)
    result: dict[str, object] = {}
    for key, item in raw.items():
        if not isinstance(key, str):
            raise MetadataError(f"{METADATA_FILE}: {label} keys must be strings.")
        result[key] = item
    return result


def _read_metadata_dict(root: Path) -> dict[str, object]:
    if not root.exists():
        raise MetadataError(f"Directory does not exist: {root}")
    if not root.is_dir():
        raise MetadataError(f"Not a directory: {root}")

    try:
        root_real = root.resolve(strict=True)
        raw_bytes = read_contained_bytes(root_real, METADATA_FILE)
    except UnsafePathError as error:
        raise MetadataError(str(error)) from error
    except OSError as error:
        raise MetadataError(f"Could not read {METADATA_FILE}: {error}") from error

    if raw_bytes is None:
        raise MetadataError(
            f"Missing {METADATA_FILE} in {root}. "
            "Run this command inside a RepoSeed-generated repository."
        )

    try:
        raw_text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as error:
        raise MetadataError(f"Could not read {METADATA_FILE}: {error}") from error

    try:
        parsed: object = json.loads(raw_text)
    except json.JSONDecodeError as error:
        raise MetadataError(f"Invalid JSON in {METADATA_FILE}: {error.msg}") from error

    return _require_mapping(parsed, "root")


def _parse_versions(raw: object) -> dict[str, str]:
    raw_versions = _require_mapping(raw, "'versions'")
    versions: dict[str, str] = {}
    for key, value in raw_versions.items():
        if not isinstance(value, str) or not value:
            raise MetadataError(f"{METADATA_FILE}: versions['{key}'] must be a non-empty string.")
        versions[key] = value
    return versions


def _optional_bool(mapping: Mapping[str, object], key: str) -> bool | None:
    if key not in mapping:
        return None
    return _require_bool(mapping, key)


def _parse_files(raw: object) -> dict[str, FileBaseline]:
    raw_files = _require_mapping(raw, "'files'")
    files: dict[str, FileBaseline] = {}
    for rel_path, entry in raw_files.items():
        if not rel_path.strip():
            raise MetadataError(f"{METADATA_FILE}: 'files' keys must be non-empty paths.")
        entry_map = _require_mapping(entry, f"files['{rel_path}']")
        sha256 = _require_str(entry_map, "sha256")
        if not _SHA256_RE.match(sha256):
            raise MetadataError(
                f"{METADATA_FILE}: files['{rel_path}'].sha256 must be a 64-char hex digest."
            )
        content_b64 = _require_str(entry_map, "content_zlib_b64")
        baseline = FileBaseline(sha256=sha256, content_zlib_b64=content_b64)
        decode_baseline(baseline, label=f"files['{rel_path}']")
        files[rel_path] = baseline
    return files


def _parse_options(raw: object, profile_name: str) -> Options:
    raw_options = _require_mapping(raw, "'options'")
    type_mode = _require_str(raw_options, "type_mode")
    if type_mode not in TYPE_MODES:
        known_modes = ", ".join(TYPE_MODES)
        raise MetadataError(
            f"{METADATA_FILE}: invalid options.type_mode '{type_mode}' "
            f"(expected one of: {known_modes})."
        )

    playwright = _optional_bool(raw_options, "playwright")
    docker = _optional_bool(raw_options, "docker")
    version_format = DEFAULT_VERSION_FORMAT
    if "version_format" in raw_options:
        version_format = _require_str(raw_options, "version_format")
        if version_format not in VERSION_FORMATS:
            known_formats = ", ".join(VERSION_FORMATS)
            raise MetadataError(
                f"{METADATA_FILE}: invalid options.version_format '{version_format}' "
                f"(expected one of: {known_formats})."
            )
    return Options(
        name=_require_str(raw_options, "name"),
        python=_require_str(raw_options, "python"),
        type_mode=type_mode,
        profile=profile_name,
        no_git=_require_bool(raw_options, "no_git"),
        no_install_hooks=_require_bool(raw_options, "no_install_hooks"),
        no_github_actions=_require_bool(raw_options, "no_github_actions"),
        playwright=playwright,
        version_format=version_format,
        docker=docker,
    )


def load_metadata(root: Path) -> Metadata:
    """Read and validate ``.reposeed.json`` inside ``root``."""
    data = _read_metadata_dict(root)

    schema_version = data.get("schema_version")
    if isinstance(schema_version, bool) or not isinstance(schema_version, int):
        raise MetadataError(f"{METADATA_FILE}: 'schema_version' must be an integer.")
    if schema_version not in SUPPORTED_SCHEMA_VERSIONS:
        supported = ", ".join(str(v) for v in SUPPORTED_SCHEMA_VERSIONS)
        raise MetadataError(
            f"{METADATA_FILE}: unsupported schema_version {schema_version} "
            f"(expected one of: {supported})."
        )

    reposeed_version = _require_str(data, "reposeed_version")
    profile_name = _require_str(data, "profile")
    if profile_name not in PROFILES:
        known = ", ".join(PROFILES)
        raise MetadataError(
            f"{METADATA_FILE}: unknown profile '{profile_name}' (expected one of: {known})."
        )

    options = _parse_options(data.get("options"), profile_name)
    files = _parse_files(data.get("files")) if schema_version >= 2 else {}

    return Metadata(
        schema_version=schema_version,
        reposeed_version=reposeed_version,
        profile=profile_name,
        options=options,
        versions=_parse_versions(data.get("versions")),
        files=files,
    )
