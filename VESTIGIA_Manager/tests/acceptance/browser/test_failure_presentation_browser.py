from __future__ import annotations

import hashlib
import json
import os
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlsplit

import pytest

from vestigia_manager import discovery, operations, planning, ui
from vestigia_manager.catalog import validate_catalog
from vestigia_manager.ui import create_ui_server

from ..harness import (
    FaultInjection,
    FreshInstallCase,
    browser_failure_matrix_report,
    browser_failure_scenario_report,
    build_fresh_install_case,
    install_offline_doubles,
    write_browser_failure_report,
)


pytestmark = pytest.mark.browser_acceptance


def _api_route(request: object) -> str:
    method = str(getattr(request, "method"))
    path = urlsplit(str(getattr(request, "url"))).path
    if path.startswith("/api/operations/") and path not in {
        "/api/operations/acquire",
        "/api/operations/install",
    }:
        path = "/api/operations/{id}"
    return f"{method} {path}"


def _patch_browser_fixture(
    monkeypatch: pytest.MonkeyPatch,
    case: FreshInstallCase,
    *,
    fault: FaultInjection | None = None,
) -> None:
    install_offline_doubles(monkeypatch, case, fault=fault)
    origin = str(case.catalog_path.resolve())
    monkeypatch.setattr(ui, "load_catalog", lambda _path=None: (case.catalog, origin))
    monkeypatch.setattr(ui, "build_install_plan", planning.build_install_plan)
    monkeypatch.setattr(operations, "build_install_plan", planning.build_install_plan)


def _prepare_interrupted_release(case: FreshInstallCase) -> None:
    digest = hashlib.sha256(case.source_archive.read_bytes()).hexdigest()
    source = {
        "kind": "release",
        "url": "https://example.com/acceptance-fixture.tar",
        "sha256": digest,
    }
    for component in case.catalog["suites"][0]["components"]:
        component["source"] = source
    validate_catalog(case.catalog)
    case.catalog_path.write_text(json.dumps(case.catalog, indent=2) + "\n", encoding="utf-8")


def _walk_to_review(page: Any, case: FreshInstallCase, threshold: str) -> list[dict[str, Any]]:
    plans: list[dict[str, Any]] = []

    def record_response(response: object) -> None:
        request = getattr(response, "request")
        if _api_route(request) == "GET /api/plan" and int(getattr(response, "status")) == 200:
            plans.append(getattr(response, "json")())

    page.on("response", record_response)
    page.locator("#start-guided-plan").click()
    page.get_by_role("button", name="Choose destination").click()
    page.locator("#wizard-root").fill(str(case.root))
    page.get_by_role("button", name="Choose suite").click()
    suite = page.locator('input[name="wizard-suite"]')
    suite.check()
    page.get_by_role("button", name="Continue to preflight").click()
    page.locator("#wizard-threshold").fill(threshold)
    page.get_by_role("button", name="Check this plan").click()
    page.get_by_role("button", name="Review plan").click()
    return plans


def _receipt_paths(case: FreshInstallCase) -> list[Path]:
    transaction_root = case.root / "Recovery" / "transactions"
    if not transaction_root.is_dir():
        return []
    return sorted(transaction_root.glob("*/acquisition.json"))


