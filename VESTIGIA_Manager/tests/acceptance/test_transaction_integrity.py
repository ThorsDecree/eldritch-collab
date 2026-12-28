from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from vestigia_manager import acquisition, installation, operations, planning, recovery
from vestigia_manager.operations import OperationError, OperationRegistry

from .harness import (
    FaultInjection,
    FreshInstallCase,
    build_fresh_install_case,
    install_offline_doubles,
    transaction_acceptance_report,
    write_transaction_acceptance_report,
)


def _ready_plan(case: FreshInstallCase) -> dict[str, Any]:
    plan = planning.build_install_plan(
        case.root,
        suite_id=case.suite_id,
        catalog_path=case.catalog_path,
        minimum_free_bytes=1,
    )
    assert plan["readiness"] == "ready_for_2a3_execution"
    assert not case.root.exists()
    return plan


def _acquire(case: FreshInstallCase) -> Path:
    result = acquisition.acquire_plan(_ready_plan(case), case.root)
    return Path(result["transaction_path"]) / "acquisition.json"


def _wait_for_operation(
    registry: OperationRegistry,
    operation_id: str,
    expected: str,
) -> dict[str, Any]:
    deadline = time.monotonic() + 10
    snapshot: dict[str, Any] = {}
    while time.monotonic() < deadline:
        snapshot = registry.get(operation_id)
        if snapshot.get("phase") == expected:
            return snapshot
        if snapshot.get("phase") in {
            "acquisition_failed",
            "install_preview_unavailable",
            "installation_failed",
            "recovery_failed",
        }:
            pytest.fail(f"guided operation stopped at {snapshot['phase']}")
        time.sleep(0.01)
    pytest.fail(f"guided operation did not reach {expected}: {snapshot.get('phase', 'unknown')}")


def _use_synthetic_catalog_for_guided_plan(monkeypatch, case: FreshInstallCase) -> None:
    def build_current(root, *, suite_id: str, minimum_free_bytes: int | None = None):
        return planning.build_install_plan(
            root,
            suite_id=suite_id,
            catalog_path=case.catalog_path,
            minimum_free_bytes=minimum_free_bytes,
        )

    monkeypatch.setattr(operations, "build_install_plan", build_current)


def _write_report(
    case: FreshInstallCase,
    *,
    scenario_id: str,
    entrypoint: str,
    transaction_id: str,
    evidence: dict[str, str | int | bool],
    checks: list[dict[str, Any]],
    unrelated_files_unchanged: bool = True,
) -> dict[str, Any]:
    report = transaction_acceptance_report(
        case,
        scenario_id=scenario_id,
        entrypoint=entrypoint,
        transaction_id=transaction_id,
        evidence=evidence,
        checks=checks,
        unrelated_files_unchanged=unrelated_files_unchanged,
    )
    report_path = case.workspace / f"{scenario_id}-acceptance-report.json"
    write_transaction_acceptance_report(report_path, report)
    assert json.loads(report_path.read_text(encoding="utf-8")) == report
    serialized = report_path.read_text(encoding="utf-8")
    assert str(case.home_file) not in serialized
    assert str(case.credential_marker) not in serialized
    assert report["outcome"] == "passed"
    return report


