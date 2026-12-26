from __future__ import annotations

import json
import re
from pathlib import Path, PureWindowsPath
from typing import Any
from urllib.parse import urlsplit

from .layout import LayoutError, ManagedLayout


SCHEMA_VERSION = "vestigia.installation.v0.1"
_ID_PATTERN = re.compile(r"^[a-z0-9][a-z0-9._-]{0,62}$")
_SHA256_PATTERN = re.compile(r"^[a-fA-F0-9]{64}$")
_COMMIT_PATTERN = re.compile(r"^[a-fA-F0-9]{40,64}$")
_TOP_LEVEL = {
    "schema_version",
    "installation_id",
    "release_channel",
    "components",
    "environments",
    "homes",
    "deployments",
    "runtime_instances",
    "module_selections",
}


class ManifestValidationError(ValueError):
    """One or more manifest contract violations."""

    def __init__(self, errors: list[str]) -> None:
        self.errors = tuple(errors)
        super().__init__("Manifest validation failed:\n" + "\n".join(f"- {item}" for item in errors))


def _record(
    value: Any,
    location: str,
    required: set[str],
    optional: set[str],
    errors: list[str],
) -> dict[str, Any] | None:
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


def _string(value: Any, location: str, errors: list[str]) -> str | None:
    if not isinstance(value, str) or not value.strip():
        errors.append(f"{location} must be a non-empty string")
        return None
    return value


def _identifier(value: Any, location: str, errors: list[str]) -> str | None:
    result = _string(value, location, errors)
    if result is not None and not _ID_PATTERN.fullmatch(result):
        errors.append(f"{location} must match {_ID_PATTERN.pattern}")
        return None
    return result


def _rows(value: Any, location: str, errors: list[str]) -> list[Any]:
    if not isinstance(value, list):
        errors.append(f"{location} must be an array")
        return []
    return value


def _index(
    rows: list[Any],
    location: str,
    required: set[str],
    optional: set[str],
    errors: list[str],
) -> tuple[dict[str, dict[str, Any]], list[tuple[dict[str, Any], str | None]]]:
    indexed: dict[str, dict[str, Any]] = {}
    records: list[tuple[dict[str, Any], str | None]] = []
    for number, raw in enumerate(rows):
        item_location = f"{location}[{number}]"
        item = _record(raw, item_location, required, optional, errors)
        if item is None:
            continue
        key = _identifier(item["id"], f"{item_location}.id", errors) if "id" in item else None
        records.append((item, key))
        if key is None:
            continue
        if key in indexed:
            errors.append(f"{item_location}.id duplicates {location} id '{key}'")
        else:
            indexed[key] = item
    return indexed, records


def _string_ids(value: Any, location: str, errors: list[str]) -> list[str]:
    values = _rows(value, location, errors)
    result: list[str] = []
    seen: set[str] = set()
    for number, item in enumerate(values):
        key = _identifier(item, f"{location}[{number}]", errors)
        if key is None:
            continue
        if key in seen:
            errors.append(f"{location} contains duplicate id '{key}'")
        seen.add(key)
        result.append(key)
    return result


def _path_ref(
    value: Any,
    location: str,
    layout: ManagedLayout,
    errors: list[str],
    *,
    managed_only: bool = False,
) -> None:
    item = _record(value, location, {"kind", "path"}, set(), errors)
    if item is None:
        return
    kind = item.get("kind")
    path = _string(item.get("path"), f"{location}.path", errors)
    if kind == "managed":
        if path is not None:
            try:
                layout.resolve_managed(path)
            except LayoutError as exc:
                errors.append(f"{location}.path: {exc}")
    elif kind == "external":
        if managed_only:
            errors.append(f"{location}.kind must be 'managed'")
        if path is not None and not (
            Path(path).is_absolute() or PureWindowsPath(path).is_absolute()
        ):
            errors.append(f"{location}.path must be absolute when kind is 'external'")
    else:
        errors.append(f"{location}.kind must be 'managed' or 'external'")


def _source(value: Any, location: str, errors: list[str]) -> None:
    if not isinstance(value, dict):
        errors.append(f"{location} must be an object")
        return
    kind = value.get("kind")
    if kind == "release":
        item = _record(value, location, {"kind", "artifact_sha256"}, set(), errors)
        if item is None:
            return
        digest = _string(item.get("artifact_sha256"), f"{location}.artifact_sha256", errors)
        if digest is not None and not _SHA256_PATTERN.fullmatch(digest):
            errors.append(f"{location}.artifact_sha256 must be 64 hexadecimal characters")
    elif kind == "git-commit":
        item = _record(value, location, {"kind", "repository", "commit"}, set(), errors)
        if item is None:
            return
        repository = _string(item.get("repository"), f"{location}.repository", errors)
        commit = _string(item.get("commit"), f"{location}.commit", errors)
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
        if commit is not None and not _COMMIT_PATTERN.fullmatch(commit):
            errors.append(f"{location}.commit must be a full 40-64 character hexadecimal commit")
    else:
        errors.append(f"{location}.kind must be 'release' or 'git-commit'")