def _run_scenario(
    browser: Any,
    monkeypatch: pytest.MonkeyPatch,
    workspace: Path,
    scenario_id: str,
) -> dict[str, Any]:
    case = build_fresh_install_case(workspace / scenario_id)
    fault: FaultInjection | None = None
    if scenario_id == "disk-space-blocked":
        monkeypatch.setattr(
            discovery.shutil,
            "disk_usage",
            lambda _path: SimpleNamespace(total=1024, used=1024, free=0),
        )
    elif scenario_id == "source-network-unavailable":
        fault = FaultInjection(network_unavailable=True)
    elif scenario_id == "source-download-interrupted":
        _prepare_interrupted_release(case)
        fault = FaultInjection(download_interrupt_after_bytes=19)
    elif scenario_id == "environment-preparation-interrupted":
        fault = FaultInjection(
            environment_preparation_interruption="simulated environment preparation interruption"
        )
    else:
        raise ValueError(f"unknown browser failure scenario: {scenario_id}")

    _patch_browser_fixture(monkeypatch, case, fault=fault)
    server = create_ui_server()
    thread = threading.Thread(
        target=server.serve_forever,
        kwargs={"poll_interval": 0.01},
        daemon=True,
    )
    thread.start()
    api_routes: list[str] = []
    api_statuses: list[tuple[str, int]] = []
    snapshots: list[dict[str, Any]] = []
    visible: list[str] = []
    page = browser.new_page()
    page.on(
        "request",
        lambda request: api_routes.append(_api_route(request))
        if _api_route(request).startswith(("GET /api/", "POST /api/"))
        else None,
    )

    def record_response(response: object) -> None:
        request = getattr(response, "request")
        route = _api_route(request)
        status = int(getattr(response, "status"))
        if route.startswith(("GET /api/", "POST /api/")):
            api_statuses.append((route, status))
        if route in {
            "GET /api/operations/{id}",
            "POST /api/operations/acquire",
            "POST /api/operations/install",
        } and status in {200, 202}:
            snapshots.append(getattr(response, "json")())

    page.on("response", record_response)
    try:
        page.goto(
            f"{server.origin}/#session={server.session_token}",
            wait_until="domcontentloaded",
        )
        from playwright.sync_api import expect

        expect(page.locator("#connection-state")).to_contain_text("Connected", timeout=10_000)
        visible.append("manager-ready")
        plan_responses = _walk_to_review(page, case, "0.1")
        plan = plan_responses[-1] if plan_responses else {}
        transaction_id: str | None = None
        acquisition_status: str | None = None
        installation_status: str | None = None
        operation_phase: str | None = None
        source_archive_removed: bool | None = None
        manifest_committed = (case.root / "Config" / "installation.json").is_file()

        if scenario_id == "disk-space-blocked":
            expect(page.get_by_text("Cannot proceed safely yet", exact=True)).to_be_visible()
            expect(
                page.get_by_text(
                    "Next: Choose a destination with enough free space for the threshold you supplied.",
                    exact=True,
                )
            ).to_be_visible()
            expect(page.locator("#confirm-acquisition")).to_be_disabled()
            expect(page.get_by_role("button", name="Acquire pinned sources")).to_be_disabled()
            visible.extend(("disk-block-explained", "acquisition-blocked"))
            acquisition_files = _receipt_paths(case)
            checks = [
                {"id": "preflight-reported-blocked", "passed": plan.get("readiness") == "blocked"},
                {"id": "disk-space-next-step-visible", "passed": "disk-space" in plan.get("blocking_checks", [])},
                {"id": "acquisition-control-disabled", "passed": page.locator("#confirm-acquisition").is_disabled()},
                {"id": "no-acquisition-request", "passed": "POST /api/operations/acquire" not in api_routes},
                {"id": "no-destination-transaction-created", "passed": not case.root.exists() and not acquisition_files},
                {"id": "manager-api-responses-successful", "passed": all(status == 200 for _route, status in api_statuses)},
            ]
        else:
            expect(page.get_by_text("Ready to acquire sources", exact=True)).to_be_visible()
            visible.extend(("preflight-ready", "acquisition-confirmation"))
            page.locator("#confirm-acquisition").check()
            page.get_by_role("button", name="Acquire pinned sources").click()
            if scenario_id == "environment-preparation-interrupted":
                expect(
                    page.get_by_text("Sources are ready for your review", exact=True)
                ).to_be_visible(timeout=30_000)
                visible.append("acquisition-verified")
                page.locator("#confirm-install").check()
                page.get_by_role("button", name="Install verified suite").click()
                expect(page.get_by_role("heading", name="Installation stopped")).to_be_visible(timeout=30_000)
                visible.append("installation-failure-visible")
            else:
                expect(page.get_by_role("heading", name="Source acquisition stopped")).to_be_visible(timeout=30_000)
                expect(
                    page.get_by_text(
                        "The pinned source could not be downloaded. Check your network connection and source availability, then review the saved transaction before choosing another action.",
                        exact=True,
                    )
                ).to_be_visible()
                visible.append("acquisition-failure-visible")
                visible.append("source-retrieval-guidance-visible")

            expect(
                page.get_by_text(
                    "No automatic retry, resume, rollback, or cleanup was run. Review the transaction before choosing another action.",
                    exact=True,
                )
            ).to_be_visible()
            visible.append("no-automatic-recovery-explained")
            operation_phase = snapshots[-1].get("phase") if snapshots else None
            acquisition_files = _receipt_paths(case)
            acquisition_receipt: dict[str, Any] = {}
            installation_receipt: dict[str, Any] = {}
            if len(acquisition_files) == 1:
                acquisition_receipt = json.loads(acquisition_files[0].read_text(encoding="utf-8"))
                transaction_id = str(acquisition_receipt.get("transaction_id") or "") or None
                acquisition_status = acquisition_receipt.get("status")
                source_receipts = acquisition_receipt.get("sources", [])
                if source_receipts and isinstance(source_receipts[0], dict):
                    archive_path_value = source_receipts[0].get("archive_path")
                    if isinstance(archive_path_value, str) and archive_path_value:
                        source_archive_removed = not Path(archive_path_value).exists()
                installation_path = acquisition_files[0].with_name("installation-receipt.json")
                if installation_path.is_file():
                    installation_receipt = json.loads(installation_path.read_text(encoding="utf-8"))
                    installation_status = installation_receipt.get("status")

            if scenario_id == "source-network-unavailable":
                checks = [
                    {"id": "failure-phase-visible", "passed": operation_phase == "acquisition_failed"},
                    {"id": "failed-acquisition-receipt-preserved", "passed": acquisition_status == "failed"},
                    {"id": "source-archive-not-created", "passed": source_archive_removed is True},
                    {"id": "network-next-step-visible", "passed": "source-retrieval-guidance-visible" in visible},
                    {"id": "no-automatic-recovery-offered", "passed": "no-automatic-recovery-explained" in visible},
                ]
            elif scenario_id == "source-download-interrupted":
                checks = [
                    {"id": "failure-phase-visible", "passed": operation_phase == "acquisition_failed"},
                    {"id": "failed-acquisition-receipt-preserved", "passed": acquisition_status == "failed"},
                    {"id": "partial-source-archive-removed", "passed": source_archive_removed is True},
                    {"id": "download-next-step-visible", "passed": "source-retrieval-guidance-visible" in visible},
                    {"id": "installation-not-started", "passed": not (case.root / "Config" / "installation.json").exists()},
                    {"id": "no-automatic-recovery-offered", "passed": "no-automatic-recovery-explained" in visible},
                ]
            else:
                checks = [
                    {"id": "failure-phase-visible", "passed": operation_phase == "installation_failed"},
                    {"id": "acquisition-receipt-verified", "passed": acquisition_status == "verified"},
                    {
                        "id": "failed-preparation-receipt-preserved",
                        "passed": installation_status == "failed"
                        and installation_receipt.get("current_step") == "prepare-environments",
                    },
                    {"id": "software-manifest-not-committed", "passed": not manifest_committed},
                    {
                        "id": "environments-not-created",
                        "passed": not (case.root / "Runtime" / ".venv").exists()
                        and not (case.root / "MCP_Server" / ".venv").exists(),
                    },
                    {"id": "no-automatic-recovery-offered", "passed": "no-automatic-recovery-explained" in visible},
                ]

        evidence = {
            "transaction_id": transaction_id,
            "plan_readiness": plan.get("readiness", "unknown"),
            "blocking_checks": sorted(plan.get("blocking_checks", [])),
            "operation_phase": operation_phase,
            "acquisition_status": acquisition_status,
            "installation_status": installation_status,
            "partial_archive_removed": source_archive_removed,
            "manifest_committed": manifest_committed,
            "api_routes": sorted(set(api_routes)),
            "visible_milestones": sorted(set(visible)),
        }
        return browser_failure_scenario_report(
            case,
            scenario_id=scenario_id,
            evidence=evidence,
            checks=checks,
        )
    finally:
        page.close()
        server.shutdown()
        thread.join(timeout=2)
        server.server_close()


