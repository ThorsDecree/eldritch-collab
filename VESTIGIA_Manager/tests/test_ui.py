from __future__ import annotations

import http.client
import json
import threading
from importlib.resources import files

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


def request(server, method: str, path: str, headers: dict[str, str] | None = None):
    connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=3)
    try:
        connection.request(method, path, headers=headers or {})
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
    ):
        status, headers, body = request(running_server, "GET", path)
        assert status == 200
        assert expected_type in headers["Content-Type"]
        assert headers["Cache-Control"] == "no-store"
        assert "default-src 'self'" in headers["Content-Security-Policy"]
        assert body

    assets = files("vestigia_manager").joinpath("ui_assets")
    assert all(assets.joinpath(name).is_file() for name in ("index.html", "app.js", "styles.css"))


def test_catalog_api_is_read_only(running_server) -> None:
    status, _, body = request(running_server, "GET", "/api/catalog", session_headers(running_server))
    assert status == 200
    report = json.loads(body)
    assert report["read_only"] is True
    assert report["suites"]


def test_layout_preview_does_not_create_selected_root(running_server, tmp_path) -> None:
    root = tmp_path / "space and unicode - café"
    path = "/api/layout?root=" + __import__("urllib.parse").parse.quote(str(root))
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
    status, headers, body = request(running_server, "POST", "/api/status")
    assert status == 405
    assert headers["Allow"] == "GET"
    assert json.loads(body)["error"] == "method_not_allowed"


def test_ui_cli_passes_port_and_browser_preference(monkeypatch) -> None:
    from vestigia_manager import cli

    captured = {}

    def run_ui(*, port: int, open_browser: bool) -> int:
        captured.update(port=port, open_browser=open_browser)
        return 17

    monkeypatch.setattr(cli, "run_ui", run_ui)
    assert main(["ui", "--port", "8844", "--no-browser"]) == 17
    assert captured == {"port": 8844, "open_browser": False}