def validate_manifest(data: Any, layout: ManagedLayout) -> dict[str, Any]:
    """Validate a v0.1 manifest and return a non-sensitive summary."""
    errors: list[str] = []
    root = _record(data, "manifest", _TOP_LEVEL, set(), errors)
    if root is None:
        raise ManifestValidationError(errors)

    if root.get("schema_version") != SCHEMA_VERSION:
        errors.append(f"manifest.schema_version must be '{SCHEMA_VERSION}'")
    installation_id = (
        _identifier(root["installation_id"], "manifest.installation_id", errors)
        if "installation_id" in root
        else None
    )
    channel = root.get("release_channel")
    if not isinstance(channel, str) or channel not in {"stable", "preview", "development"}:
        errors.append("manifest.release_channel must be stable, preview, or development")

    section_names = (
        "components",
        "environments",
        "homes",
        "deployments",
        "runtime_instances",
        "module_selections",
    )
    sections = {
        name: _rows(root.get(name), f"manifest.{name}", errors)
        for name in section_names
    }
    if len(sections["components"]) < 2:
        errors.append("manifest.components must describe Runtime and MCP Server")
    if not sections["environments"]:
        errors.append("manifest.environments must include at least the Runtime environment")

    components, component_rows = _index(
        sections["components"],
        "manifest.components",
        {"id", "kind", "version", "source", "install_path"},
        {"extras"},
        errors,
    )
    component_kinds: dict[str, str] = {}
    for item, key in component_rows:
        location = f"manifest.components[{item.get('id', '?')}]"
        kind = item.get("kind")
        if not isinstance(kind, str) or kind not in {"runtime", "mcp-server", "module"}:
            errors.append(f"{location}.kind must be runtime, mcp-server, or module")
        elif key is not None:
            component_kinds[key] = kind
        _string(item.get("version"), f"{location}.version", errors)
        _source(item.get("source"), f"{location}.source", errors)
        _path_ref(item.get("install_path"), f"{location}.install_path", layout, errors, managed_only=True)
        extras = item.get("extras", [])
        if not isinstance(extras, list) or any(
            not isinstance(extra, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", extra)
            for extra in extras
        ):
            errors.append(f"{location}.extras must be an array of non-empty package extra names")
    required_kinds = {"runtime", "mcp-server"}
    if not required_kinds.issubset(set(component_kinds.values())):
        errors.append("manifest.components must include at least one Runtime and one MCP Server component")

    environments, environment_rows = _index(
        sections["environments"],
        "manifest.environments",
        {"id", "path", "component_ids"},
        set(),
        errors,
    )
    environment_components: dict[str, list[str]] = {}
    for item, key in environment_rows:
        location = f"manifest.environments[{item.get('id', '?')}]"
        _path_ref(item.get("path"), f"{location}.path", layout, errors, managed_only=True)
        component_ids = _string_ids(item.get("component_ids"), f"{location}.component_ids", errors)
        environment_components[key or ""] = component_ids
        for component_id in component_ids:
            if component_id not in components:
                errors.append(f"{location}.component_ids references unknown component '{component_id}'")
    if not any(
        {"runtime", "mcp-server"}.issubset({component_kinds.get(item) for item in ids})
        for ids in environment_components.values()
    ):
        errors.append("at least one environment must contain both the Runtime and MCP Server components")

    homes, home_rows = _index(
        sections["homes"],
        "manifest.homes",
        {"id", "path"},
        {"expected_resident_ids"},
        errors,
    )
    for item, _key in home_rows:
        location = f"manifest.homes[{item.get('id', '?')}]"
        _path_ref(item.get("path"), f"{location}.path", layout, errors)
        if "expected_resident_ids" in item:
            residents = item["expected_resident_ids"]
            if not isinstance(residents, list):
                errors.append(f"{location}.expected_resident_ids must be an array")
            else:
                seen_residents: set[str] = set()
                for number, resident in enumerate(residents):
                    resident_id = _string(resident, f"{location}.expected_resident_ids[{number}]", errors)
                    if resident_id is not None:
                        if resident_id in seen_residents:
                            errors.append(f"{location}.expected_resident_ids contains a duplicate")
                        seen_residents.add(resident_id)

    deployments, deployment_rows = _index(
        sections["deployments"],
        "manifest.deployments",
        {"id", "kind", "component_id", "environment_id", "profile_ref", "state_ref", "enabled"},
        set(),
        errors,
    )
    for item, _key in deployment_rows:
        location = f"manifest.deployments[{item.get('id', '?')}]"
        kind = item.get("kind")
        if not isinstance(kind, str) or kind not in {"private-stdio", "standalone-stdio", "shared-http"}:
            errors.append(f"{location}.kind is not a supported deployment kind")
        component_id = _identifier(item.get("component_id"), f"{location}.component_id", errors)
        if component_id is not None:
            if component_id not in components:
                errors.append(f"{location}.component_id references unknown component '{component_id}'")
            elif component_kinds.get(component_id) != "mcp-server":
                errors.append(f"{location}.component_id must identify an MCP Server component")
        environment_id = _identifier(item.get("environment_id"), f"{location}.environment_id", errors)
        if environment_id is not None:
            if environment_id not in environments:
                errors.append(f"{location}.environment_id references unknown environment '{environment_id}'")
            elif component_id is not None and component_id not in environment_components.get(environment_id, []):
                errors.append(f"{location}.environment_id does not contain component '{component_id}'")
        _path_ref(item.get("profile_ref"), f"{location}.profile_ref", layout, errors)
        _path_ref(item.get("state_ref"), f"{location}.state_ref", layout, errors)
        if not isinstance(item.get("enabled"), bool):
            errors.append(f"{location}.enabled must be a boolean")

    runtime_instances, runtime_rows = _index(
        sections["runtime_instances"],
        "manifest.runtime_instances",
        {"id", "environment_id", "home_id", "interface", "start_on_login"},
        {"expected_resident_id", "mcp_deployment_id"},
        errors,
    )
    for item, _key in runtime_rows:
        location = f"manifest.runtime_instances[{item.get('id', '?')}]"
        environment_id = _identifier(item.get("environment_id"), f"{location}.environment_id", errors)
        if environment_id is not None and environment_id not in environments:
            errors.append(f"{location}.environment_id references unknown environment '{environment_id}'")
        home_id = _identifier(item.get("home_id"), f"{location}.home_id", errors)
        if home_id is not None and home_id not in homes:
            errors.append(f"{location}.home_id references unknown home '{home_id}'")
        interface = item.get("interface")
        if not isinstance(interface, str) or interface not in {"web", "discord", "cli"}:
            errors.append(f"{location}.interface must be web, discord, or cli")
        if not isinstance(item.get("start_on_login"), bool):
            errors.append(f"{location}.start_on_login must be a boolean")
        if "expected_resident_id" in item:
            _string(item["expected_resident_id"], f"{location}.expected_resident_id", errors)
        if "mcp_deployment_id" in item:
            deployment_id = _identifier(item["mcp_deployment_id"], f"{location}.mcp_deployment_id", errors)
            if deployment_id is not None and deployment_id not in deployments:
                errors.append(f"{location}.mcp_deployment_id references unknown deployment '{deployment_id}'")

    module_selections, module_rows = _index(
        sections["module_selections"],
        "manifest.module_selections",
        {"id", "deployment_id", "host_component_id", "delivery", "selected"},
        {"component_id", "configuration_ref"},
        errors,
    )
    for item, _key in module_rows:
        location = f"manifest.module_selections[{item.get('id', '?')}]"
        deployment_id = _identifier(item.get("deployment_id"), f"{location}.deployment_id", errors)
        if deployment_id is not None and deployment_id not in deployments:
            errors.append(f"{location}.deployment_id references unknown deployment '{deployment_id}'")
        host_id = _identifier(item.get("host_component_id"), f"{location}.host_component_id", errors)
        if host_id is not None:
            if host_id not in components:
                errors.append(f"{location}.host_component_id references unknown component '{host_id}'")
            elif component_kinds.get(host_id) != "mcp-server":
                errors.append(f"{location}.host_component_id must identify an MCP Server component")
        delivery = item.get("delivery")
        if not isinstance(delivery, str) or delivery not in {"bundled", "separate"}:
            errors.append(f"{location}.delivery must be bundled or separate")
        if not isinstance(item.get("selected"), bool):
            errors.append(f"{location}.selected must be a boolean")
        if "component_id" in item:
            component_id = _identifier(item["component_id"], f"{location}.component_id", errors)
            if component_id is not None:
                if component_id not in components:
                    errors.append(f"{location}.component_id references unknown component '{component_id}'")
                elif component_kinds.get(component_id) != "module":
                    errors.append(f"{location}.component_id must identify a module component")
        if item.get("delivery") == "separate" and "component_id" not in item:
            errors.append(f"{location}.component_id is required for separate delivery")
        if "configuration_ref" in item:
            _path_ref(item["configuration_ref"], f"{location}.configuration_ref", layout, errors)

    if errors:
        raise ManifestValidationError(errors)
    configured = bool(sections["homes"] or sections["deployments"] or sections["runtime_instances"] or sections["module_selections"])
    return {
        "valid": True,
        "installation_id": installation_id,
        "release_channel": channel,
        "state": "configured" if configured else "software-only",
        "counts": {
            "components": len(sections["components"]),
            "environments": len(sections["environments"]),
            "homes": len(sections["homes"]),
            "deployments": len(sections["deployments"]),
            "runtime_instances": len(sections["runtime_instances"]),
            "module_selections": len(sections["module_selections"]),
        },
    }


def validate_manifest_file(path: Path, root: Path) -> dict[str, Any]:
    """Read and validate one manifest without writing to its root."""
    try:
        data = json.loads(Path(path).expanduser().read_text(encoding="utf-8-sig"))
    except json.JSONDecodeError as exc:
        raise ManifestValidationError([f"{path}: invalid JSON at line {exc.lineno}, column {exc.colno}"]) from exc
    except OSError as exc:
        raise ManifestValidationError([f"cannot read manifest {path}: {exc}"]) from exc
    return validate_manifest(data, ManagedLayout(root))
