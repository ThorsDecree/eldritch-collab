from __future__ import annotations

import copy

import pytest

from vestigia_manager.catalog import (
    CatalogValidationError,
    load_catalog,
    resolve_suite,
    validate_catalog,
)


def test_bundled_catalog_is_versioned_pinned_and_reviewable() -> None:
    catalog, origin = load_catalog()

    summary = validate_catalog(catalog)
    suite = resolve_suite(catalog, "development-a4ab618")

    assert origin == "bundled:suite-catalog.v0.1.json"
    assert summary["schema_version"] == "vestigia.suite-catalog.v0.1"
    assert suite["channel"] == "development"
    assert {item["version"] for item in suite["components"]} == {"0.8.0.dev0", "0.10.0.dev0"}
    assert all(item["source"]["commit"] == suite["evidence"]["tested_commit"] for item in suite["components"])
    assert {item["install_method"] for item in suite["components"]} == {"python-package"}
    assert suite["estimated_install_bytes"] is None


def test_catalog_rejects_unknown_fields_and_duplicate_suite_ids() -> None:
    catalog, _origin = load_catalog()
    invalid = copy.deepcopy(catalog)
    invalid["unrecognized"] = True
    invalid["suites"].append(copy.deepcopy(invalid["suites"][0]))

    with pytest.raises(CatalogValidationError) as exc:
        validate_catalog(invalid)

    assert "unsupported fields" in str(exc.value)
    assert "duplicates catalog suite id" in str(exc.value)


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("project_path", "../outside", "normalized relative path"),
        ("version", "latest", "supported numeric"),
        ("source", {"kind": "git-commit", "repository": "https://user:pass@example.com/repo.git", "commit": "a" * 40}, "credential-free HTTPS"),
        ("source", {"kind": "git-commit", "repository": "https://example.com/repo.git", "commit": "main"}, "full 40-64"),
    ],
)
def test_catalog_rejects_unsafe_component_values(field: str, value: object, message: str) -> None:
    catalog, _origin = load_catalog()
    invalid = copy.deepcopy(catalog)
    invalid["suites"][0]["components"][0][field] = value

    with pytest.raises(CatalogValidationError, match=message):
        validate_catalog(invalid)


def test_catalog_rejects_compatibility_evidence_for_different_source_commit() -> None:
    catalog, _origin = load_catalog()
    invalid = copy.deepcopy(catalog)
    invalid["suites"][0]["evidence"]["tested_commit"] = "b" * 40

    with pytest.raises(CatalogValidationError, match="must match every Git-pinned"):
        validate_catalog(invalid)


def test_catalog_rejects_malformed_matrix_types_without_crashing() -> None:
    catalog, _origin = load_catalog()
    invalid = copy.deepcopy(catalog)
    invalid["suites"][0]["tested_matrix"][0]["platform"] = ["windows"]

    with pytest.raises(CatalogValidationError, match="tested_matrix"):
        validate_catalog(invalid)


def test_catalog_reports_malformed_component_environment_ids_without_crashing() -> None:
    catalog, _origin = load_catalog()
    invalid = copy.deepcopy(catalog)
    invalid["suites"][0]["components"][0]["environment_ids"] = None

    with pytest.raises(CatalogValidationError, match="environment_ids must be a non-empty array"):
        validate_catalog(invalid)


def test_catalog_accepts_release_only_suite_evidence_without_git_commit() -> None:
    catalog, _origin = load_catalog()
    release_catalog = copy.deepcopy(catalog)
    suite = release_catalog["suites"][0]
    suite["evidence"].pop("tested_commit")
    for component in suite["components"]:
        component["source"] = {
            "kind": "release",
            "url": "https://example.com/releases/component.zip",
            "sha256": "c" * 64,
        }

    summary = validate_catalog(release_catalog)

    assert summary["valid"] is True


def test_catalog_requires_matching_evidence_for_git_pinned_suite() -> None:
    catalog, _origin = load_catalog()
    invalid = copy.deepcopy(catalog)
    invalid["suites"][0]["evidence"].pop("tested_commit")

    with pytest.raises(CatalogValidationError, match="tested_commit is required"):
        validate_catalog(invalid)


def test_unknown_suite_error_lists_available_suite_ids() -> None:
    catalog, _origin = load_catalog()

    with pytest.raises(CatalogValidationError, match="development-a4ab618"):
        resolve_suite(catalog, "missing-suite")