def test_fresh_manager_process_rediscovers_and_resumes_durable_transaction(monkeypatch, tmp_path) -> None:
    case = build_fresh_install_case(tmp_path / "restart recovery")
    install_offline_doubles(
        monkeypatch,
        case,
        fault=FaultInjection(installation_interrupt_after_checkpoint="copy-components"),
    )
    acquisition_path = _acquire(case)

    with pytest.raises(KeyboardInterrupt):
        installation.apply_acquisition(acquisition_path, case.root)

    installation_path = acquisition_path.with_name("installation-receipt.json")
    interrupted = json.loads(installation_path.read_text(encoding="utf-8"))
    assert interrupted["status"] == "failed"
    assert interrupted["current_step"] == "copy-components"
    assert interrupted["steps"][-1]["status"] == "passed"

    source_root = Path(__file__).resolve().parents[2] / "src"
    script = r'''
import json, os, sys
from pathlib import Path
from vestigia_manager import installation, recovery
from vestigia_manager.operations import OperationRegistry

root = Path(sys.argv[1])
acquisition_path = Path(sys.argv[2])

def run_synthetic_command(command, *, cwd, label, timeout):
    del cwd, label, timeout
    if "--runtime-root" not in command:
        return
    runtime_root = Path(command[command.index("--runtime-root") + 1])
    mcp_root = Path(command[command.index("--mcp-root") + 1])
    scripts_name = "Scripts" if os.name == "nt" else "bin"
    suffix = ".exe" if os.name == "nt" else ""
    for package_root in (runtime_root, mcp_root):
        environment = package_root / ".venv"
        scripts = environment / scripts_name
        scripts.mkdir(parents=True)
        (environment / "pyvenv.cfg").write_text("home = synthetic acceptance interpreter\\n", encoding="utf-8")
        (scripts / ("python.exe" if os.name == "nt" else "python")).write_bytes(b"synthetic interpreter")
        (scripts / f"vestigia-mcp{suffix}").write_bytes(b"synthetic entry point")
        if package_root == runtime_root:
            (scripts / f"vestigia{suffix}").write_bytes(b"synthetic entry point")

installation._run_command = run_synthetic_command
discovered = OperationRegistry().discover_root(root)
resumed = recovery.perform_recovery("resume", acquisition_path, root)
print(json.dumps({
    "discovered": discovered,
    "resumed": {"status": resumed["status"], "transaction_id": resumed["transaction_id"]},
}))
'''
    child = subprocess.run(
        [sys.executable, "-c", script, str(case.root), str(acquisition_path)],
        cwd=source_root,
        capture_output=True,
        text=True,
        check=True,
        timeout=15,
    )
    child_result = json.loads(child.stdout)
    discovered = child_result["discovered"]
    assert discovered["state"] == "transaction_found"
    assert discovered["active_transaction_count"] == 1
    transaction = discovered["transactions"][0]
    assert transaction["status"] == "resumable"
    assert "resume" in transaction["actions"]
    assert "rollback" in transaction["actions"]

    resumed = child_result["resumed"]
    assert resumed["status"] == "verified"
    assert recovery.inspect_recovery(acquisition_path, case.root)["status"] == "verified"
    manifest = json.loads((case.root / "Config" / "installation.json").read_text(encoding="utf-8"))
    assert manifest["homes"] == []
    assert manifest["deployments"] == []
    assert manifest["runtime_instances"] == []

    _write_report(
        case,
        scenario_id="restart-resume",
        entrypoint="fresh-manager-process",
        transaction_id=interrupted["transaction_id"],
        evidence={
            "status_after_restart": transaction["status"],
            "recovery_actions_after_restart": len(transaction["actions"]),
            "final_status": resumed["status"],
        },
        checks=[
            {"id": "durable-receipt-rediscovered", "passed": transaction["status"] == "resumable"},
            {"id": "resume-receipt-backed", "passed": resumed["status"] == "verified"},
            {"id": "software-only-manifest", "passed": not manifest["homes"] and not manifest["deployments"]},
        ],
    )


