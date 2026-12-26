from __future__ import annotations

import json

from vestigia_manager.cli import main


def test_catalog_list_supports_machine_readable_bundled_data(capsys) -> None:
    assert main(["catalog", "list", "--format", "json"]) == 0

    report = json.loads(capsys.readouterr().out)
    assert report["catalog_id"] == "vestigia-development-2026-12-26"
    assert report["origin"] == "bundled:suite-catalog.v0.1.json"
    assert report["suites"][0]["id"] == "development-a4ab618"


def test_install_plan_cli_accepts_an_explicit_catalog_suite(tmp_path, capsys, monkeypatch) -> None:
    import vestigia_manager.planning as planning

    monkeypatch.setattr(planning, "platform_id", lambda _system: "windows")
    root = tmp_path / "not-created"

    assert main([
        "install", "plan", "--root", str(root), "--suite", "development-a4ab618",
        "--minimum-free-bytes", "1", "--format", "json",
    ]) == 0

    plan = json.loads(capsys.readouterr().out)
    assert plan["candidate_sources"]["suite_id"] == "development-a4ab618"
    assert plan["checks"][0]["id"] == "python"
    assert not root.exists()


def test_catalog_validate_reads_local_file_without_modifying_it(tmp_path, capsys) -> None:
    from vestigia_manager.catalog import load_catalog

    catalog, _origin = load_catalog()
    path = tmp_path / "catalog.json"
    path.write_text(json.dumps(catalog), encoding="utf-8")

    assert main(["catalog", "validate", str(path)]) == 0

    report = json.loads(capsys.readouterr().out.split("Read-only", 1)[0])
    assert report["valid"] is True
    assert report["origin"] == str(path.resolve())
    assert path.exists()
