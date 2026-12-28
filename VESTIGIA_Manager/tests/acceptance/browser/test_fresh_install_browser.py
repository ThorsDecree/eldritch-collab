from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from vestigia_manager import operations, planning, ui
from vestigia_manager.ui import create_ui_server

from ..harness import (
    FreshInstallCase,
    browser_acceptance_report,
    build_fresh_install_case,
    install_offline_doubles,
    write_browser_acceptance_report,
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


def _patch_browser_fixture(monkeypatch: pytest.MonkeyPatch, case: FreshInstallCase) -> None:
    install_offline_doubles(monkeypatch, case)
    origin = str(case.catalog_path.resolve())
    monkeypatch.setattr(ui, "load_catalog", lambda _path=None: (case.catalog, origin))
    monkeypatch.setattr(ui, "build_install_plan", planning.build_install_plan)
    monkeypatch.setattr(operations, "build_install_plan", planning.build_install_plan)


def test_rendered_browser_completes_offline_fresh_install(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    if os.environ.get("VESTIGIA_MANAGER_BROWSER_ACCEPTANCE") != "1":
        pytest.skip("run only in the dedicated Manager Chromium acceptance job")

    from playwright.sync_api import expect, sync_playwright

    case = build_fresh_install_case(tmp_path / "browser-case")
    _patch_browser_fixture(monkeypatch, case)
    server = create_ui_server()
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    thread.start()
    api_routes: list[str] = []
    api_statuses: list[tuple[str, int]] = []
    visible_milestones: list[str] = []
    plans: list[dict[str, object]] = []
    completed_operations: list[dict[str, object]] = []

    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            try:
                page = browser.new_page()

                def record_request(request: object) -> None:
                    route = _api_route(request)
                    if route.startswith(("GET /api/", "POST /api/")):
                        api_routes.append(route)

                def record_response(response: object) -> None:
                    request = getattr(response, "request")
                    route = _api_route(request)
                    status = int(getattr(response, "status"))
                    if route.startswith(("GET /api/", "POST /api/")):
                        api_statuses.append((route, status))
                    if route == "GET /api/plan" and status == 200:
                        plans.append(getattr(response, "json")())
                    if route == "GET /api/operations/{id}" and status == 200:
                        snapshot = getattr(response, "json")()
                        if snapshot.get("phase") == "complete":
                            completed_operations.append(snapshot)

                page.on("request", record_request)
                page.on("response", record_response)
                page.goto(f"{server.origin}/#session={server.session_token}", wait_until="domcontentloaded")
                expect(page.locator("#connection-state")).to_contain_text("Connected", timeout=10_000)
                visible_milestones.append("manager-ready")

                page.locator("#start-guided-plan").click()
                page.get_by_role("button", name="Choose destination").click()
                page.locator("#wizard-root").fill(str(case.root))
                page.get_by_role("button", name="Choose suite").click()
                visible_milestones.append("destination-selected")

                suite = page.locator('input[name="wizard-suite"]')
                expect(suite).to_have_count(1, timeout=10_000)
                expect(suite).to_have_value(case.suite_id)
                suite.check()
                page.get_by_role("button", name="Continue to preflight").click()
                visible_milestones.append("suite-selected")

                page.locator("#wizard-threshold").fill("0.1")
                page.get_by_role("button", name="Check this plan").click()
                review_button = page.get_by_role("button", name="Review plan")
                expect(review_button).to_be_enabled(timeout=10_000)
                expect(page.locator("#preflight-results")).to_contain_text("Ready")
                review_button.click()
                expect(page.get_by_text("Ready to acquire sources", exact=True)).to_be_visible()
                visible_milestones.extend(("preflight-reviewed", "acquisition-confirmation"))

                page.locator("#confirm-acquisition").check()
                page.get_by_role("button", name="Acquire pinned sources").click()
                expect(page.get_by_text("Sources are ready for your review", exact=True)).to_be_visible(timeout=30_000)
                visible_milestones.append("acquisition-verified")

                page.locator("#confirm-install").check()
                page.get_by_role("button", name="Install verified suite").click()
                expect(page.get_by_text("Verified installation complete", exact=True)).to_be_visible(timeout=30_000)
                expect(page.get_by_text("No resident Home, provider, credentials, deployment, or service was configured.", exact=True)).to_be_visible()
                visible_milestones.extend(("installation-confirmation", "installation-complete", "software-only-boundary-visible"))
                expect(page.get_by_text("runtime 1.2.3 → Runtime", exact=True)).to_be_visible()
                expect(page.get_by_text("mcp-server 1.2.3 → MCP_Server", exact=True)).to_be_visible()
                expect(page.get_by_text("runtime → Runtime/.venv", exact=True)).to_be_visible()
                expect(page.get_by_text("house-mcp → MCP_Server/.venv", exact=True)).to_be_visible()
            finally:
                browser.close()
    finally:
        server.shutdown()
        thread.join(timeout=2)
        server.server_close()

    assert plans, "the rendered preflight did not request a plan from the local Manager"
    assert completed_operations, "the rendered install did not observe a completed operation receipt"
    expected_success_routes = {
        "GET /api/status",
        "GET /api/catalog",
        "GET /api/plan",
        "POST /api/operations/acquire",
        "GET /api/operations/{id}",
        "POST /api/operations/install",
    }
    assert expected_success_routes.issubset(set(api_routes))
    assert all(status in {200, 202} for _route, status in api_statuses)

    report = browser_acceptance_report(
        case,
        plan=plans[-1],
        completed_operation=completed_operations[-1],
        browser_engine="chromium",
        api_routes=api_routes,
        visible_milestones=visible_milestones,
    )
    report_path = Path(os.environ.get("VESTIGIA_MANAGER_BROWSER_REPORT", case.workspace / "browser-acceptance-report.json"))
    write_browser_acceptance_report(report_path, report)
    assert report_path.read_text(encoding="utf-8") == json.dumps(report, indent=2, ensure_ascii=False) + "\n"
    assert report["outcome"] == "passed"
    assert str(case.root) not in report_path.read_text(encoding="utf-8")
