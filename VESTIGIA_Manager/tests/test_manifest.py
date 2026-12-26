from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from vestigia_manager.layout import ManagedLayout
from vestigia_manager.manifest import ManifestValidationError, validate_manifest


REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
SOFTWARE_ONLY_EXAMPLE = (
    REPOSITORY_ROOT
    / "docs"
    / "operation-welcome-home"
    / "installation-manifest.software-only.example.json"
)


def software_only_manifest() -> dict:
    return json.loads(SOFTWARE_ONLY_EXAMPLE.read_text(encoding="utf-8"))


def test_software_only_manifest_is_valid_before_any_home_exists(tmp_path) -> None:
    result = validate_manifest(software_only_manifest(), ManagedLayout(tmp_path / "install"))

    assert result["valid"] is True
    assert result["state"] == "software-only"
    assert result["counts"] == {
        "components": 2,
        "environments": 2,
        "homes": 0,
        "deployments": 0,
        "runtime_instances": 0,
        "module_selections": 0,
    }


def test_valid_manifest_keeps_home_and_resident_ids_distinct(tmp_path) -> None:
    manifest = software_only_manifest()
    manifest["homes"] = [
        {
            "id": "liora-home",
            "path": {"kind": "external", "path": "C:/Residents/Liora/home"},
            "expected_resident_ids": ["liora-gutterstar"],
        }
    ]
    manifest["deployments"] = [
        {
            "id": "liora-private-mcp",
            "kind": "private-stdio",
            "component_id": "mcp-server",
            "environment_id": "runtime",
            "profile_ref": {
                "kind": "managed",
                "path": "Config/deployments/liora-private-mcp.env",
            },
            "state_ref": {"kind": "managed", "path": "Data/MCP/liora-private-mcp"},
            "enabled": True,
        }
    ]
    manifest["runtime_instances"] = [
        {
            "id": "liora-runtime",
            "environment_id": "runtime",
            "home_id": "liora-home",
            "expected_resident_id": "liora-gutterstar",
            "mcp_deployment_id": "liora-private-mcp",
            "interface": "web",
            "start_on_login": False,
        }
    ]

    result = validate_manifest(manifest, ManagedLayout(tmp_path / "install"))

    assert result["state"] == "configured"
    assert result["counts"]["homes"] == 1
    assert result["counts"]["runtime_instances"] == 1


def test_manifest_rejects_unknown_fields(tmp_path) -> None:
    manifest = software_only_manifest()
    manifest["password"] = "not-allowed"

    with pytest.raises(ManifestValidationError, match="unsupported fields: password"):
        validate_manifest(manifest, ManagedLayout(tmp_path / "install"))


def test_manifest_rejects_unknown_schema_version(tmp_path) -> None:
    manifest = software_only_manifest()
    manifest["schema_version"] = "vestigia.installation.v9"

    with pytest.raises(ManifestValidationError, match="schema_version"):
        validate_manifest(manifest, ManagedLayout(tmp_path / "install"))


def test_manifest_rejects_duplicate_ids_and_missing_cross_references(tmp_path) -> None:
    manifest = software_only_manifest()
    manifest["components"][1]["id"] = manifest["components"][0]["id"]
    manifest["environments"][0]["component_ids"].append("missing-component")

    with pytest.raises(ManifestValidationError) as exc:
        validate_manifest(manifest, ManagedLayout(tmp_path / "install"))

    assert "duplicates manifest.components id 'runtime'" in str(exc.value)
    assert "references unknown component 'missing-component'" in str(exc.value)


def test_manifest_rejects_managed_path_escape(tmp_path) -> None:
    manifest = software_only_manifest()
    manifest["components"][0]["install_path"]["path"] = "../outside"

    with pytest.raises(ManifestValidationError, match="must be normalized"):
        validate_manifest(manifest, ManagedLayout(tmp_path / "install"))


def test_external_paths_must_be_absolute(tmp_path) -> None:
    manifest = software_only_manifest()
    manifest["homes"] = [
        {"id": "resident-home", "path": {"kind": "external", "path": "Homes/resident"}}
    ]

    with pytest.raises(ManifestValidationError, match="must be absolute"):
        validate_manifest(manifest, ManagedLayout(tmp_path / "install"))


def test_manifest_rejects_credential_bearing_source_url(tmp_path) -> None:
    manifest = software_only_manifest()
    manifest["components"][0]["source"]["repository"] = (
        "https://token@example.com/vestigia.git"
    )

    with pytest.raises(ManifestValidationError, match="credential-free HTTPS"):
        validate_manifest(manifest, ManagedLayout(tmp_path / "install"))


def test_manifest_reports_wrongly_typed_enum_without_crashing(tmp_path) -> None:
    manifest = software_only_manifest()
    manifest["release_channel"] = ["development"]

    with pytest.raises(ManifestValidationError, match="release_channel"):
        validate_manifest(manifest, ManagedLayout(tmp_path / "install"))


def test_input_is_not_mutated(tmp_path) -> None:
    manifest = software_only_manifest()
    original = copy.deepcopy(manifest)

    validate_manifest(manifest, ManagedLayout(tmp_path / "install"))

    assert manifest == original
