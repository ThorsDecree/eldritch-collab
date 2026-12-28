from __future__ import annotations

import hashlib
import json
import os
import platform
import shutil
import sys
import tarfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from vestigia_manager import acquisition, installation, planning
from vestigia_manager.catalog import platform_id, validate_catalog
from vestigia_manager.manifest import validate_manifest_file


REPORT_SCHEMA = "vestigia.manager.acceptance-report.v0.1"
_COMMIT = "d" * 40
_REPOSITORY = "https://example.com/vestigia-acceptance-fixture.git"


@dataclass(frozen=True)
class FreshInstallCase:
    workspace: Path
    root: Path
    suite_id: str
    catalog_path: Path
    catalog: dict[str, Any]
    source_archive: Path
    home_file: Path
    credential_marker: Path
    home_sha256: str
    credential_sha256: str


@dataclass(frozen=True)
class FaultInjection:
    """Deterministic failures placed at the Manager's external-effect seams."""

    network_unavailable: bool = False
    download_interrupt_after_bytes: int | None = None
    environment_preparation_interruption: str | None = None
    installation_interrupt_after_checkpoint: str | None = None


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def build_fresh_install_case(workspace: Path) -> FreshInstallCase:
    """Create one disposable offline fixture with a Unicode and spaced target path."""
    workspace.mkdir(parents=True, exist_ok=True)
    # Keep the fixture compact enough for Windows' legacy path limit. The
    # transaction layer appends a 64-character source key beneath this root.
    root = workspace / "VESTIGIA café"
    home_file = workspace / "Resident Homes" / "Liora Gutterstar" / "home.yaml"
    home_file.parent.mkdir(parents=True)
    home_file.write_text("# synthetic acceptance fixture\nid: liora-gutterstar\n", encoding="utf-8")
    credential_marker = workspace / "Credential Store" / "preservation-marker.txt"
    credential_marker.parent.mkdir(parents=True)
    credential_marker.write_text("synthetic marker; not a credential\n", encoding="utf-8")

    suite_id = "acceptance-runtime-mcp"
    source = {"kind": "git-commit", "repository": _REPOSITORY, "commit": _COMMIT}
    catalog = {
        "schema_version": "vestigia.suite-catalog.v0.1",
        "catalog_id": "welcome-home-acceptance",
        "suites": [{
            "id": suite_id,
            "channel": "development",
            "label": "Synthetic Runtime and MCP acceptance suite",
            "components": [
                {
                    "id": "runtime",
                    "kind": "runtime",
                    "version": "1.2.3",
                    "source": source,
                    "project_path": "VESTIGIA_Runtime",
                    "install_path": "Runtime",
                    "environment_ids": ["runtime"],
                    "extras": ["web-ui", "mcp-context"],
                    "install_method": "python-package",
                },
                {
                    "id": "mcp-server",
                    "kind": "mcp-server",
                    "version": "1.2.3",
                    "source": source,
                    "project_path": "VESTIGIA_MCP_Server",
                    "install_path": "MCP_Server",
                    "environment_ids": ["runtime", "house-mcp"],
                    "extras": [],
                    "install_method": "python-package",
                },
            ],
            "environments": [
                {"id": "runtime", "path": "Runtime/.venv", "component_ids": ["runtime", "mcp-server"]},
                {"id": "house-mcp", "path": "MCP_Server/.venv", "component_ids": ["mcp-server"]},
            ],
            "tested_matrix": [{
                "platform": platform_id(platform.system()),
                "python": f"{sys.version_info.major}.{sys.version_info.minor}",
            }],
            "evidence": {
                "kind": "github-actions",
                "pull_request": 212,
                "run_id": 1,
                "tested_commit": _COMMIT,
                "summary": "Synthetic local-only acceptance fixture; not release evidence.",
            },
            "estimated_install_bytes": 1,
        }],
    }
    validate_catalog(catalog)
    catalog_path = workspace / "acceptance-suite.json"
    catalog_path.write_text(json.dumps(catalog, indent=2) + "\n", encoding="utf-8")

    source_root = workspace / "synthetic-source"
    runtime = source_root / "VESTIGIA_Runtime"
    mcp = source_root / "VESTIGIA_MCP_Server"
    runtime.mkdir(parents=True)
    mcp.mkdir(parents=True)
    (runtime / "pyproject.toml").write_text(
        '[project]\nname = "vestigia-runtime"\nversion = "1.2.3"\n', encoding="utf-8"
    )
    (runtime / "tools").mkdir()
    (runtime / "tools" / "prepare_environment.py").write_text(
        "raise SystemExit('environment preparation is replaced by the acceptance harness')\n", encoding="utf-8"
    )
    (mcp / "pyproject.toml").write_text(
        '[project]\nname = "vestigia-mcp-server"\nversion = "1.2.3"\n', encoding="utf-8"
    )
    source_archive = workspace / "synthetic-source.tar"
    with tarfile.open(source_archive, "w") as archive:
        archive.add(runtime, arcname="VESTIGIA_Runtime")
        archive.add(mcp, arcname="VESTIGIA_MCP_Server")

    return FreshInstallCase(
        workspace=workspace,
        root=root,
        suite_id=suite_id,
        catalog_path=catalog_path,
        catalog=catalog,
        source_archive=source_archive,
        home_file=home_file,
        credential_marker=credential_marker,
        home_sha256=_sha256(home_file),
        credential_sha256=_sha256(credential_marker),
    )


