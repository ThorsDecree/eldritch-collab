from __future__ import annotations

import json
import re
from importlib.resources import files
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any
from urllib.parse import urlsplit


CATALOG_SCHEMA_VERSION = "vestigia.suite-catalog.v0.1"
CATALOG_RESOURCE = "suite-catalog.v0.1.json"
_ID = re.compile(r"^[a-z0-9][a-z0-9._-]{0,62}$")
_COMMIT = re.compile(r"^[a-fA-F0-9]{40,64}$")
_PYTHON = re.compile(r"^3\.\d+$")
_VERSION = re.compile(r"^[0-9]+(?:\.[0-9]+)*(?:(?:a|b|rc)[0-9]+)?(?:\.dev[0-9]+)?(?:\+[A-Za-z0-9.]+)?$")
_PLATFORMS = {"windows", "linux", "macos"}


class CatalogValidationError(ValueError):
    """One or more suite-catalog contract violations."""

    def __init__(self, errors: list[str]) -> None:
        self.errors = tuple(errors)
        super().__init__("Catalog validation failed:\n" + "\n".join(f"- {item}" for item in errors))


def _record(value: Any, location: str, required: set[str], optional: set[str], errors: list[str]) -> dict[str, Any] | None:
    if not isinstance(value, dict):
        errors.append(f"{location} must be an object")
        return None
    missing = sorted(required - value.keys())
    unknown = sorted(value.keys() - required - optional)
    if missing:
        errors.append(f"{location} is missing: {', '.join(missing)}")
    if unknown:
        errors.append(f"{location} has unsupported fields: {', '.join(str(key) for key in unknown)}")
    return value


def _nonempty(value: Any, location: str, errors: list[str]) -> str | None:
    if not isinstance(value, str) or not value.strip():
        errors.append(f"{location} must be a non-empty string")
        return None
    return value


def _identifier(value: Any, location: str, errors: list[str]) -> str | None:
    result = _nonempty(value, location, errors)
    if result is not None and not _ID.fullmatch(result):
        errors.append(f"{location} must match {_ID.pattern}")
        return None
    return result


def _relative_path(value: Any, location: str, errors: list[str]) -> str | None:
    result = _nonempty(value, location, errors)
    if result is None:
        return None
    if (
        "\\" in result
        or result.startswith("/")
        or PurePosixPath(result).is_absolute()
        or PureWindowsPath(result).drive
        or PureWindowsPath(result).root
        or ":" in result
        or any(part in {"", ".", ".."} for part in result.split("/"))
    ):
        errors.append(f"{location} must be a normalized relative path using forward slashes")
        return None
    return result


def _source(value: Any, location: str, errors: list[str]) -> dict[str, Any] | None:
    if not isinstance(value, dict):
        errors.append(f"{location} must be an object")
        return None
    kind = value.get("kind")
    if kind == "git-commit":
        record = _record(value, location, {"kind", "repository", "commit"}, set(), errors)
        if record is None:
            return None
        repository = _nonempty(record.get("repository"), f"{location}.repository", errors)
        commit = _nonempty(record.get("commit"), f"{location}.commit", errors)
        if repository is not None:
            try:
                parsed = urlsplit(repository)
            except ValueError:
                parsed = None
            if (
                parsed is None
                or parsed.scheme != "https"
                or not parsed.netloc
                or parsed.username is not None
                or parsed.password is not None
                or parsed.query
                or parsed.fragment
            ):
                errors.append(f"{location}.repository must be a credential-free HTTPS URL without query or fragment")
        if commit is not None and not _COMMIT.fullmatch(commit):
            errors.append(f"{location}.commit must be a full 40-64 character hexadecimal commit")
    elif kind == "release":
        record = _record(value, location, {"kind", "url", "sha256"}, set(), errors)
        if record is None:
            return None
        url = _nonempty(record.get("url"), f"{location}.url", errors)
        digest = _nonempty(record.get("sha256"), f"{location}.sha256", errors)
        if url is not None:
            try:
                parsed = urlsplit(url)
            except ValueError:
                parsed = None
            if parsed is None or parsed.scheme != "https" or not parsed.netloc or parsed.username is not None or parsed.password is not None:
                errors.append(f"{location}.url must be a credential-free HTTPS URL")
        if digest is not None and not re.fullmatch(r"[a-fA-F0-9]{64}", digest):
            errors.append(f"{location}.sha256 must be 64 hexadecimal characters")
    else:
        errors.append(f"{location}.kind must be 'git-commit' or 'release'")
    return value