def test_repeated_guided_confirmation_executes_one_transaction(monkeypatch, tmp_path) -> None:
    case = build_fresh_install_case(tmp_path / "repeated confirmation")
    labels = install_offline_doubles(monkeypatch, case)
    _use_synthetic_catalog_for_guided_plan(monkeypatch, case)
    plan = _ready_plan(case)
    registry = OperationRegistry()
    operation_id = "welcome_home_repeat_confirm_01"

    registry.start_acquisition(operation_id, plan)
    duplicate_acquisition = registry.start_acquisition(operation_id, plan)
    assert duplicate_acquisition["operation_id"] == operation_id
    awaiting = _wait_for_operation(registry, operation_id, "awaiting_install")
    preview_digest = awaiting["preview_digest"]

    first_confirmation = registry.start_install(operation_id, preview_digest)
    second_confirmation = registry.start_install(operation_id, preview_digest)
    assert first_confirmation["operation_id"] == operation_id
    assert second_confirmation["operation_id"] == operation_id
    completed = _wait_for_operation(registry, operation_id, "complete")

    transaction_dirs = list((case.root / "Recovery" / "transactions").iterdir())
    receipts = list(case.root.glob("Recovery/transactions/*/installation-receipt.json"))
    assert len(transaction_dirs) == 1
    assert len(receipts) == 1
    assert json.loads(receipts[0].read_text(encoding="utf-8"))["status"] == "verified"
    assert labels.count("Runtime and standalone MCP environment preparation") == 1

    _write_report(
        case,
        scenario_id="duplicate-confirmation",
        entrypoint="guided-operation-api",
        transaction_id=completed["transaction_id"],
        evidence={
            "acquisition_submissions": 2,
            "install_confirmations": 2,
            "transaction_count": len(transaction_dirs),
            "environment_preparations": labels.count("Runtime and standalone MCP environment preparation"),
            "final_status": completed["phase"],
        },
        checks=[
            {"id": "one-transaction", "passed": len(transaction_dirs) == 1},
            {"id": "one-install-execution", "passed": labels.count("Runtime and standalone MCP environment preparation") == 1},
            {"id": "verified-receipt", "passed": completed["phase"] == "complete"},
        ],
    )


def test_changed_install_preview_rejects_stale_confirmation(monkeypatch, tmp_path) -> None:
    case = build_fresh_install_case(tmp_path / "changed preview")
    labels = install_offline_doubles(monkeypatch, case)
    _use_synthetic_catalog_for_guided_plan(monkeypatch, case)
    registry = OperationRegistry()
    operation_id = "welcome_home_changed_preview_01"

    registry.start_acquisition(operation_id, _ready_plan(case))
    awaiting = _wait_for_operation(registry, operation_id, "awaiting_install")
    stale_digest = awaiting["preview_digest"]
    original_preview = operations.preview_install

    def changed_preview(receipt_path, root):
        preview = original_preview(receipt_path, root)
        preview["network_access"] = False
        return preview

    monkeypatch.setattr(operations, "preview_install", changed_preview)
    registry.start_install(operation_id, stale_digest)
    refreshed = _wait_for_operation(registry, operation_id, "awaiting_install")
    assert refreshed["preview_digest"] != stale_digest
    assert "preview changed" in refreshed["message"].lower()

    with pytest.raises(OperationError) as raised:
        registry.start_install(operation_id, stale_digest)
    assert raised.value.code == "preview_changed"
    assert not list(case.root.glob("Recovery/transactions/*/installation-receipt.json"))
    assert labels == []

    _write_report(
        case,
        scenario_id="stale-preview",
        entrypoint="guided-operation-api",
        transaction_id=refreshed["transaction_id"],
        evidence={
            "stale_confirmation_rejected": raised.value.code == "preview_changed",
            "preview_digest_changed": refreshed["preview_digest"] != stale_digest,
            "install_started": False,
        },
        checks=[
            {"id": "changed-preview-reissued", "passed": refreshed["preview_digest"] != stale_digest},
            {"id": "stale-confirmation-rejected", "passed": raised.value.code == "preview_changed"},
            {"id": "no-install-receipt", "passed": not list(case.root.glob("Recovery/transactions/*/installation-receipt.json"))},
        ],
    )


