from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

import vestigia_manager.operations as operations
from vestigia_manager.operations import OperationError, OperationRegistry, _receipt_progress


def _plan(root: Path) -> dict:
    return {
        "schema_version": "vestigia.install-plan.v0.1",
        "writes_files": False,
        "executable": False,
        "readiness": "ready_for_2a3_execution",
        "blocking_checks": [],
        "root": {"resolved_path": str(root), "status": "missing"},
        "host": {"system": "Linux", "python": {"version": "3.12.2"}},
        "disk": {"minimum_free_bytes": 1},
        "candidate_sources": {
            "mode": "suite-catalog",
            "status": "pinned",
            "suite_id": "test-suite",
            "catalog_id": "test-catalog",
            "catalog_origin": "bundled:suite-catalog.v0.1.json",
            "components": [{"id": "runtime", "version": "1.0", "commit": "a" * 40}],
        },
    }


def _wait_for(registry: OperationRegistry, operation_id: str, phase: str) -> dict:
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        snapshot = registry.get(operation_id)
        if snapshot["phase"] == phase:
            return snapshot
        time.sleep(0.01)
    raise AssertionError(f"operation did not reach {phase}: {registry.get(operation_id)}")


def _fake_services(monkeypatch, tmp_path, plan):
    calls = {"acquire": 0, "preview": 0, "install": 0}

    def build(_root, *, suite_id, minimum_free_bytes):
        assert suite_id == "test-suite"
        assert minimum_free_bytes == 1
        return plan

    def load_plan(submitted, root):
        assert submitted == plan
        assert root == Path(plan["root"]["resolved_path"])
        return submitted, {"id": "test-suite"}, "bundled:suite-catalog.v0.1.json"

    def acquire(_plan, _root, *, on_transaction_created):
        calls["acquire"] += 1
        transaction = tmp_path / "transaction"
        transaction.mkdir(exist_ok=True)
        receipt_path = transaction / "acquisition.json"
        receipt = {
            "transaction_id": "txn-test",
            "status": "verified",
            "sources": [{"kind": "git-commit", "status": "verified"}],
            "components": [{"id": "runtime", "status": "verified"}],
            "transaction_path": str(transaction),
        }
        receipt_path.write_text(json.dumps(receipt), encoding="utf-8")
        on_transaction_created(receipt_path)
        return receipt

    def preview(_receipt, root):
        calls["preview"] += 1
        return {
            "root": str(root),
            "suite_id": "test-suite",
            "catalog_id": "test-catalog",
            "python_version": "3.12",
            "python_executable": "/python",
            "components": [{"id": "runtime", "version": "1.0", "install_path": "Runtime", "extras": [], "source": "pinned"}],
            "environments": [{"id": "runtime", "path": "Runtime/.venv", "component_ids": ["runtime"]}],
            "network_access": True,
            "manifest_path": str(Path(root) / "Manager" / "installation.json"),
        }

    def apply(receipt, root):
        calls["install"] += 1
        receipt_path = Path(receipt).parent / "installation-receipt.json"
        receipt_path.write_text(json.dumps({
            "status": "verified",
            "current_step": "complete",
            "manifest_written": True,
            "steps": [{"id": "commit-manifest", "status": "passed"}],
        }), encoding="utf-8")
        return {"status": "verified", "target_root": str(root)}

    monkeypatch.setattr(operations, "build_install_plan", build)
    monkeypatch.setattr(operations, "_load_plan_and_suite", load_plan)
    monkeypatch.setattr(operations, "acquire_plan", acquire)
    monkeypatch.setattr(operations, "preview_install", preview)
    monkeypatch.setattr(operations, "apply_acquisition", apply)
    return calls


