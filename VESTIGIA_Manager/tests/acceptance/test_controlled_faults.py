from __future__ import annotations

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from vestigia_manager import acquisition, discovery, installation, planning, recovery
from vestigia_manager.catalog import validate_catalog

from .harness import FaultInjection, build_fresh_install_case, install_offline_doubles


def _ready_plan(case) -> dict:
    plan = planning.build_install_plan(
        case.root,
        suite_id=case.suite_id,
        catalog_path=case.catalog_path,
        minimum_free_bytes=1,
    )
    assert plan["readiness"] == "ready_for_2a3_execution"
    assert not case.root.exists()
    return plan


def _acquisition_receipt(case) -> tuple[Path, dict]:
    paths = list((case.root / "Recovery" / "transactions").glob("*/acquisition.json"))
    assert len(paths) == 1
    path = paths[0]
    return path, json.loads(path.read_text(encoding="utf-8"))


def _assert_external_fixtures_unchanged(case) -> None:
    assert hashlib.sha256(case.home_file.read_bytes()).hexdigest() == case.home_sha256
    assert hashlib.sha256(case.credential_marker.read_bytes()).hexdigest() == case.credential_sha256


def test_unavailable_source_preserves_failed_acquisition_receipt(monkeypatch, tmp_path) -> None:
    case = build_fresh_install_case(tmp_path / "network unavailable")
    install_offline_doubles(monkeypatch, case, fault=FaultInjection(network_unavailable=True))

    with pytest.raises(acquisition.AcquisitionError, match="transaction receipt"):
        acquisition.acquire_plan(_ready_plan(case), case.root)

    receipt_path, receipt = _acquisition_receipt(case)
    assert receipt["status"] == "failed"
    assert receipt["errors"][-1]["message"] == "simulated source network unavailable"
    assert receipt_path.with_name("plan.json").is_file()
    assert not list(receipt_path.parent.glob("sources/*.archive"))
    assert not list(receipt_path.parent.glob("staged/*"))
    _assert_external_fixtures_unchanged(case)


def test_interrupted_release_download_removes_partial_archive_and_keeps_receipt(monkeypatch, tmp_path) -> None:
    case = build_fresh_install_case(tmp_path / "interrupted download")
    digest = hashlib.sha256(case.source_archive.read_bytes()).hexdigest()
    release = {
        "kind": "release",
        "url": "https://example.com/acceptance-fixture.tar",
        "sha256": digest,
    }
    for component in case.catalog["suites"][0]["components"]:
        component["source"] = release
    validate_catalog(case.catalog)
    install_offline_doubles(
        monkeypatch,
        case,
        fault=FaultInjection(download_interrupt_after_bytes=19),
    )

    with pytest.raises(acquisition.AcquisitionError, match="transaction receipt"):
        acquisition.acquire_plan(_ready_plan(case), case.root)

    _receipt_path, receipt = _acquisition_receipt(case)
    assert receipt["status"] == "failed"
    assert "download failed" in receipt["errors"][-1]["message"]
    assert receipt["sources"][0]["status"] == "acquiring"
    assert not Path(receipt["sources"][0]["archive_path"]).exists()
    _assert_external_fixtures_unchanged(case)


def test_insufficient_disk_preflight_blocks_before_creating_installation_root(monkeypatch, tmp_path) -> None:
    case = build_fresh_install_case(tmp_path / "low disk")
    monkeypatch.setattr(
        discovery.shutil,
        "disk_usage",
        lambda _path: SimpleNamespace(total=1024, used=1024, free=0),
    )

    plan = planning.build_install_plan(
        case.root,
        suite_id=case.suite_id,
        catalog_path=case.catalog_path,
        minimum_free_bytes=1,
    )

    assert plan["readiness"] == "blocked"
    assert "disk-space" in plan["blocking_checks"]
    assert plan["disk"]["free_bytes"] == 0
    assert not case.root.exists()
    _assert_external_fixtures_unchanged(case)


def test_environment_preparation_interruption_keeps_recoverable_transaction(monkeypatch, tmp_path) -> None:
    case = build_fresh_install_case(tmp_path / "preparation interrupted")
    labels = install_offline_doubles(
        monkeypatch,
        case,
        fault=FaultInjection(
            environment_preparation_interruption="simulated environment preparation interruption"
        ),
    )
    acquisition_result = acquisition.acquire_plan(_ready_plan(case), case.root)
    acquisition_path = Path(acquisition_result["transaction_path"]) / "acquisition.json"

    with pytest.raises(installation.InstallationError, match="environment preparation interruption"):
        installation.apply_acquisition(acquisition_path, case.root)

    installation_path = acquisition_path.with_name("installation-receipt.json")
    failed = json.loads(installation_path.read_text(encoding="utf-8"))
    assert failed["status"] == "failed"
    assert failed["current_step"] == "prepare-environments"
    assert failed["steps"][-1]["status"] == "failed"
    assert failed["errors"][-1]["message"].endswith(
        "simulated environment preparation interruption"
    )
    assert json.loads(acquisition_path.read_text(encoding="utf-8"))["status"] == "verified"
    assert not (case.root / "Config" / "installation.json").exists()
    assert not (case.root / "Runtime" / ".venv").exists()
    assert labels[0] == "Runtime and standalone MCP environment preparation"
    report = recovery.inspect_recovery(acquisition_path, case.root)
    assert report["status"] == "resumable"
    assert "resume" in report["actions"]
    _assert_external_fixtures_unchanged(case)