def install_offline_doubles(
    monkeypatch: Any,
    case: FreshInstallCase,
    *,
    fault: FaultInjection | None = None,
) -> list[str]:
    """Replace source export and environment commands with deterministic local fixtures."""
    fault = fault or FaultInjection()
    origin = str(case.catalog_path.resolve())
    monkeypatch.setattr(planning, "load_catalog", lambda _path=None: (case.catalog, origin))
    monkeypatch.setattr(acquisition, "load_catalog", lambda _path=None: (case.catalog, origin))

    def export_fixture(_repository: str, commit: str, destination: Path, _cache: Path) -> dict[str, Any]:
        if commit != _COMMIT:
            raise AssertionError("acceptance harness received an unexpected source pin")
        if fault.network_unavailable:
            raise acquisition.AcquisitionError("simulated source network unavailable")
        shutil.copyfile(case.source_archive, destination)
        return {
            "resolved_commit": commit,
            "archive_sha256": acquisition._sha256_file(destination),
            "archive_bytes": destination.stat().st_size,
        }

    monkeypatch.setattr(acquisition, "_export_git_archive", export_fixture)
    if fault.download_interrupt_after_bytes is not None:
        if fault.download_interrupt_after_bytes < 1:
            raise ValueError("download_interrupt_after_bytes must be positive")

        class InterruptedResponse:
            def __init__(self) -> None:
                self._read_once = False
                self._payload = case.source_archive.read_bytes()

            def __enter__(self) -> InterruptedResponse:
                return self

            def __exit__(self, *_args: Any) -> None:
                return None

            def geturl(self) -> str:
                return "https://example.com/acceptance-fixture.tar"

            def read(self, _size: int = -1) -> bytes:
                if self._read_once:
                    raise ConnectionError("simulated interrupted download")
                self._read_once = True
                return self._payload[:fault.download_interrupt_after_bytes]

        monkeypatch.setattr(
            acquisition.urllib.request,
            "urlopen",
            lambda *_args, **_kwargs: InterruptedResponse(),
        )

    command_labels: list[str] = []

    def run_synthetic_command(
        command: list[str], *, cwd: Path, label: str, timeout: int,
    ) -> None:
        del cwd, timeout
        command_labels.append(label)
        if "--runtime-root" not in command:
            return
        if fault.environment_preparation_interruption is not None and label == (
            "Runtime and standalone MCP environment preparation"
        ):
            raise installation.InstallationError(fault.environment_preparation_interruption)
        runtime_root = Path(command[command.index("--runtime-root") + 1])
        mcp_root = Path(command[command.index("--mcp-root") + 1])
        scripts_name = "Scripts" if os.name == "nt" else "bin"
        suffix = ".exe" if os.name == "nt" else ""
        for package_root in (runtime_root, mcp_root):
            environment = package_root / ".venv"
            scripts = environment / scripts_name
            scripts.mkdir(parents=True)
            (environment / "pyvenv.cfg").write_text("home = synthetic acceptance interpreter\n", encoding="utf-8")
            (scripts / ("python.exe" if os.name == "nt" else "python")).write_bytes(b"synthetic interpreter")
            (scripts / f"vestigia-mcp{suffix}").write_bytes(b"synthetic entry point")
            if package_root == runtime_root:
                (scripts / f"vestigia{suffix}").write_bytes(b"synthetic entry point")

    monkeypatch.setattr(installation, "_run_command", run_synthetic_command)
    if fault.installation_interrupt_after_checkpoint is not None:
        original_checkpoint = installation._checkpoint
        interrupted = False

        def interrupt_after_checkpoint(
            receipt: dict[str, Any],
            path: Path,
            step_id: str,
            status: str,
            detail: str | None = None,
        ) -> None:
            nonlocal interrupted
            original_checkpoint(receipt, path, step_id, status, detail)
            if (
                not interrupted
                and step_id == fault.installation_interrupt_after_checkpoint
                and status == "passed"
            ):
                interrupted = True
                raise KeyboardInterrupt()

        monkeypatch.setattr(installation, "_checkpoint", interrupt_after_checkpoint)
    return command_labels