def test_operation_is_idempotent_and_requires_separate_install_confirmation(monkeypatch, tmp_path) -> None:
    plan = _plan(tmp_path / "VESTIGIA")
    calls = _fake_services(monkeypatch, tmp_path, plan)
    registry = OperationRegistry()
    operation_id = "operation_test_0001"

    first = registry.start_acquisition(operation_id, plan)
    repeated = registry.start_acquisition(operation_id, plan)
    assert first["operation_id"] == repeated["operation_id"] == operation_id
    ready = _wait_for(registry, operation_id, "awaiting_install")
    assert calls["acquire"] == 1
    assert ready["acquisition"]["sources"] == [{"kind": "git-commit", "status": "verified"}]
    assert ready["preview"]["suite_id"] == "test-suite"
    ready["preview"]["suite_id"] = "changed-by-client"
    assert registry.get(operation_id)["preview"]["suite_id"] == "test-suite"

    with pytest.raises(OperationError, match="install preview changed"):
        registry.start_install(operation_id, "0" * 64)
    assert calls["install"] == 0

    started = registry.start_install(operation_id, ready["preview_digest"])
    duplicate = registry.start_install(operation_id, ready["preview_digest"])
    assert started["phase"] in {"installing", "complete"}
    assert duplicate["operation_id"] == operation_id
    complete = _wait_for(registry, operation_id, "complete")
    assert complete["installation"]["manifest_written"] is True
    assert calls["install"] == 1
    assert calls["preview"] >= 2


def test_operation_rejects_a_plan_when_current_catalog_pin_changed(monkeypatch, tmp_path) -> None:
    reviewed = _plan(tmp_path / "VESTIGIA")
    current = _plan(tmp_path / "VESTIGIA")
    current["candidate_sources"]["components"][0]["commit"] = "b" * 40
    monkeypatch.setattr(
        operations,
        "build_install_plan",
        lambda *_args, **_kwargs: current,
    )
    monkeypatch.setattr(
        operations,
        "_load_plan_and_suite",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("stale plan must stop before acquisition")),
    )

    with pytest.raises(OperationError) as error:
        OperationRegistry().start_acquisition("operation_stale_0001", reviewed)
    assert error.value.code == "stale_plan"
    assert error.value.status == 409


def test_install_reconfirmation_is_required_when_effects_preview_changes(monkeypatch, tmp_path) -> None:
    plan = _plan(tmp_path / "VESTIGIA")
    calls = _fake_services(monkeypatch, tmp_path, plan)
    original_preview = operations.preview_install

    def changing_preview(receipt, root):
        preview = original_preview(receipt, root)
        preview["components"][0]["version"] = "1.0" if calls["preview"] == 1 else "1.1"
        return preview

    monkeypatch.setattr(operations, "preview_install", changing_preview)
    registry = OperationRegistry()
    operation_id = "operation_preview_0001"
    registry.start_acquisition(operation_id, plan)
    first_preview = _wait_for(registry, operation_id, "awaiting_install")

    registry.start_install(operation_id, first_preview["preview_digest"])
    refreshed = _wait_for(registry, operation_id, "awaiting_install")
    assert refreshed["preview_digest"] != first_preview["preview_digest"]
    assert refreshed["preview"]["components"][0]["version"] == "1.1"
    assert calls["install"] == 0

    registry.start_install(operation_id, refreshed["preview_digest"])
    _wait_for(registry, operation_id, "complete")
    assert calls["install"] == 1


def test_preview_failure_reports_verified_acquisition_separately(monkeypatch, tmp_path) -> None:
    plan = _plan(tmp_path / "VESTIGIA")
    calls = _fake_services(monkeypatch, tmp_path, plan)

    def unavailable_preview(_receipt, _root):
        raise OSError("private local path detail")

    monkeypatch.setattr(operations, "preview_install", unavailable_preview)
    registry = OperationRegistry()
    operation_id = "operation_previewfail_0001"
    registry.start_acquisition(operation_id, plan)
    failed = _wait_for(registry, operation_id, "install_preview_unavailable")
    assert failed["acquisition"]["status"] == "verified"
    assert "private local path detail" not in failed["message"]
    assert calls["acquire"] == 1
    assert calls["install"] == 0


def test_receipt_projection_does_not_forward_untrusted_detail_fields() -> None:
    progress = _receipt_progress({
        "status": "password=private-value",
        "current_step": "token=private-value",
        "sources": [{"kind": {"secret": "private-value"}, "status": "secret detail"}],
        "components": [{"id": "password=private-value", "status": "secret detail"}],
        "steps": [{"id": "token=private-value", "status": "secret detail"}],
        "errors": [{"message": "private-value"}],
    })
    rendered = json.dumps(progress)
    assert "private-value" not in rendered
    assert progress["sources"] == [{"kind": "source", "status": "unknown"}]
    assert progress["components"] == [{"id": "component", "status": "unknown"}]
    assert progress["steps"] == [{"id": "step", "status": "unknown"}]