def validate_catalog(data: Any) -> dict[str, Any]:
    """Validate a local suite catalog and return a non-sensitive summary."""
    errors: list[str] = []
    root = _record(data, "catalog", {"schema_version", "catalog_id", "suites"}, set(), errors)
    if root is None:
        raise CatalogValidationError(errors)
    if root.get("schema_version") != CATALOG_SCHEMA_VERSION:
        errors.append(f"catalog.schema_version must be '{CATALOG_SCHEMA_VERSION}'")
    catalog_id = _identifier(root.get("catalog_id"), "catalog.catalog_id", errors)

    suites_raw = root.get("suites")
    if not isinstance(suites_raw, list):
        errors.append("catalog.suites must be an array")
        suites_raw = []
    elif not suites_raw:
        errors.append("catalog.suites must contain at least one suite")
    suite_ids: set[str] = set()
    suite_summaries: list[dict[str, Any]] = []
    for suite_index, raw_suite in enumerate(suites_raw):
        loc = f"catalog.suites[{suite_index}]"
        suite = _record(
            raw_suite,
            loc,
            {
                "id", "channel", "label", "components", "environments",
                "tested_matrix", "evidence", "estimated_install_bytes",
            },
            set(),
            errors,
        )
        if suite is None:
            continue
        suite_id = _identifier(suite.get("id"), f"{loc}.id", errors)
        if suite_id is not None:
            if suite_id in suite_ids:
                errors.append(f"{loc}.id duplicates catalog suite id '{suite_id}'")
            suite_ids.add(suite_id)
        channel = suite.get("channel")
        if not isinstance(channel, str) or channel not in {"stable", "preview", "development"}:
            errors.append(f"{loc}.channel must be stable, preview, or development")
        label = _nonempty(suite.get("label"), f"{loc}.label", errors)

        components_raw = suite.get("components")
        if not isinstance(components_raw, list):
            errors.append(f"{loc}.components must be an array")
            components_raw = []
        component_ids: set[str] = set()
        component_kinds: dict[str, str] = {}
        component_versions: list[dict[str, str]] = []
        component_rows: list[tuple[dict[str, Any], str | None]] = []
        for component_index, raw_component in enumerate(components_raw):
            component_loc = f"{loc}.components[{component_index}]"
            component = _record(
                raw_component,
                component_loc,
                {"id", "kind", "version", "source", "project_path", "install_path", "environment_ids", "extras", "install_method"},
                set(),
                errors,
            )
            if component is None:
                continue
            component_id = _identifier(component.get("id"), f"{component_loc}.id", errors)
            if component_id is not None:
                if component_id in component_ids:
                    errors.append(f"{component_loc}.id duplicates component id '{component_id}'")
                component_ids.add(component_id)
            kind = component.get("kind")
            if not isinstance(kind, str) or kind not in {"runtime", "mcp-server", "module"}:
                errors.append(f"{component_loc}.kind must be runtime, mcp-server, or module")
            elif component_id is not None:
                component_kinds[component_id] = kind
            version = _nonempty(component.get("version"), f"{component_loc}.version", errors)
            if version is not None and not _VERSION.fullmatch(version):
                errors.append(f"{component_loc}.version must be a supported numeric development or release version")
            _source(component.get("source"), f"{component_loc}.source", errors)
            _relative_path(component.get("project_path"), f"{component_loc}.project_path", errors)
            _relative_path(component.get("install_path"), f"{component_loc}.install_path", errors)
            environment_ids = component.get("environment_ids")
            if not isinstance(environment_ids, list) or not environment_ids:
                errors.append(f"{component_loc}.environment_ids must be a non-empty array")
                environment_ids = []
            seen_envs: set[str] = set()
            for env_index, env_id in enumerate(environment_ids):
                validated_env_id = _identifier(env_id, f"{component_loc}.environment_ids[{env_index}]", errors)
                if validated_env_id is not None:
                    if validated_env_id in seen_envs:
                        errors.append(f"{component_loc}.environment_ids contains a duplicate")
                    seen_envs.add(validated_env_id)
            if component.get("install_method") != "python-package":
                errors.append(f"{component_loc}.install_method must be 'python-package'")
            extras = component.get("extras")
            if not isinstance(extras, list) or any(
                not isinstance(item, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", item)
                for item in extras
            ):
                errors.append(f"{component_loc}.extras must be an array of non-empty strings")
            if component_id is not None and version is not None:
                component_versions.append({"id": component_id, "version": version})
            component_rows.append((component, component_id))

        required_kinds = {"runtime", "mcp-server"}
        if not required_kinds.issubset(set(component_kinds.values())):
            errors.append(f"{loc}.components must include Runtime and MCP Server")

        environments_raw = suite.get("environments")
        if not isinstance(environments_raw, list):
            errors.append(f"{loc}.environments must be an array")
            environments_raw = []
        environment_ids_seen: set[str] = set()
        environment_members: dict[str, set[str]] = {}
        for env_index, raw_environment in enumerate(environments_raw):
            env_loc = f"{loc}.environments[{env_index}]"
            environment = _record(raw_environment, env_loc, {"id", "path", "component_ids"}, set(), errors)
            if environment is None:
                continue
            env_id = _identifier(environment.get("id"), f"{env_loc}.id", errors)
            if env_id is not None:
                if env_id in environment_ids_seen:
                    errors.append(f"{env_loc}.id duplicates environment id '{env_id}'")
                environment_ids_seen.add(env_id)
            _relative_path(environment.get("path"), f"{env_loc}.path", errors)
            refs = environment.get("component_ids")
            if not isinstance(refs, list) or not refs:
                errors.append(f"{env_loc}.component_ids must be a non-empty array")
                continue
            seen_components: set[str] = set()
            for ref_index, raw_ref in enumerate(refs):
                component_ref = _identifier(raw_ref, f"{env_loc}.component_ids[{ref_index}]", errors)
                if component_ref is not None:
                    if component_ref in seen_components:
                        errors.append(f"{env_loc}.component_ids contains a duplicate")
                    seen_components.add(component_ref)
                    if component_ref not in component_ids:
                        errors.append(f"{env_loc}.component_ids references unknown component '{component_ref}'")
            if env_id is not None:
                environment_members[env_id] = seen_components
        for component, component_id in component_rows:
            component_envs = component.get("environment_ids")
            if not isinstance(component_envs, list):
                continue
            for env_id in component_envs:
                component_loc = f"{loc}.components[{component.get('id', '?')}].environment_ids"
                if isinstance(env_id, str) and env_id not in environment_ids_seen:
                    errors.append(f"{component_loc} references unknown environment '{env_id}'")
                elif (
                    isinstance(env_id, str)
                    and component_id is not None
                    and component_id not in environment_members.get(env_id, set())
                ):
                    errors.append(f"{component_loc} does not match the environment's component_ids for '{env_id}'")

        matrix = suite.get("tested_matrix")
        if not isinstance(matrix, list) or not matrix:
            errors.append(f"{loc}.tested_matrix must be a non-empty array")
            matrix = []
        seen_matrix: set[tuple[str, str]] = set()
        for matrix_index, raw_target in enumerate(matrix):
            target_loc = f"{loc}.tested_matrix[{matrix_index}]"
            target = _record(raw_target, target_loc, {"platform", "python"}, set(), errors)
            if target is None:
                continue
            target_platform = target.get("platform")
            target_python = target.get("python")
            if not isinstance(target_platform, str) or target_platform not in _PLATFORMS:
                errors.append(f"{target_loc}.platform must be one of {', '.join(sorted(_PLATFORMS))}")
            if not isinstance(target_python, str) or not _PYTHON.fullmatch(target_python):
                errors.append(f"{target_loc}.python must use a major.minor version such as 3.11")
            if isinstance(target_platform, str) and isinstance(target_python, str) and _PYTHON.fullmatch(target_python):
                pair = (target_platform, target_python)
                if pair in seen_matrix:
                    errors.append(f"{target_loc} duplicates a tested platform/Python pair")
                seen_matrix.add(pair)

        evidence = _record(
            suite.get("evidence"),
            f"{loc}.evidence",
            {"kind", "pull_request", "run_id", "tested_commit", "summary"},
            set(),
            errors,
        )
        if evidence is not None:
            if evidence.get("kind") != "github-actions":
                errors.append(f"{loc}.evidence.kind must be 'github-actions'")
            if (
                not isinstance(evidence.get("pull_request"), int)
                or isinstance(evidence.get("pull_request"), bool)
                or evidence.get("pull_request", 0) <= 0
            ):
                errors.append(f"{loc}.evidence.pull_request must be a positive integer")
            if (
                not isinstance(evidence.get("run_id"), int)
                or isinstance(evidence.get("run_id"), bool)
                or evidence.get("run_id", 0) <= 0
            ):
                errors.append(f"{loc}.evidence.run_id must be a positive integer")
            tested_commit = evidence.get("tested_commit")
            if tested_commit is not None and (
                not isinstance(tested_commit, str) or not _COMMIT.fullmatch(tested_commit)
            ):
                errors.append(f"{loc}.evidence.tested_commit must be a full commit SHA when present")
            _nonempty(evidence.get("summary"), f"{loc}.evidence.summary", errors)
            git_sources = [
                component.get("source", {})
                for component, _component_id in component_rows
                if isinstance(component.get("source"), dict)
                and component["source"].get("kind") == "git-commit"
            ]
            if git_sources and tested_commit is None:
                errors.append(f"{loc}.evidence.tested_commit is required for Git-pinned component sources")
            if isinstance(tested_commit, str) and any(
                source.get("commit") != tested_commit for source in git_sources
            ):
                errors.append(f"{loc}.evidence.tested_commit must match every Git-pinned component source")

        size = suite.get("estimated_install_bytes")
        if size is not None and (not isinstance(size, int) or isinstance(size, bool) or size <= 0):
            errors.append(f"{loc}.estimated_install_bytes must be a positive integer or null")

        suite_summaries.append({
            "id": suite_id,
            "channel": channel,
            "label": label,
            "components": component_versions,
            "tested_matrix": matrix,
            "estimated_install_bytes": size,
        })

    if errors:
        raise CatalogValidationError(errors)
    return {
        "valid": True,
        "schema_version": CATALOG_SCHEMA_VERSION,
        "catalog_id": catalog_id,
        "suite_count": len(suite_summaries),
        "suites": suite_summaries,
    }


def load_catalog(path: str | Path | None = None) -> tuple[dict[str, Any], str]:
    """Load and validate a local catalog, or the bundled catalog when no path is supplied."""
    if path is None:
        origin = f"bundled:{CATALOG_RESOURCE}"
        raw = files("vestigia_manager.catalogs").joinpath(CATALOG_RESOURCE).read_text(encoding="utf-8")
    else:
        catalog_path = Path(path).expanduser().resolve()
        origin = str(catalog_path)
        raw = catalog_path.read_text(encoding="utf-8-sig")
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise CatalogValidationError([f"catalog JSON is invalid at line {exc.lineno}, column {exc.colno}"]) from exc
    validate_catalog(data)
    return data, origin


def resolve_suite(catalog: dict[str, Any], suite_id: str) -> dict[str, Any]:
    """Return one validated suite by ID."""
    for suite in catalog["suites"]:
        if suite["id"] == suite_id:
            return suite
    choices = ", ".join(sorted(suite["id"] for suite in catalog["suites"])) or "none"
    raise CatalogValidationError([f"unknown suite '{suite_id}'; available suites: {choices}"])


def platform_id(system: str) -> str:
    return {"Windows": "windows", "Linux": "linux", "Darwin": "macos"}.get(system, system.casefold())


def catalog_report(catalog: dict[str, Any], origin: str) -> dict[str, Any]:
    summary = validate_catalog(catalog)
    return {**summary, "origin": origin, "writes_files": False}
