from __future__ import annotations

import pytest

from vestigia.mcp_stdio import McpConnectionError, McpStdioClient


def test_discovery_wraps_nested_startup_error_without_echoing_raw_text(monkeypatch) -> None:
    secret = "C:\\private\\profile token=never-show-this"

    def fail(*_args, **_kwargs):
        raise ExceptionGroup(
            "stdio wrapper",
            [ExceptionGroup("session wrapper", [FileNotFoundError(secret)])],
        )

    monkeypatch.setattr("vestigia.mcp_stdio.run_async_blocking", fail)
    client = McpStdioClient(5)

    with pytest.raises(McpConnectionError) as caught:
        client.list_tools()

    assert caught.value.diagnostic["code"] == "mcp_process_missing"
    assert "next step:" in str(caught.value).lower()
    assert secret not in str(caught.value)
    assert "never-show-this" not in str(caught.value.diagnostic)


def test_tool_call_timeout_uses_safe_diagnostic(monkeypatch) -> None:
    def fail(*_args, **_kwargs):
        raise TimeoutError("token=never-show-this")

    monkeypatch.setattr("vestigia.mcp_stdio.run_async_blocking", fail)
    client = McpStdioClient(1)

    with pytest.raises(McpConnectionError) as caught:
        client.call_tool("mail.browse", {"account": "synthetic"})

    assert caught.value.diagnostic["code"] == "mcp_timeout"
    assert "never-show-this" not in str(caught.value)
    assert "configured timeout" in str(caught.value)
