from __future__ import annotations

import os
import sys
from contextlib import contextmanager
from types import ModuleType, SimpleNamespace

import pytest

from vestigia_mcp import cli


class InterruptingBridge:
    server_address = ("127.0.0.1", 8765)

    def __init__(self) -> None:
        self.closed = False
        self.shutdown_called = False

    def serve_forever(self) -> None:
        raise KeyboardInterrupt

    def shutdown(self) -> None:
        self.shutdown_called = True
        raise AssertionError("synchronous CLI must not call shutdown from its server thread")

    def server_close(self) -> None:
        self.closed = True


def test_porchlight_bridge_cli_closes_without_same_thread_shutdown(monkeypatch) -> None:
    bridge = InterruptingBridge()
    monkeypatch.setattr(cli, "create_porchlight_bridge", lambda settings: bridge)
    monkeypatch.setattr(cli.Settings, "from_env", classmethod(lambda cls: object()))

    cli.porchlight_bridge_main()

    assert bridge.closed is True
    assert bridge.shutdown_called is False


def test_dashboard_cli_passes_server_gallery_to_sidecar(monkeypatch) -> None:
    gallery = object()
    metrics = SimpleNamespace(observe=object())
    mcp = SimpleNamespace(
        middleware=[],
        dashboard_gallery=gallery,
        run=lambda: None,
    )
    fake_server_module = ModuleType("vestigia_mcp.server")
    fake_server_module.mcp = mcp
    fake_server_module.process_metrics = metrics
    captured = {}

    @contextmanager
    def fake_serve_dashboard(got_metrics, port, *, gallery=None):
        captured.update(metrics=got_metrics, port=port, gallery=gallery)
        yield "http://127.0.0.1:1234/test-token"

    monkeypatch.setitem(sys.modules, "vestigia_mcp.server", fake_server_module)
    monkeypatch.setattr("vestigia_mcp.dashboard.serve_dashboard", fake_serve_dashboard)
    monkeypatch.setattr(sys, "argv", ["vestigia-mcp", "--dashboard-port", "0"])

    cli.main()

    assert captured == {"metrics": metrics, "port": 0, "gallery": gallery}


def test_streamable_http_cli_fails_closed_without_oauth_resource_server_config(monkeypatch) -> None:
    monkeypatch.delenv("VESTIGIA_MCP_HTTP_AUTH_CONFIG_FILE", raising=False)
    monkeypatch.setattr(sys, "argv", ["vestigia-mcp", "--transport", "streamable-http"])

    with pytest.raises(SystemExit):
        cli.main()


def test_shared_http_mailroom_uses_request_identity_without_static_principal() -> None:
    cli.validate_mail_principal({
        "VESTIGIA_MCP_MAIL_CONFIG_FILE": "/private/mail.json",
        "VESTIGIA_MCP_HTTP_AUTH_CONFIG_FILE": "/private/http-auth.json",
    }, expected=None)


def test_mail_admin_subcommand_routes_without_starting_server(monkeypatch) -> None:
    captured = {}
    monkeypatch.setattr(sys, "argv", ["vestigia-mcp", "mail", "accounts"])
    monkeypatch.setattr("vestigia_mcp.mail.admin.main", lambda arguments: captured.setdefault("arguments", arguments))

    cli.main()

    assert captured == {"arguments": ["accounts"]}




def test_deployment_profile_replaces_inherited_mcp_settings(monkeypatch, tmp_path):
    archive = tmp_path / "Archive"
    archive.mkdir()
    profile = tmp_path / "deployment.env"
    profile.write_text(
        f"VESTIGIA_MCP_LIVE_ARCHIVE_ROOT={archive}\n"
        f"VESTIGIA_MCP_STATE_DIR={tmp_path / 'state'}\n"
        "VESTIGIA_MCP_DEPLOYMENT_ID=profile-deployment\n"
        "VESTIGIA_MCP_ARCHIVE_TEXT_MAX_BYTES=1234\n",
        encoding="utf-8",
    )
    captured = {}
    fake_server = ModuleType("vestigia_mcp.server")
    fake_server.mcp = SimpleNamespace(
        run=lambda: captured.update(os.environ)
    )
    fake_server.process_metrics = object()
    monkeypatch.setitem(sys.modules, "vestigia_mcp.server", fake_server)
    monkeypatch.setenv("VESTIGIA_MCP_DEPLOYMENT_ID", "inherited-deployment")
    monkeypatch.setenv("VESTIGIA_MCP_ARCHIVE_TEXT_MAX_BYTES", "9999")
    monkeypatch.setenv("VESTIGIA_MCP_TRANSPORT", "not-a-transport")
    monkeypatch.setenv("CONTROL_PLANE_API_KEY", "still-inherited")
    monkeypatch.setattr(
        sys, "argv",
        ["vestigia-mcp", "--deployment-env", str(profile)],
    )

    cli.main()

    assert captured["VESTIGIA_MCP_DEPLOYMENT_ID"] == "profile-deployment"
    assert captured["VESTIGIA_MCP_ARCHIVE_TEXT_MAX_BYTES"] == "1234"
    assert "VESTIGIA_MCP_TRANSPORT" not in captured
    assert captured["CONTROL_PLANE_API_KEY"] == "still-inherited"