def acceptance_report(
    case: FreshInstallCase,
    *,
    entrypoint: str,
    plan: dict[str, Any],
    transaction_id: str,
    recovery_status: str,
) -> dict[str, Any]:
    transaction_dir = case.root / "Recovery" / "transactions" / transaction_id
    acquisition_receipt = json.loads((transaction_dir / "acquisition.json").read_text(encoding="utf-8"))
    installation_receipt = json.loads((transaction_dir / "installation-receipt.json").read_text(encoding="utf-8"))
    manifest_path = case.root / "Config" / "installation.json"
    manifest_summary = validate_manifest_file(manifest_path, case.root)
    home_unchanged = _sha256(case.home_file) == case.home_sha256
    credential_unchanged = _sha256(case.credential_marker) == case.credential_sha256

    checks = [
        {"id": "plan-ready", "passed": plan.get("readiness") == "ready_for_2a3_execution"},
        {"id": "acquisition-verified", "passed": acquisition_receipt.get("status") == "verified"},
        {"id": "installation-verified", "passed": installation_receipt.get("status") == "verified"},
        {"id": "recovery-inspection-verified", "passed": recovery_status == "verified"},
        {"id": "manifest-software-only", "passed": manifest_summary.get("state") == "software-only"},
        {"id": "resident-home-preserved", "passed": home_unchanged},
        {"id": "credential-marker-preserved", "passed": credential_unchanged},
    ]
    return {
        "schema_version": REPORT_SCHEMA,
        "scenario_id": "fresh-install",
        "entrypoint": entrypoint,
        "outcome": "passed" if all(item["passed"] for item in checks) else "failed",
        "target": {"suite_id": case.suite_id, "path_shape": "unicode-and-spaces"},
        "evidence": {
            "plan_readiness": plan.get("readiness", "unknown"),
            "acquisition_status": acquisition_receipt.get("status", "unknown"),
            "installation_status": installation_receipt.get("status", "unknown"),
            "recovery_status": recovery_status,
            "manifest_state": manifest_summary.get("state", "unknown"),
            "transaction_id": transaction_id,
        },
        "preservation": {
            "resident_home_unchanged": home_unchanged,
            "credential_marker_unchanged": credential_unchanged,
        },
        "checks": checks,
    }


def write_acceptance_report(path: Path, report: dict[str, Any]) -> None:
    path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def report_comparable_evidence(report: dict[str, Any]) -> dict[str, Any]:
    """Return entrypoint-neutral evidence for CLI and browser API comparison."""
    evidence = dict(report["evidence"])
    evidence.pop("transaction_id", None)
    return {
        "outcome": report["outcome"],
        "target": report["target"],
        "evidence": evidence,
        "preservation": report["preservation"],
        "checks": report["checks"],
    }


TRANSACTION_REPORT_SCHEMA = "vestigia.manager.transaction-acceptance-report.v0.1"


def transaction_acceptance_report(
    case: FreshInstallCase,
    *,
    scenario_id: str,
    entrypoint: str,
    transaction_id: str,
    evidence: dict[str, str | int | bool],
    checks: list[dict[str, Any]],
    unrelated_files_unchanged: bool = True,
) -> dict[str, Any]:
    """Build a path-redacted receipt for a transaction-integrity scenario."""
    home_unchanged = _sha256(case.home_file) == case.home_sha256
    credential_unchanged = _sha256(case.credential_marker) == case.credential_sha256
    complete_checks = [
        *checks,
        {"id": "resident-home-preserved", "passed": home_unchanged},
        {"id": "credential-marker-preserved", "passed": credential_unchanged},
        {"id": "unrelated-files-preserved", "passed": unrelated_files_unchanged},
    ]
    return {
        "schema_version": TRANSACTION_REPORT_SCHEMA,
        "scenario_id": scenario_id,
        "entrypoint": entrypoint,
        "outcome": "passed" if all(item.get("passed") is True for item in complete_checks) else "failed",
        "target": {"suite_id": case.suite_id, "path_shape": "unicode-and-spaces"},
        "evidence": {"transaction_id": transaction_id, "observations": evidence},
        "preservation": {
            "resident_home_unchanged": home_unchanged,
            "credential_marker_unchanged": credential_unchanged,
            "unrelated_files_unchanged": unrelated_files_unchanged,
        },
        "checks": complete_checks,
    }


