from __future__ import annotations

import json

from vestigia_manager.cli import main


def test_discover_cli_supports_machine_readable_output_without_creating_root(tmp_path, capsys) -> None:
    root = tmp_path / "not-created"

    assert main(["discover", "--root", str(root), "--format", "json"]) == 0

    report = json.loads(capsys.readouterr().out)
    assert report["schema_version"] == "vestigia.discovery.v0.1"
    assert report["writes_files"] is False
    assert report["root"]["status"] == "missing"
    assert not root.exists()


def test_install_plan_cli_supports_human_readable_output(tmp_path, capsys) -> None:
    root = tmp_path / "not-created"

    assert main(["install", "plan", "--root", str(root)]) == 0

    output = capsys.readouterr().out
    assert "VESTIGIA Manager installation plan" in output
    assert "Plan readiness: blocked" in output
    assert "Read-only plan: no files or directories were changed." in output
    assert not root.exists()
