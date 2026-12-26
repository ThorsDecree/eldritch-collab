from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .catalog import CatalogValidationError, load_catalog, platform_id, resolve_suite
from .discovery import discover_host
from .layout import ManagedLayout
from .manifest import ManifestValidationError, validate_manifest_file


def _check(check_id: str, status: str, summary: str, *, blocks_apply: bool = False, **details: Any) -> dict[str, Any]:
    return {
        "id": check_id,
        "status": status,
        "summary": summary,
        "blocks_apply": blocks_apply,
        "details": details,
    }


def _resolve_candidate(
    candidate_manifest: str | Path,
    root: Path,
) -> tuple[dict[str, Any], list[str]]:
    path = Path(candidate_manifest).expanduser().absolute()
    source_report: dict[str, Any] = {
        "mode": "candidate-manifest",
        "status": "invalid",
        "manifest": str(path),
        "components": [],
        "compatibility": "unverified",
    }
    try:
        validate_manifest_file(path, root)
        manifest = json.loads(path.read_text(encoding="utf-8-sig"))
    except (ManifestValidationError, OSError, ValueError, TypeError) as exc:
        return source_report, [f"Candidate manifest could not be validated: {exc}"]

    components: list[dict[str, Any]] = []
    problems: list[str] = []
    for component in manifest.get("components", []):
        source = component.get("source", {})
        kind = source.get("kind")
        record: dict[str, Any] = {
            "id": component["id"],
            "kind": component["kind"],
            "version": component["version"],
            "source_kind": kind,
            "immutable_pin": False,
            "locator_available": False,
        }
        if kind == "git-commit":
            record.update({
                "repository": source.get("repository"),
                "commit": source.get("commit"),
                "immutable_pin": True,
                "locator_available": True,
            })
        elif kind == "release":
            record.update({
                "artifact_sha256": source.get("artifact_sha256"),
                "immutable_pin": True,
                "locator_available": False,
            })
            problems.append(
                f"Component {component['id']} has a digest but no artifact locator; a reviewed release catalog is not available."
            )
        else:
            problems.append(f"Component {component['id']} has no supported immutable source pin.")
        components.append(record)

    source_report.update({
        "status": "pinned" if components and all(item["immutable_pin"] for item in components) else "incomplete",
        "release_channel": manifest.get("release_channel"),
        "components": components,
        "compatibility": "unverified",
        "requires_git": any(item["source_kind"] == "git-commit" for item in components),
    })
    if not components:
        problems.append("Candidate manifest contains no component source records.")
    return source_report, problems


def _resolve_suite(
    suite_id: str,
    catalog_path: str | Path | None,
    host_platform: str,
    python_version: str,
) -> tuple[dict[str, Any], list[str]]:
    report: dict[str, Any] = {
        "mode": "suite-catalog",
        "status": "invalid",
        "suite_id": suite_id,
        "components": [],
        "compatibility": "unverified",
    }
    try:
        catalog, origin = load_catalog(catalog_path)
        suite = resolve_suite(catalog, suite_id)
    except (CatalogValidationError, OSError) as exc:
        return report, [str(exc)]

    tested = any(
        item["platform"] == host_platform and item["python"] == python_version
        for item in suite["tested_matrix"]
    )
    components = []
    problems: list[str] = []
    for component in suite["components"]:
        source = component["source"]
        source_kind = source["kind"]
        components.append({
            "id": component["id"],
            "kind": component["kind"],
            "version": component["version"],
            "source_kind": source_kind,
            "repository": source.get("repository"),
            "commit": source.get("commit"),
            "url": source.get("url"),
            "artifact_sha256": source.get("sha256"),
            "project_path": component["project_path"],
            "install_path": component["install_path"],
            "environment_ids": component["environment_ids"],
            "extras": component["extras"],
            "install_method": component["install_method"],
            "immutable_pin": True,
            "locator_available": True,
        })
    if not tested:
        problems.append(
            f"Suite {suite_id} has no tested compatibility record for {host_platform} with Python {python_version}."
        )
    source_report = {
        "mode": "suite-catalog",
        "status": "pinned",
        "catalog_id": catalog["catalog_id"],
        "catalog_origin": origin,
        "suite_id": suite["id"],
        "label": suite["label"],
        "release_channel": suite["channel"],
        "components": components,
        "environments": suite["environments"],
        "tested_matrix": suite["tested_matrix"],
        "compatibility": "verified" if tested else "unsupported",
        "compatibility_evidence": suite["evidence"],
        "estimated_install_bytes": suite["estimated_install_bytes"],
        "requires_git": any(item["source_kind"] == "git-commit" for item in components),
    }
    return source_report, problems


