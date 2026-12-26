from __future__ import annotations

import json
from pathlib import Path

from vestigia_manager.planning import build_install_plan, format_install_plan


EXAMPLE = (
    Path(__file__).resolve().parents[2]
    / "docs"
    / "operation-welcome-home"
    / "installation-manifest.software-only.example.json"
)


def test_plan_without_source_selection_is_explicitly_blocked_and_read_only(tmp_path) -> None:
    root = tmp_path / "new install"

    plan = build_install_plan(root)

    assert plan["writes_files"] is False
    assert plan["executable"] is False
    assert plan["candidate_sources"]["status"] == "missing"
    assert "component-sources" in plan["blocking_checks"]
    assert plan["candidate_sources"]["available_suites"] == ["development-a4ab618"]
    assert not root.exists()


def test_explicit_manifest_reports_exact_source_pins_and_unverified_compatibility(tmp_path) -> None:
    root = tmp_path / "new install"
    candidate = tmp_path / "candidate.json"
    candidate.write_bytes(EXAMPLE.read_bytes())

    plan = build_install_plan(root, candidate_manifest=candidate, minimum_free_bytes=1)

    assert plan["candidate_sources"]["status"] == "pinned"
    assert len(plan["candidate_sources"]["components"]) == 2
    assert all(item["immutable_pin"] for item in plan["candidate_sources"]["components"])
    assert next(item for item in plan["checks"] if item["id"] == "component-compatibility")["blocks_apply"] is True
    assert plan["readiness"] == "blocked"
    assert not root.exists()


def test_release_digest_without_artifact_locator_blocks_acquisition(tmp_path) -> None:
    candidate_data = json.loads(EXAMPLE.read_text(encoding="utf-8"))
    for component in candidate_data["components"]:
        component["version"] = "1.0.0"
        component["source"] = {"kind": "release", "artifact_sha256": "a" * 64}
    candidate = tmp_path / "candidate.json"
    candidate.write_text(json.dumps(candidate_data), encoding="utf-8")

    plan = build_install_plan(tmp_path / "install", candidate_manifest=candidate, minimum_free_bytes=1)

    assert plan["candidate_sources"]["status"] == "pinned"
    assert "component-sources" in plan["blocking_checks"]
    source_check = next(item for item in plan["checks"] if item["id"] == "component-sources")
    assert "no artifact locator" in " ".join(source_check["details"]["issues"])


def test_invalid_candidate_is_reported_without_raising(tmp_path) -> None:
    candidate = tmp_path / "invalid.json"
    candidate.write_text("{}", encoding="utf-8")

    plan = build_install_plan(tmp_path / "install", candidate_manifest=candidate)

    assert plan["candidate_sources"]["status"] == "invalid"
    assert "component-sources" in plan["blocking_checks"]
    assert "Candidate manifest could not be validated" in format_install_plan(plan)


def test_catalog_suite_resolves_exact_source_and_compatibility(monkeypatch, tmp_path) -> None:
    import vestigia_manager.planning as planning

    monkeypatch.setattr(planning, "platform_id", lambda _system: "windows")
    plan = build_install_plan(
        tmp_path / "install",
        suite_id="development-a4ab618",
        minimum_free_bytes=1,
    )

    assert plan["candidate_sources"]["status"] == "pinned"
    assert plan["candidate_sources"]["compatibility"] == "verified"
    assert plan["candidate_sources"]["components"][0]["commit"] == "a4ab6181202b2eafd97681674883da66ddced858"
    assert next(item for item in plan["checks"] if item["id"] == "component-compatibility")["status"] == "passed"
    assert "disk-estimate" not in plan["blocking_checks"]


def test_catalog_suite_outside_tested_matrix_is_blocked(monkeypatch, tmp_path) -> None:
    import vestigia_manager.planning as planning

    monkeypatch.setattr(planning, "platform_id", lambda _system: "macos")
    plan = build_install_plan(
        tmp_path / "install",
        suite_id="development-a4ab618",
        minimum_free_bytes=1,
    )

    check = next(item for item in plan["checks"] if item["id"] == "component-compatibility")
    assert check["status"] == "blocked"
    assert check["details"]["compatibility"] == "unsupported"


def test_plan_text_and_json_model_are_stable_and_read_only(tmp_path) -> None:
    root = tmp_path / "install"
    plan = build_install_plan(root)
    rendered = format_install_plan(plan)

    assert "Proposed actions (not run):" in rendered
    assert json.loads(json.dumps(plan))["schema_version"] == "vestigia.install-plan.v0.1"
    assert plan["actions"]
    assert all(action["writes_files"] is True for action in plan["actions"])
    assert not root.exists()
