from __future__ import annotations

import json
from pathlib import Path

from vestigia_manager.discovery import discover_host


EXAMPLE = (
    Path(__file__).resolve().parents[2]
    / "docs"
    / "operation-welcome-home"
    / "installation-manifest.software-only.example.json"
)


def test_missing_root_is_reported_without_creation(tmp_path) -> None:
    root = tmp_path / "new install"

    report = discover_host(root)

    assert report["writes_files"] is False
    assert report["root"]["status"] == "missing"
    assert report["disk"]["free_bytes"] is not None
    assert not root.exists()


def test_empty_root_is_distinguished_from_partial_root(tmp_path) -> None:
    root = tmp_path / "install"
    root.mkdir()

    empty = discover_host(root)
    assert empty["root"]["status"] == "empty"

    (root / "operator-notes.txt").write_text("preserve", encoding="utf-8")
    partial = discover_host(root)
    assert partial["root"]["status"] == "partial"
    assert partial["root"]["unknown_entries"] == ["operator-notes.txt"]
    assert (root / "operator-notes.txt").read_text(encoding="utf-8") == "preserve"


def test_valid_manifest_marks_root_managed_without_creating_layout(tmp_path) -> None:
    root = tmp_path / "install"
    config = root / "Config"
    config.mkdir(parents=True)
    manifest = config / "installation.json"
    manifest.write_bytes(EXAMPLE.read_bytes())

    report = discover_host(root)

    assert report["root"]["status"] == "managed"
    assert report["root"]["manifest"]["valid"] is True
    assert not (root / "Runtime").exists()


def test_path_type_collision_is_reported_and_preserved(tmp_path) -> None:
    root = tmp_path / "install"
    root.mkdir()
    runtime = root / "Runtime"
    runtime.write_text("operator data", encoding="utf-8")

    report = discover_host(root)

    assert report["root"]["status"] == "conflicting"
    assert any("Runtime" in item for item in report["root"]["conflicts"])
    assert runtime.read_text(encoding="utf-8") == "operator data"


def test_operator_disk_threshold_is_reported_as_pass_or_block(tmp_path) -> None:
    root = tmp_path / "install"

    report = discover_host(root, minimum_free_bytes=10**30)

    check = next(item for item in report["checks"] if item["id"] == "disk-space")
    assert check["status"] == "blocked"
    assert check["details"]["meets_minimum"] is False
    assert not root.exists()


def test_discovery_report_contains_only_top_level_names_and_types(tmp_path) -> None:
    root = tmp_path / "install"
    root.mkdir()
    private = root / "private"
    private.mkdir()
    (private / "message-body.txt").write_text("private body", encoding="utf-8")

    encoded = json.dumps(discover_host(root))

    assert "private" in encoded
    assert "message-body.txt" not in encoded
    assert "private body" not in encoded
