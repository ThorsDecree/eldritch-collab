from __future__ import annotations

from pathlib import Path

import pytest

from vestigia import mcp_preflight


class FakeConfig:
    def __init__(self, values: dict[str, object]) -> None:
        self.values = values

    def get(self, key: str, default=None):
        return self.values.get(key, default)


def _config(profile: Path | str = "", **values) -> FakeConfig:
    return FakeConfig({
        "resident.id": "liora-gutterstar",
        "room.active_resident_ids": ["liora-gutterstar"],
        "context_sources.mcp_archive.enabled": False,
        "context_sources.mcp_archive.deployment_env_file": str(profile),
        "context_sources.mcp_archive.mail_bells_enabled": False,
        "context_sources.mcp_archive.mail_bell_account": "",
        **values,
    })


def _valid_profile(tmp_path: Path, *, principal: str = "liora-gutterstar") -> dict[str, str]:
    archive = tmp_path / "Archive"
    archive.mkdir(exist_ok=True)
    state = tmp_path / "mcp-state"
    return {
        "VESTIGIA_MCP_LIVE_ARCHIVE_ROOT": str(archive),
        "VESTIGIA_MCP_STATE_DIR": str(state),
        "VESTIGIA_MCP_DEPLOYMENT_ID": "liora-desktop",
        "VESTIGIA_MCP_TRANSPORT": "stdio",
        "VESTIGIA_MCP_MAIL_CONFIG_FILE": str(tmp_path / "mail-accounts.json"),
        "VESTIGIA_MCP_MAIL_PRINCIPAL_ID": principal,
    }


def _healthy_dependencies(monkeypatch) -> None:
    monkeypatch.setattr(
        mcp_preflight,
        "_package_status",
        lambda module, distribution: {
            "module": module,
            "distribution": distribution,
            "installed": True,
            "importable": True,
            "version": "2.0",
            "origin": {"path": "/venv/site-packages/" + module.replace(".", "/") + ".py"},
            "import_error_type": None,
        },
    )
    monkeypatch.setattr(
        mcp_preflight, "_dependency_consistency", lambda: {"status": "ok"}
    )


def test_unconfigured_private_mcp_is_not_an_error(monkeypatch) -> None:
    monkeypatch.setattr(
        mcp_preflight,
        "_load_profile",
        lambda path: pytest.fail("profile loader should not be called"),
    )

    report = mcp_preflight.build_mcp_preflight(_config())

    assert report["status"] == "not_configured"
    assert report["deployment_profile"] == {"configured": False, "status": "missing"}
    assert report["issues"] == []


def test_email_bells_require_profile_and_account(monkeypatch) -> None:
    config = _config(**{
        "context_sources.mcp_archive.mail_bells_enabled": True,
        "context_sources.mcp_archive.mail_bell_account": "",
    })

    report = mcp_preflight.build_mcp_preflight(config)

    codes = {item["code"] for item in report["issues"]}
    assert report["status"] == "error"
    assert {"mail_bell_account_invalid", "deployment_profile_required"} <= codes


def test_email_bells_require_mailroom_in_deployment_profile(
    monkeypatch, tmp_path: Path
) -> None:
    profile = tmp_path / "liora.env"
    profile.write_text("# synthetic profile\\n", encoding="utf-8")
    environment = _valid_profile(tmp_path)
    environment.pop("VESTIGIA_MCP_MAIL_CONFIG_FILE")
    environment.pop("VESTIGIA_MCP_MAIL_PRINCIPAL_ID")
    monkeypatch.setattr(mcp_preflight, "_load_profile", lambda path: environment)
    _healthy_dependencies(monkeypatch)
    config = _config(
        profile,
        **{
            "context_sources.mcp_archive.mail_bells_enabled": True,
            "context_sources.mcp_archive.mail_bell_account": "liora-test",
        },
    )

    report = mcp_preflight.build_mcp_preflight(config)

    assert "mail_bells_require_mailroom" in {
        item["code"] for item in report["issues"]
    }


def test_relative_and_missing_profile_paths_are_reported(tmp_path: Path) -> None:
    relative = mcp_preflight.build_mcp_preflight(_config("profiles/liora.env"))
    missing = mcp_preflight.build_mcp_preflight(_config(tmp_path / "missing.env"))

    assert "deployment_profile_not_absolute" in {
        item["code"] for item in relative["issues"]
    }
    assert "deployment_profile_missing" in {
        item["code"] for item in missing["issues"]
    }


