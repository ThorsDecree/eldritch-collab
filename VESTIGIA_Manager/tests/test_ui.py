from __future__ import annotations

import http.client
import json
import threading
from importlib.resources import files
from urllib.parse import quote, urlencode

import pytest

from vestigia_manager.cli import main
from vestigia_manager.ui import create_ui_server


@pytest.fixture
def running_server():
    server = create_ui_server()
    thread = threading.Thread(
        target=server.serve_forever,
        kwargs={"poll_interval": 0.01},
        daemon=True,
    )
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        thread.join(timeout=2)
        server.server_close()


def request(server, method: str, path: str, headers: dict[str, str] | None = None, body: str | bytes | None = None):
    connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=3)
    try:
        connection.request(method, path, body=body, headers=headers or {})
        response = connection.getresponse()
        body = response.read()
        return response.status, dict(response.getheaders()), body
    finally:
        connection.close()


def session_headers(server) -> dict[str, str]:
    return {"X-VESTIGIA-Session": server.session_token}


def test_ui_server_binds_to_loopback_and_requires_session_for_api(running_server) -> None:
    server = running_server
    assert server.server_address[0] == "127.0.0.1"

    status, _, body = request(server, "GET", "/api/status")
    assert status == 401
    assert json.loads(body)["error"] == "session_required"

    status, headers, body = request(server, "GET", "/api/status", session_headers(server))
    assert status == 200
    payload = json.loads(body)
    assert payload["read_only"] is True
    assert payload["bind"] == "127.0.0.1"
    assert "Access-Control-Allow-Origin" not in headers


def test_ui_rejects_foreign_host_and_origin(running_server) -> None:
    status, _, body = request(
        running_server,
        "GET",
        "/api/status",
        {**session_headers(running_server), "Host": "manager.example"},
    )
    assert status == 400
    assert json.loads(body)["error"] == "invalid_host"

    status, _, body = request(
        running_server,
        "GET",
        "/api/status",
        {**session_headers(running_server), "Origin": "http://manager.example"},
    )
    assert status == 403
    assert json.loads(body)["error"] == "invalid_origin"


def test_static_assets_are_packaged_and_have_restrictive_headers(running_server) -> None:
    for path, expected_type in (
        ("/", "text/html"),
        ("/index.html", "text/html"),
        ("/app.js", "text/javascript"),
        ("/styles.css", "text/css"),
        ("/wizard-state.js", "text/javascript"),
    ):
        status, headers, body = request(running_server, "GET", path)
        assert status == 200
        assert expected_type in headers["Content-Type"]
        assert headers["Cache-Control"] == "no-store"
        assert "default-src 'self'" in headers["Content-Security-Policy"]
        assert body

    assets = files("vestigia_manager").joinpath("ui_assets")
    assert all(assets.joinpath(name).is_file() for name in ("index.html", "app.js", "styles.css", "wizard-state.js"))


def test_catalog_api_is_read_only(running_server) -> None:
    status, _, body = request(running_server, "GET", "/api/catalog", session_headers(running_server))
    assert status == 200
    report = json.loads(body)
    assert report["read_only"] is True
    assert report["suites"]


def test_layout_preview_does_not_create_selected_root(running_server, tmp_path) -> None:
    root = tmp_path / "space and unicode - café"
    path = "/api/layout?root=" + quote(str(root))
    status, _, body = request(running_server, "GET", path, session_headers(running_server))
    assert status == 200
    preview = json.loads(body)
    assert preview["read_only"] is True
    assert preview["writes_files"] is False
    assert preview["root"] == str(root.resolve())
    assert preview["directories"]
    assert preview["files"]
    assert not root.exists()


def test_non_get_methods_are_rejected(running_server) -> None:
    status, headers, body = request(running_server, "PUT", "/api/status")
    assert status == 405
    assert headers["Allow"] == "GET, POST"
    assert json.loads(body)["error"] == "method_not_allowed"


def test_confirmed_operation_routes_require_session_and_explicit_confirmation(running_server) -> None:
    payload = json.dumps({"operation_id": "operation_test_0001", "plan": {}, "confirm": True})
    headers = {"Content-Type": "application/json"}
    status, _, body = request(running_server, "POST", "/api/operations/acquire", headers, payload)
    assert status == 401
    assert json.loads(body)["error"] == "session_required"

    unconfirmed = json.dumps({"operation_id": "operation_test_0001", "plan": {}, "confirm": False})
    status, _, body = request(
        running_server,
        "POST",
        "/api/operations/acquire",
        {**session_headers(running_server), **headers},
        unconfirmed,
    )
    assert status == 400
    assert json.loads(body)["error"] == "confirmation_required"