def test_one_destination_cannot_start_two_guided_operations(monkeypatch, tmp_path) -> None:
    plan = _plan(tmp_path / "VESTIGIA")
    calls = _fake_services(monkeypatch, tmp_path, plan)
    registry = OperationRegistry()
    registry.start_acquisition("operation_first_0001", plan)
    with pytest.raises(OperationError) as error:
        registry.start_acquisition("operation_second_0002", plan)
    assert error.value.code == "destination_busy"
    assert calls["acquire"] <= 1


def test_destination_discovery_is_read_only_and_survives_registry_restart(monkeypatch, tmp_path) -> None:
    root = tmp_path / "VESTIGIA Home"
    first = OperationRegistry().discover_root(root)
    assert first["state"] == "fresh"
    assert not root.exists()

    transaction_id = "txn-20261227T012345Z-deadbeef"
    receipt_path = root / "Recovery" / "transactions" / transaction_id / "acquisition.json"
    receipt_path.parent.mkdir(parents=True)
    receipt_path.write_text("{}", encoding="utf-8")
    receipt = receipt_path.read_bytes()
    report = {
        "status": "verified",
        "transaction_id": transaction_id,
        "lock": {"state": "absent"},
        "components": [{"id": "runtime", "state": "complete"}],
        "environments": [{"id": "runtime", "state": "usable"}],
        "manifest": "matches_verified_receipt",
        "actions": ["inspect"],
        "blockers": [],
    }
    monkeypatch.setattr(operations, "inspect_recovery", lambda *_args: report)
    monkeypatch.setattr(operations, "_completion_summary", lambda *_args: {
        "verified": True, "components": [{"id": "runtime", "version": "1.0", "path": "Runtime"}],
        "environments": [{"id": "runtime", "path": "Runtime/.venv"}], "software_only": True,
    })

    after_restart = OperationRegistry().discover_root(root)
    assert after_restart["state"] == "transaction_found"
    assert after_restart["transactions"][0]["status"] == "verified"
    assert after_restart["transactions"][0]["completion"]["verified"] is True
    assert receipt_path.read_bytes() == receipt


def test_destination_discovery_preserves_unmanaged_conflicts(tmp_path) -> None:
    root = tmp_path / "existing work"
    root.mkdir()
    marker = root / "keep.txt"
    marker.write_text("operator data", encoding="utf-8")

    report = OperationRegistry().discover_root(root)

    assert report["state"] == "destination_conflict"
    assert report["transactions"] == []
    assert marker.read_text(encoding="utf-8") == "operator data"


def test_completion_summary_projects_only_validated_manifest_facts(monkeypatch, tmp_path) -> None:
    root = tmp_path / "VESTIGIA Home"
    root.mkdir()
    receipt_path = root / "Recovery" / "transactions" / "txn-20261227T012345Z-deadbeef" / "acquisition.json"
    manifest = {
        "release_channel": "development",
        "components": [{
            "id": "runtime",
            "kind": "runtime",
            "version": "1.2.3",
            "install_path": {"kind": "managed", "path": "Runtime"},
        }],
        "environments": [{
            "id": "runtime",
            "path": {"kind": "managed", "path": "Runtime/.venv"},
        }],
    }
    monkeypatch.setattr(operations, "validate_manifest_file", lambda *_args: {"counts": {"homes": 0}, "state": "software-only"})
    monkeypatch.setattr(operations, "_json_file", lambda *_args: manifest)

    completion = operations._completion_summary(root, receipt_path, {"status": "verified"})

    assert completion is not None
    assert completion["verified"] is True
    assert completion["components"] == [{"id": "runtime", "kind": "runtime", "version": "1.2.3", "path": "Runtime"}]
    assert completion["environments"] == [{"id": "runtime", "path": "Runtime/.venv"}]
    assert completion["software_only"] is True
    assert "configured_sections" in completion


def test_discovery_marks_malformed_receipts_for_manual_review(tmp_path) -> None:
    root = tmp_path / "VESTIGIA Home"
    transaction_id = "txn-20261227T012345Z-deadbeef"
    (root / "Recovery" / "transactions" / transaction_id).mkdir(parents=True)

    report = OperationRegistry().discover_root(root)

    assert report["state"] == "transaction_found"
    assert report["transactions"][0]["status"] == "blocked"
    assert report["transactions"][0]["manual_review"] is True
    assert report["transactions"][0]["actions"] == []