def test_valid_profile_checks_exact_resident_binding_and_runtime_packages(
    monkeypatch, tmp_path: Path
) -> None:
    profile = tmp_path / "liora.env"
    profile.write_text("# synthetic profile\n", encoding="utf-8")
    account_config = tmp_path / "mail-accounts.json"
    account_config.write_text("{}", encoding="utf-8")
    environment = _valid_profile(tmp_path)
    environment["VESTIGIA_MCP_MAIL_CONFIG_FILE"] = str(account_config)
    monkeypatch.setattr(mcp_preflight, "_load_profile", lambda path: environment)
    _healthy_dependencies(monkeypatch)

    report = mcp_preflight.build_mcp_preflight(_config(profile))

    assert report["status"] == "ok"
    assert report["resident_binding"]["status"] == "valid"
    assert report["mailroom"]["principal_status"] == "matches"
    assert report["deployment"]["state_outside_archives"] is True
    assert report["transport"]["private_stdio_compatible"] is True
    assert [package["module"] for package in report["packages"]] == [
        "mcp",
        "vestigia_mcp.cli",
        "keyring",
    ]


def test_profile_errors_do_not_echo_profile_contents_or_paths(monkeypatch, tmp_path: Path) -> None:
    profile = tmp_path / "private-profile.env"
    profile.write_text("synthetic only", encoding="utf-8")
    monkeypatch.setattr(
        mcp_preflight,
        "_load_profile",
        lambda path: (_ for _ in ()).throw(ValueError("secret path and content")),
    )

    report = mcp_preflight.build_mcp_preflight(_config(profile))

    assert report["deployment_profile"]["status"] == "invalid"
    assert report["issues"][0]["code"] == "deployment_profile_invalid"
    assert "secret path and content" not in str(report)


def test_transport_and_principal_mismatch_are_rejected(monkeypatch, tmp_path: Path) -> None:
    profile = tmp_path / "liora.env"
    profile.write_text("# synthetic profile\n", encoding="utf-8")
    environment = _valid_profile(tmp_path, principal="anima-vestigia")
    environment["VESTIGIA_MCP_TRANSPORT"] = "streamable-http"
    monkeypatch.setattr(mcp_preflight, "_load_profile", lambda path: environment)
    _healthy_dependencies(monkeypatch)

    report = mcp_preflight.build_mcp_preflight(_config(profile))

    codes = {item["code"] for item in report["issues"]}
    assert {"private_mcp_transport_mismatch", "mail_principal_mismatch"} <= codes
    assert report["mailroom"]["principal_status"] == "mismatch"


def test_missing_mcp_dependency_fails_preflight(monkeypatch, tmp_path: Path) -> None:
    profile = tmp_path / "liora.env"
    profile.write_text("# synthetic profile\n", encoding="utf-8")
    monkeypatch.setattr(mcp_preflight, "_load_profile", lambda path: _valid_profile(tmp_path))
    monkeypatch.setattr(
        mcp_preflight,
        "_package_status",
        lambda module, distribution: {
            "module": module,
            "distribution": distribution,
            "installed": module != "mcp",
            "importable": module != "mcp",
            "version": None,
            "origin": {},
            "import_error_type": None,
        },
    )
    monkeypatch.setattr(
        mcp_preflight, "_dependency_consistency", lambda: {"status": "ok"}
    )

    report = mcp_preflight.build_mcp_preflight(_config(profile))

    assert report["status"] == "error"
    assert any(
        item["code"] == "dependency_unavailable:mcp" for item in report["issues"]
    )


def test_state_inside_archive_and_invalid_bell_settings_are_reported(
    monkeypatch, tmp_path: Path
) -> None:
    profile = tmp_path / "liora.env"
    profile.write_text("# synthetic profile\\n", encoding="utf-8")
    archive = tmp_path / "Archive"
    archive.mkdir()
    environment = _valid_profile(tmp_path)
    environment["VESTIGIA_MCP_STATE_DIR"] = str(archive / "state")
    monkeypatch.setattr(mcp_preflight, "_load_profile", lambda path: environment)
    _healthy_dependencies(monkeypatch)
    config = _config(
        profile,
        **{
            "context_sources.mcp_archive.mail_bells_enabled": 1,
            "context_sources.mcp_archive.mail_bell_account": "liora-test",
        },
    )

    report = mcp_preflight.build_mcp_preflight(config)

    codes = {item["code"] for item in report["issues"]}
    assert {"state_inside_archive", "mail_bell_setting_invalid"} <= codes


def test_dependency_check_failure_is_actionable(monkeypatch, tmp_path: Path) -> None:
    profile = tmp_path / "liora.env"
    profile.write_text("# synthetic profile\n", encoding="utf-8")
    monkeypatch.setattr(mcp_preflight, "_load_profile", lambda path: _valid_profile(tmp_path))
    _healthy_dependencies(monkeypatch)
    monkeypatch.setattr(
        mcp_preflight, "_dependency_consistency", lambda: {"status": "failed"}
    )

    report = mcp_preflight.build_mcp_preflight(_config(profile))

    assert report["status"] == "error"
    assert any(item["code"] == "dependency_conflict" for item in report["issues"])
