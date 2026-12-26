from __future__ import annotations

import json
from pathlib import Path
from typing import Any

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
    candidate_manifest: str | Path | None,
    root: Path,
) -> tuple[dict[str, Any], list[str]]:
    if candidate_manifest is None:
        return {
            "status": "missing",
            "manifest": None,
            "components": [],
            "compatibility": "unverified",
        }, ["No candidate manifest was supplied; choose explicit component versions and immutable sources."]
    path = Path(candidate_manifest).expanduser().absolute()
    source_report: dict[str, Any] = {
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
    })
    if not components:
        problems.append("Candidate manifest contains no component source records.")
    if any(item["source_kind"] == "git-commit" for item in components):
        source_report["requires_git"] = True
    else:
        source_report["requires_git"] = False
    return source_report, problems


def build_install_plan(
    root: str | Path,
    *,
    candidate_manifest: str | Path | None = None,
    minimum_free_bytes: int | None = None,
) -> dict[str, Any]:
    """Build a shared, read-only install-plan document."""
    discovery = discover_host(root, minimum_free_bytes=minimum_free_bytes)
    layout = ManagedLayout(root)
    source_report, source_problems = _resolve_candidate(candidate_manifest, layout.root)

    checks: list[dict[str, Any]] = []
    for item in discovery["checks"]:
        if item["id"] == "git":
            continue
        blocks_apply = item["status"] == "blocked"
        checks.append(_check(
            item["id"],
            item["status"],
            item["summary"],
            blocks_apply=blocks_apply,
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
            "Component versions and immutable source pins are incomplete.",
            blocks_apply=True,
            source_status=source_report["status"],
            issues=source_problems,
        ))
    elif source_problems:
        checks.append(_check(
            "component-sources",
            "blocked",
            "Some pinned component sources still need a locator before they can be acquired.",
            blocks_apply=True,
            source_status=source_report["status"],
            issues=source_problems,
        ))
    else:
        checks.append(_check(
            "component-sources",
            "passed",
            "The candidate manifest contains immutable component pins; network availability has not been checked.",
            blocks_apply=False,
            source_status=source_report["status"],
        ))

    if source_report.get("requires_git") and not discovery["host"]["git"]["available"]:
        checks.append(_check(
            "git",
            "blocked",
            "The candidate uses Git-pinned sources, but Git was not found on PATH.",
            blocks_apply=True,
        ))
    elif source_report.get("requires_git"):
        checks.append(_check(
            "git",
            "passed",
            "Git is available for the candidate's pinned Git sources.",
            blocks_apply=False,
            executable=discovery["host"]["git"]["executable"],
        ))
    else:
        checks.append(_check(
            "git",
            "not_assessed",
            "Git is not required by the candidate source records.",
            blocks_apply=False,
        ))

    checks.append(_check(
        "component-compatibility",
        "review_required",
        "No reviewed compatibility catalog is available, so this plan cannot confirm that the selected Runtime and MCP versions work together.",
        blocks_apply=True,
        manifest_channel=source_report.get("release_channel"),
        resolution="no reviewed compatibility catalog",
    ))

    if discovery["disk"]["meets_minimum"] is None:
        checks.append(_check(
            "disk-estimate",
            "review_required",
            "Free space is measured, but required installation size is unknown until pinned artifacts are catalogued.",
            blocks_apply=True,
            available_bytes=discovery["disk"].get("free_bytes"),
        ))

    blocking_checks = [item["id"] for item in checks if item["blocks_apply"]]
    actions = [
        {
            "id": "acquire-components",
            "summary": "Acquire the exact reviewed Runtime and MCP component sources.",
            "status": "blocked" if blocking_checks else "deferred",
            "writes_files": True,
            "implemented_in": "2A.3",
        },
        {
            "id": "prepare-environments",
            "summary": "Prepare component environments and verify imports.",
            "status": "blocked" if blocking_checks else "deferred",
            "writes_files": True,
            "implemented_in": "2A.3",
        },
        {
            "id": "write-installation-manifest",
            "summary": "Record the verified installation state after staging succeeds.",
            "status": "blocked" if blocking_checks else "deferred",
            "writes_files": True,
            "implemented_in": "2A.3",
        },
    ]
    return {
        "schema_version": "vestigia.install-plan.v0.1",
        "writes_files": False,
        "executable": False,
        "readiness": "blocked" if blocking_checks else "review_required",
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
    lines.append("Proposed actions (not run):")
    for action in plan["actions"]:
        lines.append(f"  [{action['status']}] {action['summary']}")
    lines.append("Read-only plan: no files or directories were changed.")
    return "\n".join(lines)