def test_unrelated_file_blocks_rollback_and_remains_unchanged(monkeypatch, tmp_path) -> None:
    case = build_fresh_install_case(tmp_path / "unrelated file")
    install_offline_doubles(
        monkeypatch,
        case,
        fault=FaultInjection(environment_preparation_interruption="synthetic interrupted preparation"),
    )
    acquisition_path = _acquire(case)
    with pytest.raises(installation.InstallationError):
        installation.apply_acquisition(acquisition_path, case.root)

    unrelated = case.root / "Runtime" / "operator-notes.md"
    unrelated.write_text("preserve this unrelated destination file\n", encoding="utf-8")
    before = hashlib.sha256(unrelated.read_bytes()).hexdigest()
    inspected = recovery.inspect_recovery(acquisition_path, case.root)
    assert inspected["status"] == "blocked"
    assert "rollback" not in inspected["actions"]

    with pytest.raises(installation.InstallationError, match="changed or unsafe files"):
        recovery.perform_recovery("rollback", acquisition_path, case.root)

    assert hashlib.sha256(unrelated.read_bytes()).hexdigest() == before
    assert (case.root / "Runtime" / "src" / "pyproject.toml").is_file() or (
        case.root / "Runtime" / "pyproject.toml"
    ).is_file()
    _write_report(
        case,
        scenario_id="unrelated-files",
        entrypoint="recovery-api",
        transaction_id=json.loads(acquisition_path.read_text(encoding="utf-8"))["transaction_id"],
        evidence={
            "recovery_status": inspected["status"],
            "rollback_offered": "rollback" in inspected["actions"],
            "rollback_refused": True,
        },
        checks=[
            {"id": "unsafe-rollback-withheld", "passed": "rollback" not in inspected["actions"]},
            {"id": "unrelated-file-preserved", "passed": hashlib.sha256(unrelated.read_bytes()).hexdigest() == before},
        ],
    )


def test_ambiguous_environment_ownership_is_preserved(monkeypatch, tmp_path) -> None:
    case = build_fresh_install_case(tmp_path / "ambiguous ownership")
    labels = install_offline_doubles(monkeypatch, case)
    acquisition_path = _acquire(case)
    original_copy_sources = installation._copy_sources
    environment_marker = case.root / "Runtime" / ".venv" / "operator-data.txt"

    def copy_then_create_ambiguous_environment(selected, receipt, receipt_path):
        original_copy_sources(selected, receipt, receipt_path)
        environment_marker.parent.mkdir()
        environment_marker.write_text("operator-owned synthetic data\n", encoding="utf-8")

    monkeypatch.setattr(installation, "_copy_sources", copy_then_create_ambiguous_environment)
    with pytest.raises(installation.InstallationError, match="appeared before this transaction recorded ownership"):
        installation.apply_acquisition(acquisition_path, case.root)

    inspected = recovery.inspect_recovery(acquisition_path, case.root)
    runtime_environment = next(item for item in inspected["environments"] if item["id"] == "runtime")
    assert runtime_environment["state"] == "unowned"
    assert inspected["status"] == "blocked"
    assert inspected["actions"] == ["inspect"]
    marker_before = hashlib.sha256(environment_marker.read_bytes()).hexdigest()

    with pytest.raises(installation.InstallationError, match="not proven transaction-owned"):
        recovery.perform_recovery("rollback", acquisition_path, case.root)

    assert hashlib.sha256(environment_marker.read_bytes()).hexdigest() == marker_before
    assert labels == []
    _write_report(
        case,
        scenario_id="ambiguous-ownership",
        entrypoint="recovery-api",
        transaction_id=json.loads(acquisition_path.read_text(encoding="utf-8"))["transaction_id"],
        evidence={
            "recovery_status": inspected["status"],
            "environment_state": runtime_environment["state"],
            "rollback_offered": "rollback" in inspected["actions"],
        },
        checks=[
            {"id": "ambiguous-ownership-blocked", "passed": runtime_environment["state"] == "unowned"},
            {"id": "rollback-not-offered", "passed": "rollback" not in inspected["actions"]},
            {"id": "operator-data-preserved", "passed": hashlib.sha256(environment_marker.read_bytes()).hexdigest() == marker_before},
        ],
    )