def write_transaction_acceptance_report(path: Path, report: dict[str, Any]) -> None:
    path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


BROWSER_REPORT_SCHEMA = "vestigia.manager.browser-acceptance-report.v0.1"


def browser_acceptance_report(
    case: FreshInstallCase,
    *,
    plan: dict[str, Any],
    completed_operation: dict[str, Any],
    browser_engine: str,
    api_routes: list[str],
    visible_milestones: list[str],
) -> dict[str, Any]:
    """Build a path-redacted receipt for the rendered Manager browser flow."""
    transaction_id = str(completed_operation.get("transaction_id", ""))
    transaction_dir = case.root / "Recovery" / "transactions" / transaction_id
    acquisition_receipt = json.loads((transaction_dir / "acquisition.json").read_text(encoding="utf-8"))
    installation_receipt = json.loads(
        (transaction_dir / "installation-receipt.json").read_text(encoding="utf-8")
    )
    manifest_summary = validate_manifest_file(case.root / "Config" / "installation.json", case.root)
    scripts_name = "Scripts" if os.name == "nt" else "bin"
    python_name = "python.exe" if os.name == "nt" else "python"
    environment_receipt = installation_receipt.get("environments", [])
    verified_environment_ids = {
        item.get("id")
        for item in environment_receipt
        if isinstance(item, dict) and item.get("status") == "verified"
    }
    runtime_environment_present = all(
        path.is_file()
        for path in (
            case.root / "Runtime" / ".venv" / "pyvenv.cfg",
            case.root / "Runtime" / ".venv" / scripts_name / python_name,
        )
    ) and "runtime" in verified_environment_ids
    mcp_environment_present = all(
        path.is_file()
        for path in (
            case.root / "MCP_Server" / ".venv" / "pyvenv.cfg",
            case.root / "MCP_Server" / ".venv" / scripts_name / python_name,
        )
    ) and "house-mcp" in verified_environment_ids
    home_unchanged = _sha256(case.home_file) == case.home_sha256
    credential_unchanged = _sha256(case.credential_marker) == case.credential_sha256

    required_routes = {
        "GET /api/status",
        "GET /api/catalog",
        "GET /api/plan",
        "POST /api/operations/acquire",
        "GET /api/operations/{id}",
        "POST /api/operations/install",
    }
    required_milestones = {
        "manager-ready",
        "destination-selected",
        "suite-selected",
        "preflight-reviewed",
        "acquisition-confirmation",
        "acquisition-verified",
        "installation-confirmation",
        "installation-complete",
        "software-only-boundary-visible",
    }
    installation_status = completed_operation.get("installation", {}).get("status")
    checks = [
        {"id": "browser-flow-visible", "passed": required_milestones.issubset(set(visible_milestones))},
        {"id": "local-api-routes-exercised", "passed": required_routes.issubset(set(api_routes))},
        {"id": "plan-ready", "passed": plan.get("readiness") == "ready_for_2a3_execution"},
        {"id": "acquisition-verified", "passed": acquisition_receipt.get("status") == "verified"},
        {"id": "installation-verified", "passed": installation_status == "verified" and installation_receipt.get("status") == "verified"},
        {"id": "runtime-environment-present", "passed": runtime_environment_present},
        {"id": "house-mcp-environment-present", "passed": mcp_environment_present},
        {"id": "manifest-software-only", "passed": manifest_summary.get("state") == "software-only"},
        {"id": "resident-home-preserved", "passed": home_unchanged},
        {"id": "credential-marker-preserved", "passed": credential_unchanged},
    ]
    return {
        "schema_version": BROWSER_REPORT_SCHEMA,
        "scenario_id": "fresh-install-browser",
        "entrypoint": "guided-ui-browser",
        "outcome": "passed" if all(item["passed"] for item in checks) else "failed",
        "browser": {"engine": browser_engine},
        "target": {"suite_id": case.suite_id, "path_shape": "unicode-and-spaces"},
        "evidence": {
            "transaction_id": transaction_id,
            "plan_readiness": plan.get("readiness", "unknown"),
            "acquisition_status": acquisition_receipt.get("status", "unknown"),
            "installation_status": installation_status or "unknown",
            "manifest_state": manifest_summary.get("state", "unknown"),
            "api_routes": sorted(set(api_routes)),
            "visible_milestones": sorted(set(visible_milestones)),
        },
        "preservation": {
            "resident_home_unchanged": home_unchanged,
            "credential_marker_unchanged": credential_unchanged,
        },
        "checks": checks,
    }


