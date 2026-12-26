from __future__ import annotations

from pathlib import Path

import pytest

from vestigia_mcp.config import load_deployment_env


def _write_profile(path: Path, archive: Path, state: Path, *, extra: str = "") -> Path:
    path.write_text(
        f"VESTIGIA_MCP_LIVE_ARCHIVE_ROOT={archive}\n"
        f"VESTIGIA_MCP_STATE_DIR={state}\n"
        "VESTIGIA_MCP_DEPLOYMENT_ID=synthetic-deployment\n"
        f"{extra}",
        encoding="utf-8",
    )
    return path


def test_deployment_profile_loads_required_absolute_fields(tmp_path: Path) -> None:
    archive = tmp_path / "Archive"
    archive.mkdir()
    state = tmp_path / "state"
    profile = _write_profile(tmp_path / "mcp.env", archive, state)

    environment = load_deployment_env(profile)

    assert environment["VESTIGIA_MCP_DEPLOYMENT_ID"] == "synthetic-deployment"
    assert Path(environment["VESTIGIA_MCP_LIVE_ARCHIVE_ROOT"]) == archive
    assert Path(environment["VESTIGIA_MCP_STATE_DIR"]) == state
    assert environment["VESTIGIA_MCP_GAMETABLE_ENABLED"] == "1"


def test_deployment_profile_rejects_relative_required_path(tmp_path: Path) -> None:
    archive = tmp_path / "Archive"
    archive.mkdir()
    profile = tmp_path / "mcp.env"
    profile.write_text(
        f"VESTIGIA_MCP_LIVE_ARCHIVE_ROOT={archive}\n"
        "VESTIGIA_MCP_STATE_DIR=relative-state\n"
        "VESTIGIA_MCP_DEPLOYMENT_ID=synthetic-deployment\n",
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="STATE_DIR must be explicit and absolute"):
        load_deployment_env(profile)


def test_deployment_profile_rejects_state_inside_archive(tmp_path: Path) -> None:
    archive = tmp_path / "Archive"
    archive.mkdir()
    profile = _write_profile(tmp_path / "mcp.env", archive, archive / "state")

    with pytest.raises(ValueError, match="state outside its Archive sources"):
        load_deployment_env(profile)


def test_deployment_profile_rejects_missing_deployment_id(tmp_path: Path) -> None:
    archive = tmp_path / "Archive"
    archive.mkdir()
    profile = tmp_path / "mcp.env"
    profile.write_text(
        f"VESTIGIA_MCP_LIVE_ARCHIVE_ROOT={archive}\n"
        f"VESTIGIA_MCP_STATE_DIR={tmp_path / 'state'}\n",
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="VESTIGIA_MCP_DEPLOYMENT_ID is required"):
        load_deployment_env(profile)


def test_deployment_profile_rejects_relative_mail_config_path(tmp_path: Path) -> None:
    archive = tmp_path / "Archive"
    archive.mkdir()
    profile = _write_profile(
        tmp_path / "mcp.env",
        archive,
        tmp_path / "state",
        extra="VESTIGIA_MCP_MAIL_CONFIG_FILE=mail-accounts.json\n",
    )

    with pytest.raises(ValueError, match="MAIL_CONFIG_FILE must be absolute"):
        load_deployment_env(profile)