def test_rendered_browser_explains_failure_states_and_preserves_receipts(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    if os.environ.get("VESTIGIA_MANAGER_BROWSER_ACCEPTANCE") != "1":
        pytest.skip("run only in the dedicated Manager Chromium acceptance job")

    from playwright.sync_api import sync_playwright

    scenarios: list[dict[str, Any]] = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            for scenario_id in (
                "disk-space-blocked",
                "source-network-unavailable",
                "source-download-interrupted",
                "environment-preparation-interrupted",
            ):
                with monkeypatch.context() as scenario_patch:
                    scenarios.append(
                        _run_scenario(
                            browser,
                            scenario_patch,
                            tmp_path,
                            scenario_id,
                        )
                    )
        finally:
            browser.close()

    report = browser_failure_matrix_report(scenarios)
    report_path = Path(
        os.environ.get(
            "VESTIGIA_MANAGER_BROWSER_FAILURE_REPORT",
            tmp_path / "browser-failure-acceptance-report.json",
        )
    )
    write_browser_failure_report(report_path, report)
    report_text = report_path.read_text(encoding="utf-8")
    assert str(tmp_path) not in report_text
    assert report["outcome"] == "passed"
    assert report_text == json.dumps(report, indent=2, ensure_ascii=False) + "\n"