def test_discovery_does_not_follow_transaction_directory_symlinks(tmp_path) -> None:
    root = tmp_path / "VESTIGIA Home"
    transactions = root / "Recovery" / "transactions"
    transactions.mkdir(parents=True)
    target = tmp_path / "outside transaction"
    target.mkdir()
    link = transactions / "txn-20261227T012345Z-deadbeef"
    try:
        link.symlink_to(target, target_is_directory=True)
    except OSError:
        pytest.skip("directory symlinks are unavailable on this host")

    report = OperationRegistry().discover_root(root)

    assert report["transactions"][0]["manual_review"] is True
    assert report["transactions"][0]["actions"] == []


def test_discovery_reports_multiple_transactions_without_selecting_one(tmp_path) -> None:
    root = tmp_path / "VESTIGIA Home"
    transactions = root / "Recovery" / "transactions"
    transactions.mkdir(parents=True)
    for transaction_id in ("txn-20261227T012345Z-deadbeef", "txn-20261227T012346Z-feedbeef"):
        (transactions / transaction_id).mkdir()

    report = OperationRegistry().discover_root(root)

    assert report["state"] == "multiple_transactions"
    assert len(report["transactions"]) == 2
    assert all(item["manual_review"] for item in report["transactions"])


def test_recovery_preview_rejects_unauthorized_actions_and_stale_confirmation(monkeypatch, tmp_path) -> None:
    root = tmp_path / "VESTIGIA Home"
    root.mkdir()
    transaction_id = "txn-20261227T012345Z-deadbeef"
    report = {
        "status": "resumable", "transaction_id": transaction_id,
        "lock": {"state": "absent"}, "components": [], "environments": [],
        "manifest": "absent", "actions": ["resume", "inspect"], "blockers": [],
    }
    monkeypatch.setattr(operations, "inspect_recovery", lambda *_args: report)
    monkeypatch.setattr(operations, "_completion_summary", lambda *_args: None)
    performed = []
    monkeypatch.setattr(operations, "perform_recovery", lambda *_args: performed.append("write"))

    registry = OperationRegistry()
    preview = registry.preview_recovery(root, transaction_id, "resume")
    with pytest.raises(OperationError) as unauthorized:
        registry.preview_recovery(root, transaction_id, "rollback")
    assert unauthorized.value.code == "recovery_action_unavailable"
    with pytest.raises(OperationError) as malformed:
        registry.preview_recovery(root, transaction_id, {"action": "resume"})
    assert malformed.value.code == "invalid_recovery_action"

    report["components"] = [{"id": "runtime", "state": "partial_owned"}]
    with pytest.raises(OperationError) as stale:
        registry.start_recovery("operation_stale_recovery_01", root, transaction_id, "resume", preview["preview_digest"])
    assert stale.value.code == "recovery_preview_changed"
    assert performed == []


def test_recovery_confirmation_runs_once_and_duplicate_returns_same_operation(monkeypatch, tmp_path) -> None:
    root = tmp_path / "VESTIGIA Home"
    root.mkdir()
    transaction_id = "txn-20261227T012345Z-deadbeef"
    report = {
        "status": "resumable", "transaction_id": transaction_id,
        "lock": {"state": "absent"}, "components": [], "environments": [],
        "manifest": "absent", "actions": ["resume", "inspect"], "blockers": [],
    }
    calls = []
    monkeypatch.setattr(operations, "inspect_recovery", lambda *_args: report)
    monkeypatch.setattr(operations, "_completion_summary", lambda *_args: None)

    def perform(action, *_args):
        calls.append(action)
        report["status"] = "verified"
        report["actions"] = ["inspect"]

    monkeypatch.setattr(operations, "perform_recovery", perform)
    registry = OperationRegistry()
    preview = registry.preview_recovery(root, transaction_id, "resume")
    operation_id = "operation_recovery_once_01"
    started = registry.start_recovery(operation_id, root, transaction_id, "resume", preview["preview_digest"])
    assert started["phase"] == "recovering"

    deadline = time.monotonic() + 3
    while time.monotonic() < deadline and registry.get(operation_id)["phase"] == "recovering":
        time.sleep(0.01)
    complete = registry.get(operation_id)
    duplicate = registry.start_recovery(operation_id, root, transaction_id, "resume", preview["preview_digest"])
    assert complete["phase"] == "recovery_complete"
    assert duplicate["phase"] == "recovery_complete"
    assert calls == ["resume"]