def test_ui_forwards_acquisition_and_install_as_distinct_confirmed_actions(running_server) -> None:
    calls = []
    running_server.operations.start_acquisition = lambda operation_id, plan: (
        calls.append(("acquire", operation_id, plan))
        or {"operation_id": operation_id, "phase": "acquiring"}
    )
    running_server.operations.start_install = lambda operation_id, digest: (
        calls.append(("install", operation_id, digest))
        or {"operation_id": operation_id, "phase": "installing"}
    )
    headers = {**session_headers(running_server), "Content-Type": "application/json"}

    status, _, body = request(
        running_server,
        "POST",
        "/api/operations/acquire",
        headers,
        json.dumps({"operation_id": "operation_test_0001", "plan": {"reviewed": True}, "confirm": True}),
    )
    assert status == 202
    assert json.loads(body)["phase"] == "acquiring"

    status, _, body = request(
        running_server,
        "POST",
        "/api/operations/install",
        headers,
        json.dumps({"operation_id": "operation_test_0001", "preview_digest": "a" * 64, "confirm": True}),
    )
    assert status == 202
    assert json.loads(body)["phase"] == "installing"
    assert calls == [
        ("acquire", "operation_test_0001", {"reviewed": True}),
        ("install", "operation_test_0001", "a" * 64),
    ]


def test_operation_status_can_be_reopened_with_the_same_id(running_server) -> None:
    calls = []

    def get_operation(operation_id):
        calls.append(operation_id)
        return {
            "schema_version": "vestigia.manager-operation.v0.1",
            "operation_id": operation_id,
            "phase": "awaiting_install",
            "message": "Review the install preview.",
        }

    running_server.operations.get = get_operation
    path = "/api/operations/operation_test_0001"
    for _ in range(2):
        status, _, body = request(running_server, "GET", path, session_headers(running_server))
        assert status == 200
        assert json.loads(body)["phase"] == "awaiting_install"
    assert calls == ["operation_test_0001", "operation_test_0001"]


def test_recovery_discovery_requires_session_and_is_read_only(running_server, tmp_path) -> None:
    root = tmp_path / "new install"
    path = "/api/recovery?root=" + quote(str(root))
    status, _, body = request(running_server, "GET", path)
    assert status == 401
    assert not root.exists()

    status, _, body = request(running_server, "GET", path, session_headers(running_server))
    assert status == 200
    report = json.loads(body)
    assert report["state"] == "fresh"
    assert report["transactions"] == []
    assert not root.exists()


def test_recovery_preview_and_confirmation_require_exact_payload_and_confirmation(running_server) -> None:
    calls = []
    running_server.operations.preview_recovery = lambda root, transaction_id, action: (
        calls.append(("preview", root, transaction_id, action))
        or {"preview_digest": "a" * 64, "action": action}
    )
    running_server.operations.start_recovery = lambda operation_id, root, transaction_id, action, digest: (
        calls.append(("confirm", operation_id, root, transaction_id, action, digest))
        or {"operation_id": operation_id, "phase": "recovering"}
    )
    headers = {**session_headers(running_server), "Content-Type": "application/json"}

    status, _, body = request(
        running_server,
        "POST",
        "/api/recovery/preview",
        headers,
        json.dumps({"root": "C:/VESTIGIA", "transaction_id": "txn-20261227T012345Z-deadbeef", "action": "resume"}),
    )
    assert status == 200
    assert json.loads(body)["preview_digest"] == "a" * 64

    unconfirmed = {
        "operation_id": "operation_recovery_0001", "root": "C:/VESTIGIA",
        "transaction_id": "txn-20261227T012345Z-deadbeef", "action": "resume",
        "preview_digest": "a" * 64, "confirm": False,
    }
    status, _, body = request(running_server, "POST", "/api/recovery/confirm", headers, json.dumps(unconfirmed))
    assert status == 400
    assert json.loads(body)["error"] == "confirmation_required"
    assert len(calls) == 1

    unconfirmed["confirm"] = True
    status, _, body = request(running_server, "POST", "/api/recovery/confirm", headers, json.dumps(unconfirmed))
    assert status == 202
    assert json.loads(body)["phase"] == "recovering"
    assert calls[-1] == ("confirm", "operation_recovery_0001", "C:/VESTIGIA", "txn-20261227T012345Z-deadbeef", "resume", "a" * 64)