def _available_suites(catalog_path: str | Path | None) -> tuple[list[str], str | None, str | None]:
    try:
        catalog, origin = load_catalog(catalog_path)
        return sorted(item["id"] for item in catalog["suites"]), origin, None
    except (CatalogValidationError, OSError) as exc:
        return [], None, str(exc)


def build_install_plan(
    root: str | Path,
    *,
    candidate_manifest: str | Path | None = None,
    suite_id: str | None = None,
    catalog_path: str | Path | None = None,
    minimum_free_bytes: int | None = None,
) -> dict[str, Any]:
    """Build a shared, read-only install-plan document."""
    if candidate_manifest is not None and suite_id is not None:
        raise ValueError("choose either --candidate-manifest or --suite, not both")

    layout = ManagedLayout(root)
    initial_discovery = discover_host(root, minimum_free_bytes=minimum_free_bytes)
    host_platform = platform_id(initial_discovery["host"]["system"])
    python_version = ".".join(initial_discovery["host"]["python"]["version"].split(".")[:2])

    if candidate_manifest is not None:
        source_report, source_problems = _resolve_candidate(candidate_manifest, layout.root)
    elif suite_id is not None:
        source_report, source_problems = _resolve_suite(
            suite_id, catalog_path, host_platform, python_version
        )
    else:
        available, origin, catalog_error = _available_suites(catalog_path)
        source_report = {
            "mode": "suite-catalog",
            "status": "missing",
            "catalog_origin": origin,
            "available_suites": available,
            "components": [],
            "compatibility": "unverified",
        }
        source_problems = [catalog_error] if catalog_error else [
            "Select a suite with --suite or provide an explicit candidate manifest."
        ]

    estimated_bytes = source_report.get("estimated_install_bytes")
    effective_minimum = minimum_free_bytes
    if isinstance(estimated_bytes, int) and not isinstance(estimated_bytes, bool):
        effective_minimum = max(effective_minimum or 0, estimated_bytes)
    if effective_minimum != minimum_free_bytes:
        discovery = discover_host(root, minimum_free_bytes=effective_minimum)
    else:
        discovery = initial_discovery

    checks: list[dict[str, Any]] = []
    for item in discovery["checks"]:
        if item["id"] == "git":
            continue
        checks.append(_check(
            item["id"],
            item["status"],
            item["summary"],
            blocks_apply=item["status"] == "blocked",
            **item["details"],
        ))

    root_status = discovery["root"]["status"]
    if root_status not in {"missing", "empty"}:
        checks.append(_check(
            "fresh-root",
            "blocked",
            "Fresh installation planning requires a missing or empty root; review existing contents through a future adoption or repair flow.",
            blocks_apply=True,
            root_state=root_status,
            preserved_unknown_entries=discovery["root"]["unknown_entries"],
        ))

    if source_report["status"] in {"missing", "invalid", "incomplete"}:
        checks.append(_check(
            "component-sources",
            "blocked",
            "Component versions and immutable source pins are incomplete or no suite was selected.",
            blocks_apply=True,
            source_status=source_report["status"],
            issues=source_problems,
            available_suites=source_report.get("available_suites", []),
        ))
    elif source_problems and source_report["mode"] == "candidate-manifest":
        checks.append(_check(
            "component-sources",
            "blocked",
            "Some candidate-manifest sources do not have an acquisition locator.",
            blocks_apply=True,
            source_status=source_report["status"],
            issues=source_problems,
        ))
    else:
        checks.append(_check(
            "component-sources",
            "passed",
            "The selected suite contains immutable component source pins; source availability has not been checked.",
            blocks_apply=False,
            source_status=source_report["status"],
        ))

    if source_report.get("requires_git") and not discovery["host"]["git"]["available"]:
        checks.append(_check(
            "git",
            "blocked",
            "The selected suite uses Git-pinned sources, but Git was not found on PATH.",
            blocks_apply=True,
        ))
    elif source_report.get("requires_git"):
        checks.append(_check(
            "git",
            "passed",
            "Git is available for the selected suite's pinned sources.",
            blocks_apply=False,
            executable=discovery["host"]["git"]["executable"],
        ))
    else:
        checks.append(_check(
            "git",
            "not_assessed",
            "Git is not required by the selected source records.",
            blocks_apply=False,
        ))

    compatibility = source_report.get("compatibility")
    if compatibility == "verified":
        checks.append(_check(
            "component-compatibility",
            "passed",
            "The host platform and Python version match a tested catalog entry.",
            blocks_apply=False,
            platform=host_platform,
            python=python_version,
            evidence=source_report.get("compatibility_evidence"),
        ))
    else:
        checks.append(_check(
            "component-compatibility",
            "blocked",
            (
                "No reviewed compatibility record is available for the selected component versions."
                if compatibility == "unverified"
                else "The selected suite has no tested entry for this host platform and Python version."
            ),
            blocks_apply=True,
            platform=host_platform,
            python=python_version,
            compatibility=compatibility,
        ))

    if discovery["disk"]["meets_minimum"] is None:
        checks.append(_check(
            "disk-estimate",
            "review_required",
            "Free space is measured, but required installation size is unknown; select an operator threshold or add a reviewed catalog estimate.",
            blocks_apply=True,
            available_bytes=discovery["disk"].get("free_bytes"),
        ))

    blocking_checks = [item["id"] for item in checks if item["blocks_apply"]]
    actions = [
        {
            "id": "acquire-components",
            "summary": "Acquire the exact catalogued Runtime and MCP component sources.",
            "status": "blocked" if blocking_checks else "deferred",
            "writes_files": True,
            "implemented_in": "2A.3b",
        },
        {
            "id": "prepare-environments",
            "summary": "Prepare component environments and verify imports.",
            "status": "blocked" if blocking_checks else "deferred",
            "writes_files": True,
            "implemented_in": "2A.3c",
        },
        {
            "id": "write-installation-manifest",
            "summary": "Record verified installation state after staging succeeds.",
            "status": "blocked" if blocking_checks else "deferred",
            "writes_files": True,
            "implemented_in": "2A.3c",
        },
    ]
    return {
        "schema_version": "vestigia.install-plan.v0.1",
        "writes_files": False,
        "executable": False,
        "readiness": "blocked" if blocking_checks else "ready_for_2a3_execution",
        "blocking_checks": blocking_checks,
        "root": discovery["root"],
        "host": discovery["host"],
        "disk": discovery["disk"],
        "candidate_sources": source_report,
        "checks": checks,
        "actions": actions,
    }


def format_install_plan(plan: dict[str, Any]) -> str:
    root = plan["root"]
    lines = [
        "VESTIGIA Manager installation plan",
        f"Root: {root['resolved_path']} ({root['status']})",
        f"Plan readiness: {plan['readiness']}",
        "Candidate sources:",
    ]
    components = plan["candidate_sources"]["components"]
    if not components:
        lines.append("  none supplied")
    for component in components:
        pin = component.get("commit") or component.get("artifact_sha256") or "missing"
        lines.append(
            f"  {component['id']} {component['version']}: {component['source_kind']} {pin}"
        )
    lines.append("Checks:")
    for check in plan["checks"]:
        marker = "blocks" if check["blocks_apply"] else "does not block"
        lines.append(f"  [{check['status']}; {marker}] {check['summary']}")
        for issue in check["details"].get("issues", []):
            lines.append(f"    - {issue}")
        for suite_id in check["details"].get("available_suites", []):
            lines.append(f"    - available suite: {suite_id}")
    lines.append("Proposed actions (not run):")
    for action in plan["actions"]:
        lines.append(f"  [{action['status']}] {action['summary']}")
    lines.append("Read-only plan: no files or directories were changed.")
    return "\n".join(lines)