def write_browser_acceptance_report(path: Path, report: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


BROWSER_FAILURE_REPORT_SCHEMA = "vestigia.manager.browser-failure-acceptance-report.v0.1"


def browser_failure_scenario_report(
    case: FreshInstallCase,
    *,
    scenario_id: str,
    evidence: dict[str, Any],
    checks: list[dict[str, Any]],
) -> dict[str, Any]:
    """Build a path-redacted scenario receipt from explicit safe observations."""
    home_unchanged = _sha256(case.home_file) == case.home_sha256
    credential_unchanged = _sha256(case.credential_marker) == case.credential_sha256
    complete_checks = [
        *checks,
        {"id": "resident-home-preserved", "passed": home_unchanged},
        {"id": "credential-marker-preserved", "passed": credential_unchanged},
    ]
    return {
        "scenario_id": scenario_id,
        "outcome": "passed" if all(item.get("passed") is True for item in complete_checks) else "failed",
        "target": {"suite_id": case.suite_id, "path_shape": "unicode-and-spaces"},
        "evidence": evidence,
        "preservation": {
            "resident_home_unchanged": home_unchanged,
            "credential_marker_unchanged": credential_unchanged,
        },
        "checks": complete_checks,
    }


def browser_failure_matrix_report(scenarios: list[dict[str, Any]]) -> dict[str, Any]:
    """Wrap rendered failure scenarios in the versioned browser receipt contract."""
    return {
        "schema_version": BROWSER_FAILURE_REPORT_SCHEMA,
        "entrypoint": "guided-ui-browser",
        "browser": {"engine": "chromium"},
        "outcome": "passed" if scenarios and all(item.get("outcome") == "passed" for item in scenarios) else "failed",
        "scenarios": scenarios,
    }


def write_browser_failure_report(path: Path, report: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


BROWSER_RECOVERY_REPORT_SCHEMA = "vestigia.manager.browser-recovery-acceptance-report.v0.1"


def browser_recovery_acceptance_report(
    *,
    suite_id: str,
    browser_engine: str,
    evidence: dict[str, Any],
    preservation: dict[str, bool],
    checks: list[dict[str, Any]],
) -> dict[str, Any]:
    """Build a path-redacted receipt from explicit rendered recovery observations."""
    required_preservation = {
        "resident_home_unchanged": preservation.get("resident_home_unchanged") is True,
        "credential_marker_unchanged": preservation.get("credential_marker_unchanged") is True,
        "unrelated_files_unchanged": preservation.get("unrelated_files_unchanged") is True,
        "ambiguous_receipt_unchanged": preservation.get("ambiguous_receipt_unchanged") is True,
    }
    complete_checks = [
        *checks,
        {"id": "resident-home-preserved", "passed": required_preservation["resident_home_unchanged"]},
        {"id": "credential-marker-preserved", "passed": required_preservation["credential_marker_unchanged"]},
        {"id": "unrelated-files-preserved", "passed": required_preservation["unrelated_files_unchanged"]},
        {"id": "ambiguous-receipt-preserved", "passed": required_preservation["ambiguous_receipt_unchanged"]},
    ]
    return {
        "schema_version": BROWSER_RECOVERY_REPORT_SCHEMA,
        "scenario_id": "browser-recovery-and-rediscovery",
        "entrypoint": "guided-ui-browser",
        "browser": {"engine": browser_engine},
        "outcome": "passed" if complete_checks and all(item.get("passed") is True for item in complete_checks) else "failed",
        "target": {"suite_id": suite_id, "path_shape": "unicode-and-spaces"},
        "evidence": evidence,
        "preservation": required_preservation,
        "checks": complete_checks,
    }


def write_browser_recovery_report(path: Path, report: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