def test_ui_cli_passes_port_and_browser_preference(monkeypatch) -> None:
    from vestigia_manager import cli

    captured = {}

    def run_ui(*, port: int, open_browser: bool) -> int:
        captured.update(port=port, open_browser=open_browser)
        return 17

    monkeypatch.setattr(cli, "run_ui", run_ui)
    assert main(["ui", "--port", "8844", "--no-browser"]) == 17
    assert captured == {"port": 8844, "open_browser": False}



def test_plan_api_uses_shared_planner_and_never_creates_root(running_server, tmp_path) -> None:
    catalog_status, _, catalog_body = request(
        running_server, "GET", "/api/catalog", session_headers(running_server)
    )
    assert catalog_status == 200
    suite_id = json.loads(catalog_body)["suites"][0]["id"]
    root = tmp_path / "new installation with spaces"
    query = urlencode({
        "root": str(root),
        "suite": suite_id,
        "minimum_free_bytes": "1",
    })

    status, _, body = request(
        running_server, "GET", "/api/plan?" + query, session_headers(running_server)
    )
    assert status == 200
    plan = json.loads(body)
    assert plan["schema_version"] == "vestigia.install-plan.v0.1"
    assert plan["writes_files"] is False
    assert plan["executable"] is False
    assert plan["root"]["status"] == "missing"
    assert plan["candidate_sources"]["suite_id"] == suite_id
    assert not root.exists()

    if plan["readiness"] == "ready_for_2a3_execution":
        from pathlib import Path

        from vestigia_manager.acquisition import _load_plan_and_suite

        saved_plan = tmp_path / "browser-download.json"
        saved_plan.write_text(json.dumps(plan), encoding="utf-8")
        _, suite, _ = _load_plan_and_suite(saved_plan, Path(root).resolve())
        assert suite["id"] == suite_id
    else:
        assert plan["readiness"] == "blocked"
        assert plan["blocking_checks"]


def test_plan_api_reports_existing_root_conflicts_without_mutation(running_server, tmp_path) -> None:
    root = tmp_path / "existing destination"
    root.mkdir()
    marker = root / "keep-me.txt"
    marker.write_text("operator data", encoding="utf-8")
    query = urlencode({
        "root": str(root),
        "suite": "unknown-suite",
        "minimum_free_bytes": "1",
    })

    status, _, body = request(
        running_server, "GET", "/api/plan?" + query, session_headers(running_server)
    )
    assert status == 200
    plan = json.loads(body)
    assert plan["root"]["status"] == "partial"
    assert plan["readiness"] == "blocked"
    assert marker.read_text(encoding="utf-8") == "operator data"


@pytest.mark.parametrize(
    "query",
    (
        "root=%2Ftmp%2Fsample&suite=development&minimum_free_bytes=0",
        "root=%2Ftmp%2Fsample&suite=development&minimum_free_bytes=nope",
        "root=%2Ftmp%2Fsample&root=%2Ftmp%2Fother&suite=development",
        "root=%2Ftmp%2Fsample&suite=development&unexpected=1",
        "root=relative&suite=development",
    ),
)
def test_plan_api_rejects_ambiguous_or_invalid_inputs(running_server, query) -> None:
    status, _, body = request(
        running_server, "GET", "/api/plan?" + query, session_headers(running_server)
    )
    assert status == 400
    assert json.loads(body)["error"]


def test_plan_api_surfaces_unknown_catalog_size_as_review_required(running_server, tmp_path) -> None:
    catalog_status, _, catalog_body = request(
        running_server, "GET", "/api/catalog", session_headers(running_server)
    )
    assert catalog_status == 200
    suite = json.loads(catalog_body)["suites"][0]
    query = urlencode({"root": str(tmp_path / "uncreated"), "suite": suite["id"]})

    status, _, body = request(
        running_server, "GET", "/api/plan?" + query, session_headers(running_server)
    )
    assert status == 200
    plan = json.loads(body)
    disk_check = next(check for check in plan["checks"] if check["id"] == "disk-estimate")
    if suite["estimated_install_bytes"] is None:
        assert disk_check["status"] == "review_required"
        assert disk_check["blocks_apply"] is True
        assert disk_check["id"] in plan["blocking_checks"]
        assert not (tmp_path / "uncreated").exists()
    else:
        assert "disk-estimate" not in plan["blocking_checks"]
