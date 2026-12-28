from __future__ import annotations

import hashlib
import json
import os
import shutil
import threading
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest

from vestigia_manager import acquisition, installation, planning, ui
from vestigia_manager.ui import create_ui_server

from ..harness import (
    FaultInjection,
    FreshInstallCase,
    browser_recovery_acceptance_report,
    build_fresh_install_case,
    install_offline_doubles,
    write_browser_recovery_report,
)


pytestmark = pytest.mark.browser_acceptance


def _api_route(request: object) -> str:
    method = str(getattr(request, "method"))
    path = urlsplit(str(getattr(request, "url"))).path
    if path.startswith("/api/operations/"):
        path = "/api/operations/{id}"
    return f"{method} {path}"


def _start_server() -> tuple[Any, threading.Thread]:
    server = create_ui_server()
    thread = threading.Thread(
        target=server.serve_forever,
        kwargs={"poll_interval": 0.01},
        daemon=True,
    )
    thread.start()
    return server, thread


def _stop_server(server: Any, thread: threading.Thread) -> None:
    server.shutdown()
    thread.join(timeout=2)
    server.server_close()


def _seed_interrupted_transaction(
    case: FreshInstallCase,
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[str, Path]:
    with monkeypatch.context() as seed_patch:
        install_offline_doubles(
            seed_patch,
            case,
            fault=FaultInjection(installation_interrupt_after_checkpoint="materialize-layout"),
        )
        plan = planning.build_install_plan(
            case.root,
            suite_id=case.suite_id,
            catalog_path=case.catalog_path,
            minimum_free_bytes=1,
        )
        acquired = acquisition.acquire_plan(plan, case.root)
        acquisition_receipt = Path(acquired["transaction_path"]) / "acquisition.json"
        with pytest.raises(KeyboardInterrupt):
            installation.apply_acquisition(acquisition_receipt, case.root)

    installation_receipt = acquisition_receipt.with_name("installation-receipt.json")
    durable = json.loads(installation_receipt.read_text(encoding="utf-8"))
    assert durable["status"] == "failed"
    assert durable["current_step"] == "materialize-layout"
    return str(durable["transaction_id"]), acquisition_receipt


def _open_destination_inspection(page: Any, server: Any, root: Path) -> None:
    page.goto(f"{server.origin}/#session={server.session_token}", wait_until="domcontentloaded")
    from playwright.sync_api import expect

    expect(page.locator("#connection-state")).to_contain_text("Connected", timeout=10_000)
    page.locator("#start-guided-plan").click()
    page.get_by_role("button", name="Choose destination").click()
    page.locator("#wizard-root").fill(str(root))
    page.get_by_role("button", name="Check this destination").click()


def test_rendered_browser_rediscovers_and_confirms_recovery_after_manager_restart(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    if os.environ.get("VESTIGIA_MANAGER_BROWSER_ACCEPTANCE") != "1":
        pytest.skip("run only in the dedicated Manager Chromium acceptance job")

    from playwright.sync_api import expect, sync_playwright

    case = build_fresh_install_case(tmp_path / "browser recovery")
    transaction_id, acquisition_receipt = _seed_interrupted_transaction(case, monkeypatch)
    install_offline_doubles(monkeypatch, case)
    origin = str(case.catalog_path.resolve())
    monkeypatch.setattr(ui, "load_catalog", lambda _path=None: (case.catalog, origin))
    monkeypatch.setattr(ui, "build_install_plan", planning.build_install_plan)
    monkeypatch.setattr("vestigia_manager.operations.build_install_plan", planning.build_install_plan)

    unrelated = case.workspace / "Operator Notes" / "keep.txt"
    unrelated.parent.mkdir(parents=True, exist_ok=True)
    unrelated.write_text("leave this operator file alone\n", encoding="utf-8")
    unrelated_digest = hashlib.sha256(unrelated.read_bytes()).hexdigest()
    api_routes: set[str] = set()
    response_statuses: dict[str, list[int]] = {}
    evidence: dict[str, Any] = {"transaction_id": transaction_id}

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            first_server, first_thread = _start_server()
            try:
                first_page = browser.new_page()
                _open_destination_inspection(first_page, first_server, case.root)
                expect(first_page.get_by_text("A transaction was found", exact=True)).to_be_visible()
                expect(first_page.get_by_role("button", name="Review resume")).to_be_visible()
                first_page.close()
            finally:
                _stop_server(first_server, first_thread)

            restarted_server, restarted_thread = _start_server()
            try:
                page = browser.new_page()

                def record_request(request: object) -> None:
                    route = _api_route(request)
                    if route.startswith(("GET /api/", "POST /api/")):
                        api_routes.add(route)

                def record_response(response: object) -> None:
                    route = _api_route(getattr(response, "request"))
                    response_statuses.setdefault(route, []).append(int(getattr(response, "status")))

                page.on("request", record_request)
                page.on("response", record_response)
                _open_destination_inspection(page, restarted_server, case.root)
                expect(page.get_by_text("A transaction was found", exact=True)).to_be_visible()
                expect(page.get_by_text(transaction_id + " · resumable", exact=True)).to_be_visible()
                resume_button = page.get_by_role("button", name="Review resume")
                expect(resume_button).to_be_visible()
                expect(page.get_by_role("button", name="Review rollback")).to_be_visible()
                evidence["restart_discovery"] = {
                    "fresh_manager_session": True,
                    "transaction_status": "resumable",
                    "resume_offered": True,
                    "rollback_offered": True,
                }

                resume_button.click()
                stale_preview = page.locator(".recovery-preview").last
                expect(stale_preview.get_by_role("heading", name="Resume the interrupted installation")).to_be_visible()
                confirm = stale_preview.get_by_role("button", name="Confirm and continue")
                expect(confirm).to_be_disabled()

                transaction_dir = acquisition_receipt.parent
                staged_runtime = transaction_dir / "staged" / "Runtime"
                installed_runtime = case.root / "Runtime"
                shutil.copytree(staged_runtime, installed_runtime)

                stale_preview.locator('input[type="checkbox"]').check()
                confirm.click()
                stale_message = "The transaction changed after preview. Refresh its status and review it again."
                expect(page.get_by_text(stale_message, exact=True)).to_be_visible(timeout=10_000)
                expect(page.get_by_text("Request a fresh preview before confirming again.", exact=True)).to_be_visible()
                stale_rejected = 409 in response_statuses.get("POST /api/recovery/confirm", [])

                page.get_by_role("button", name="Review resume").click()
                refreshed_preview = page.locator(".recovery-preview").last
                expect(refreshed_preview.get_by_text("Component runtime · complete", exact=True)).to_be_visible()
                expect(refreshed_preview.get_by_role("button", name="Confirm and continue")).to_be_disabled()
                refreshed_preview.locator('input[type="checkbox"]').check()
                refreshed_preview.get_by_role("button", name="Confirm and continue").click()
                expect(page.get_by_role("heading", name="The recovery action is complete")).to_be_visible(timeout=30_000)
                expect(page.get_by_text("Verified software-only installation", exact=True)).to_be_visible(timeout=30_000)
                expect(page.get_by_text("No resident Home, provider, credentials, deployment, or service was configured.", exact=True)).to_be_visible()
                evidence["confirmation"] = {
                    "disabled_until_checked": True,
                    "stale_confirmation_status": 409,
                    "fresh_preview_required": True,
                    "recovery_phase": "recovery_complete",
                    "completion_verified": True,
                }
                page.close()
            finally:
                _stop_server(restarted_server, restarted_thread)

            completed_server, completed_thread = _start_server()
            try:
                page = browser.new_page()
                page.on(
                    "request",
                    lambda request: api_routes.add(_api_route(request))
                    if _api_route(request).startswith(("GET /api/", "POST /api/"))
                    else None,
                )
                _open_destination_inspection(page, completed_server, case.root)
                expect(page.get_by_text("Verified software-only installation", exact=True)).to_be_visible()
                expect(page.get_by_text("runtime 1.2.3 → Runtime", exact=True)).to_be_visible()
                expect(page.get_by_text("house-mcp → MCP_Server/.venv", exact=True)).to_be_visible()
                expect(page.get_by_text("No resident Home, provider, credentials, deployment, or service was configured.", exact=True)).to_be_visible()

                ambiguous_case = build_fresh_install_case(tmp_path / "ambiguous recovery")
                ambiguous_id = "txn-20261228T053300Z-abcddcba"
                ambiguous_receipt = (
                    ambiguous_case.root
                    / "Recovery"
                    / "transactions"
                    / ambiguous_id
                    / "acquisition.json"
                )
                ambiguous_receipt.parent.mkdir(parents=True)
                ambiguous_receipt.write_text("{malformed receipt\n", encoding="utf-8")
                ambiguous_before = ambiguous_receipt.read_bytes()
                page.locator("#wizard-root").fill(str(ambiguous_case.root))
                page.get_by_role("button", name="Check this destination").click()
                manual_text = "The receipt or managed state could not be verified. Preserve the files and use manual review."
                expect(page.get_by_text(manual_text, exact=True)).to_be_visible()
                expect(page.locator(".recovery-discovery").get_by_role("button")).to_have_count(0)
                evidence["completed_restart"] = {
                    "transaction_status": "verified",
                    "software_only_completion_visible": True,
                    "environments_visible": True,
                }
                evidence["ambiguous_state"] = {
                    "manual_review_visible": True,
                    "recovery_actions_offered": 0,
                    "receipt_unchanged": ambiguous_receipt.read_bytes() == ambiguous_before,
                }
                page.close()
            finally:
                _stop_server(completed_server, completed_thread)
        finally:
            browser.close()

    preservation = {
        "resident_home_unchanged": hashlib.sha256(case.home_file.read_bytes()).hexdigest() == case.home_sha256,
        "credential_marker_unchanged": hashlib.sha256(case.credential_marker.read_bytes()).hexdigest() == case.credential_sha256,
        "unrelated_files_unchanged": hashlib.sha256(unrelated.read_bytes()).hexdigest() == unrelated_digest,
        "ambiguous_receipt_unchanged": evidence.get("ambiguous_state", {}).get("receipt_unchanged") is True,
    }
    evidence["api_routes"] = sorted(api_routes)
    evidence["stale_confirmation_rejected"] = 409 in response_statuses.get("POST /api/recovery/confirm", [])
    checks = [
        {"id": "durable-transaction-rediscovered-after-manager-restart", "passed": evidence.get("restart_discovery", {}).get("fresh_manager_session") is True},
        {"id": "only-inspector-authorized-actions-offered", "passed": evidence.get("restart_discovery", {}).get("resume_offered") is True and evidence.get("restart_discovery", {}).get("rollback_offered") is True},
        {"id": "confirmation-required-after-preview", "passed": evidence.get("confirmation", {}).get("disabled_until_checked") is True},
        {"id": "stale-preview-rejected", "passed": evidence["stale_confirmation_rejected"]},
        {"id": "fresh-preview-required-before-resume", "passed": evidence.get("confirmation", {}).get("fresh_preview_required") is True},
        {"id": "explicit-resume-completed", "passed": evidence.get("confirmation", {}).get("recovery_phase") == "recovery_complete"},
        {"id": "completed-installation-rediscovered-after-restart", "passed": evidence.get("completed_restart", {}).get("transaction_status") == "verified"},
        {"id": "ambiguous-ownership-remains-manual-review", "passed": evidence.get("ambiguous_state", {}).get("recovery_actions_offered") == 0},
        {"id": "recovery-browser-routes-exercised", "passed": {"GET /api/recovery", "POST /api/recovery/preview", "POST /api/recovery/confirm"}.issubset(api_routes)},
    ]
    report = browser_recovery_acceptance_report(
        suite_id=case.suite_id,
        browser_engine="chromium",
        evidence=evidence,
        preservation=preservation,
        checks=checks,
    )
    report_path = Path(
        os.environ.get(
            "VESTIGIA_MANAGER_BROWSER_RECOVERY_REPORT",
            tmp_path / "browser-recovery-acceptance-report.json",
        )
    )
    write_browser_recovery_report(report_path, report)
    report_text = report_path.read_text(encoding="utf-8")
    assert str(tmp_path) not in report_text
    assert report_text == json.dumps(report, indent=2, ensure_ascii=False) + "\n"
    assert report["outcome"] == "passed"
