from __future__ import annotations

import http.client
import json
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from vestigia_manager import cli
from vestigia_manager.ui import create_ui_server

from .harness import (
    FreshInstallCase,
    acceptance_report,
    build_fresh_install_case,
    install_offline_doubles,
    report_comparable_evidence,
    write_acceptance_report,
)


def _transaction_receipt(root: Path) -> Path:
    receipts = list((root / "Recovery" / "transactions").glob("*/acquisition.json"))
    assert len(receipts) == 1
    return receipts[0]


def _run_cli(case: FreshInstallCase, capsys: Any) -> tuple[dict[str, Any], str, str]:
    plan_args = [
        "install", "plan", "--root", str(case.root), "--suite", case.suite_id,
        "--catalog", str(case.catalog_path), "--minimum-free-bytes", "1", "--format", "json",
    ]
    assert cli.main(plan_args) == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["readiness"] == "ready_for_2a3_execution"
    assert not case.root.exists()

    plan_path = case.workspace / "reviewed-install-plan.json"
    plan_path.write_text(json.dumps(plan), encoding="utf-8")
    assert cli.main([
        "install", "acquire", "--root", str(case.root), "--plan", str(plan_path), "--yes",
    ]) == 0
    capsys.readouterr()
    receipt_path = _transaction_receipt(case.root)

    assert cli.main([
        "install", "apply", "--root", str(case.root), "--receipt", str(receipt_path), "--yes",
    ]) == 0
    capsys.readouterr()
    assert cli.main([
        "install", "recover", "--root", str(case.root), "--receipt", str(receipt_path),
        "--action", "inspect", "--format", "json",
    ]) == 0
    recovery = json.loads(capsys.readouterr().out)
    return plan, recovery["transaction_id"], recovery["status"]


def _request(
    server: Any, method: str, path: str, payload: dict[str, Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    headers = {"X-VESTIGIA-Session": server.session_token}
    body = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        body = json.dumps(payload)
    connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
    try:
        connection.request(method, path, body=body, headers=headers)
        response = connection.getresponse()
        return response.status, json.loads(response.read())
    finally:
        connection.close()


def _wait_for_operation(server: Any, operation_id: str, expected: set[str]) -> dict[str, Any]:
    deadline = time.monotonic() + 30
    latest = {}
    while time.monotonic() < deadline:
        status, latest = _request(server, "GET", f"/api/operations/{operation_id}")
        assert status == 200
        if latest.get("phase") in expected:
            return latest
        if latest.get("phase") in {"acquisition_failed", "install_preview_unavailable", "installation_failed"}:
            detail = ""
            receipt_path = latest.get("receipt_path")
            if isinstance(receipt_path, str):
                try:
                    receipt = json.loads(Path(receipt_path).read_text(encoding="utf-8"))
                    errors = receipt.get("errors", [])
                    if errors:
                        error = errors[-1]
                        if isinstance(error, dict):
                            detail = f": {error.get('type', 'Error')}: {error.get('message', '')}"
                except (OSError, json.JSONDecodeError):
                    pass
            raise AssertionError(f"guided acceptance stopped at {latest['phase']}{detail}")
        time.sleep(0.01)
    raise AssertionError(f"guided acceptance timed out at {latest.get('phase', 'unknown')}")


def _run_guided_ui(case: FreshInstallCase) -> tuple[dict[str, Any], str, str]:
    server = create_ui_server()
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    thread.start()
    operation_id = "welcome_home_acceptance_01"
    try:
        query = urlencode({"root": str(case.root), "suite": case.suite_id, "minimum_free_bytes": "1"})
        status, plan = _request(server, "GET", f"/api/plan?{query}")
        assert status == 200
        assert plan["readiness"] == "ready_for_2a3_execution"
        assert not case.root.exists()

        status, _snapshot = _request(server, "POST", "/api/operations/acquire", {
            "operation_id": operation_id, "plan": plan, "confirm": True,
        })
        assert status == 202
        acquired = _wait_for_operation(server, operation_id, {"awaiting_install"})
        assert acquired["acquisition"]["status"] == "verified"

        status, _snapshot = _request(server, "POST", "/api/operations/install", {
            "operation_id": operation_id,
            "preview_digest": acquired["preview_digest"],
            "confirm": True,
        })
        assert status == 202
        completed = _wait_for_operation(server, operation_id, {"complete"})
        assert completed["installation"]["status"] == "verified"

        status, discovery = _request(server, "GET", "/api/recovery?" + urlencode({"root": str(case.root)}))
        assert status == 200
        assert discovery["state"] == "transaction_found"
        transaction = discovery["transactions"][0]
        assert transaction["completion"]["software_only"] is True
        return plan, completed["transaction_id"], transaction["status"]
    finally:
        server.shutdown()
        thread.join(timeout=2)
        server.server_close()


def test_cli_and_guided_ui_share_offline_fresh_install_acceptance(monkeypatch, tmp_path, capsys) -> None:
    reports = []
    command_labels_by_entrypoint = {}
    for label, entrypoint in (("a", "cli"), ("b", "guided-ui-api")):
        case = build_fresh_install_case(tmp_path / label)
        command_labels_by_entrypoint[entrypoint] = install_offline_doubles(monkeypatch, case)
        if entrypoint == "cli":
            plan, transaction_id, recovery_status = _run_cli(case, capsys)
        else:
            plan, transaction_id, recovery_status = _run_guided_ui(case)
        report = acceptance_report(
            case,
            entrypoint=entrypoint,
            plan=plan,
            transaction_id=transaction_id,
            recovery_status=recovery_status,
        )
        report_path = case.workspace / "acceptance-report.json"
        write_acceptance_report(report_path, report)
        assert json.loads(report_path.read_text(encoding="utf-8")) == report
        assert report["outcome"] == "passed"
        reports.append(report)

    assert report_comparable_evidence(reports[0]) == report_comparable_evidence(reports[1])
    expected_commands = [
        "Runtime and standalone MCP environment preparation",
        "runtime dependency check",
        "runtime import-origin and venv identity check",
        "runtime MCP CLI check",
        "Runtime CLI check",
        "house-mcp dependency check",
        "house-mcp import-origin and venv identity check",
        "house-mcp MCP CLI check",
    ]
    assert command_labels_by_entrypoint["cli"] == expected_commands
    assert command_labels_by_entrypoint["guided-ui-api"] == expected_commands
