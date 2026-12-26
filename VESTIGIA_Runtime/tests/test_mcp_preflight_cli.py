from __future__ import annotations

import json

import pytest

from vestigia import cli


def test_doctor_preflight_only_does_not_initialize_home_database(
    monkeypatch, capsys, tmp_path
) -> None:
    config = object()
    report = {
        "schema_version": "vestigia.mcp-preflight.v0.1",
        "status": "ok",
        "issues": [],
    }
    monkeypatch.setattr(cli, "load_config", lambda home, env_file=None: config)
    monkeypatch.setattr(cli, "build_mcp_preflight", lambda selected: report)
    monkeypatch.setattr(
        cli,
        "_config_db",
        lambda *args: pytest.fail("preflight-only must not open or initialize the Home database"),
    )

    args = cli.build_parser().parse_args(
        ["doctor", str(tmp_path), "--preflight-only"]
    )
    result = cli.command_doctor(args)

    assert result == 0
    assert json.loads(capsys.readouterr().out) == report


def test_doctor_preflight_only_text_has_actionable_status(
    monkeypatch, capsys, tmp_path
) -> None:
    config = object()
    report = {
        "schema_version": "vestigia.mcp-preflight.v0.1",
        "status": "error",
        "deployment_profile": {"configured": True, "status": "invalid"},
        "resident_binding": {"status": "valid"},
        "issues": [{
            "code": "mail_principal_mismatch",
            "message": "The Mailroom principal does not match the selected Home's resident ID.",
            "next_step": "Update the profile to the exact resident.id from this Home.",
        }],
    }
    monkeypatch.setattr(cli, "load_config", lambda home, env_file=None: config)
    monkeypatch.setattr(cli, "build_mcp_preflight", lambda selected: report)

    args = cli.build_parser().parse_args(
        ["doctor", str(tmp_path), "--preflight-only", "--text"]
    )
    result = cli.command_doctor(args)

    output = capsys.readouterr().out
    assert result == 1
    assert "VESTIGIA MCP preflight: ERROR" in output
    assert "Mailroom principal does not match" in output
    assert "Next: Update the profile" in output
