from __future__ import annotations

import json

from vestigia_manager.cli import main


def test_layout_command_does_not_create_directories(tmp_path, capsys) -> None:
    root = tmp_path / "not-created"

    assert main(["layout", "--root", str(root)]) == 0

    output = json.loads(capsys.readouterr().out)
    assert output["writes_files"] is False
    assert output["root"] == str(root.resolve())
    assert not root.exists()


def test_manifest_validate_command_reports_software_only_state(tmp_path, capsys) -> None:
    from pathlib import Path

    example = (
        Path(__file__).resolve().parents[2]
        / "docs"
        / "operation-welcome-home"
        / "installation-manifest.software-only.example.json"
    )
    root = tmp_path / "install"
    config = root / "Config"
    config.mkdir(parents=True)
    manifest_path = config / "installation.json"
    manifest_path.write_bytes(example.read_bytes())

    assert main(["manifest", "validate", str(manifest_path)]) == 0

    output = capsys.readouterr().out
    summary = json.loads(output.split("Read-only validation:", 1)[0])
    assert summary["state"] == "software-only"
    assert summary["installation_id"] == "welcome-home-software-only"
    assert summary["root"] == str(root.resolve())
