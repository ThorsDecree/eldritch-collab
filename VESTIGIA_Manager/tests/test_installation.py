from __future__ import annotations

import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

import vestigia_manager.acquisition as acquisition
import vestigia_manager.installation as installation
from vestigia_manager.catalog import validate_catalog


_COMMIT = "a" * 40
_REPOSITORY = "https://example.com/eldritch-collab.git"
_ORIGIN = "bundled:suite-catalog.v0.1.json"


def _catalog() -> dict:
    source = {"kind": "git-commit", "repository": _REPOSITORY, "commit": _COMMIT}
    evidence = {
        "kind": "github-actions",
        "pull_request": 1,
        "run_id": 2,
        "tested_commit": _COMMIT,
        "summary": "synthetic installation fixture",
    }
    catalog = {
        "schema_version": "vestigia.suite-catalog.v0.1",
        "catalog_id": "installation-test-catalog",
        "suites": [{
            "id": "installation-test-suite",
            "channel": "development",
            "label": "Installation test suite",
            "components": [
                {
                    "id": "runtime",
                    "kind": "runtime",
                    "version": "1.2.3",
                    "source": source,
                    "project_path": "VESTIGIA_Runtime",
                    "install_path": "Runtime",
                    "environment_ids": ["runtime"],
                    "extras": ["web-ui", "mcp-context"],
                    "install_method": "python-package",
                },
                {
                    "id": "mcp-server",
                    "kind": "mcp-server",
                    "version": "1.2.3",
                    "source": source,
                    "project_path": "VESTIGIA_MCP_Server",
                    "install_path": "MCP_Server",
                    "environment_ids": ["runtime", "house-mcp"],
                    "extras": [],
                    "install_method": "python-package",
                },
            ],
            "environments": [
                {
                    "id": "runtime",
                    "path": "Runtime/.venv",
                    "component_ids": ["runtime", "mcp-server"],
                },
                {
                    "id": "house-mcp",
                    "path": "MCP_Server/.venv",
                    "component_ids": ["mcp-server"],
                },
            ],
            "tested_matrix": [{
                "platform": acquisition.platform_id(platform.system()),
                "python": f"{sys.version_info.major}.{sys.version_info.minor}",
            }],
            "evidence": evidence,
            "estimated_install_bytes": 1,
        }],
    }
    validate_catalog(catalog)
    return catalog


def _archive(path: Path) -> None:
    work = path.parent / "source-fixture"
    runtime = work / "VESTIGIA_Runtime"
    mcp = work / "VESTIGIA_MCP_Server"
    runtime.mkdir(parents=True)
    mcp.mkdir(parents=True)
    (runtime / "pyproject.toml").write_text(
        '[project]\\nname = "vestigia-runtime"\\nversion = "1.2.3"\\n',
        encoding="utf-8",
    )
    (runtime / "src.txt").write_text("runtime fixture", encoding="utf-8")
    helper = runtime / "tools" / "prepare_environment.py"
    helper.parent.mkdir()
    helper.write_text("raise SystemExit('the test must mock this helper')\\n", encoding="utf-8")
    (mcp / "pyproject.toml").write_text(
        '[project]\\nname = "vestigia-mcp-server"\\nversion = "1.2.3"\\n',
        encoding="utf-8",
    )
    (mcp / "src.txt").write_text("MCP fixture", encoding="utf-8")
    with tarfile.open(path, "w") as bundle:
        bundle.add(runtime, arcname="VESTIGIA_Runtime")
        bundle.add(mcp, arcname="VESTIGIA_MCP_Server")


def _acquired(monkeypatch, tmp_path: Path) -> tuple[Path, Path]:
    catalog = _catalog()
    root = tmp_path / "VESTIGIA Home"
    plan_path = tmp_path / "plan.json"
    suite = catalog["suites"][0]
    plan = {
        "schema_version": "vestigia.install-plan.v0.1",
        "writes_files": False,
        "executable": False,
        "readiness": "ready_for_2a3_execution",
        "blocking_checks": [],
        "root": {"resolved_path": str(root.resolve()), "status": "missing"},
        "host": {
            "system": platform.system(),
            "python": {"version": platform.python_version()},
        },
        "disk": {"minimum_free_bytes": 1},
        "candidate_sources": acquisition._suite_report(catalog, _ORIGIN, suite),
    }
    plan_path.write_text(json.dumps(plan), encoding="utf-8")
    archive_path = tmp_path / "source.tar"
    _archive(archive_path)

    def export(_repository, commit, destination, _cache):
        shutil.copyfile(archive_path, destination)
        return {
            "resolved_commit": commit,
            "archive_sha256": acquisition._sha256_file(destination),
            "archive_bytes": destination.stat().st_size,
        }

    monkeypatch.setattr(acquisition, "load_catalog", lambda _path=None: (catalog, _ORIGIN))
    monkeypatch.setattr(acquisition, "_export_git_archive", export)
    receipt = acquisition.acquire_plan(plan_path, root)
    return root, Path(receipt["transaction_path"]) / "acquisition.json"


def _fake_prepare(command: list[str], *, prepare_result: int = 0, create_environments: bool = True):
    if "--runtime-root" in command:
        runtime_root = Path(command[command.index("--runtime-root") + 1])
        mcp_root = Path(command[command.index("--mcp-root") + 1])
        if prepare_result:
            return subprocess.CompletedProcess(command, prepare_result, "", "package setup failed")
        if create_environments:
            scripts = "Scripts" if os.name == "nt" else "bin"
            suffix = ".exe" if os.name == "nt" else ""
            for package_root in (runtime_root, mcp_root):
                scripts_root = package_root / ".venv" / scripts
                scripts_root.mkdir(parents=True)
                (scripts_root / ("python.exe" if os.name == "nt" else "python")).write_text("", encoding="utf-8")
                (scripts_root / f"vestigia-mcp{suffix}").write_text("", encoding="utf-8")
            runtime_scripts = runtime_root / ".venv" / scripts
            (runtime_scripts / f"vestigia{suffix}").write_text("", encoding="utf-8")
    return subprocess.CompletedProcess(command, 0, "", "")


def test_apply_installs_verified_components_and_commits_software_manifest(monkeypatch, tmp_path) -> None:
    root, acquisition_receipt = _acquired(monkeypatch, tmp_path)
    monkeypatch.setattr(installation.subprocess, "run", lambda command, **_kwargs: _fake_prepare(command))

    result = installation.apply_acquisition(acquisition_receipt, root)

    manifest_path = root / "Config" / "installation.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert result["status"] == "verified"
    assert result["manifest_written"] is True
    assert manifest["schema_version"] == "vestigia.installation.v0.1"
    assert manifest["homes"] == []
    assert {item["id"] for item in manifest["components"]} == {"runtime", "mcp-server"}
    runtime = next(item for item in manifest["components"] if item["id"] == "runtime")
    assert runtime["extras"] == ["web-ui", "mcp-context"]
    assert {item["id"] for item in manifest["environments"]} == {"runtime", "house-mcp"}
    assert all((root / path / ".venv").is_dir() for path in ("Runtime", "MCP_Server"))
    assert not (root / "Recovery" / "install.lock").exists()
    stored_receipt = json.loads(
        (Path(result["transaction_path"]) / "installation-receipt.json").read_text(encoding="utf-8")
    )
    assert stored_receipt["status"] == "verified"
    assert stored_receipt["steps"][-1]["id"] == "commit-manifest"


def test_repeated_install_does_not_replace_existing_manifest(monkeypatch, tmp_path) -> None:
    root, acquisition_receipt = _acquired(monkeypatch, tmp_path)
    monkeypatch.setattr(installation.subprocess, "run", lambda command, **_kwargs: _fake_prepare(command))
    first = installation.apply_acquisition(acquisition_receipt, root)
    manifest_path = root / "Config" / "installation.json"
    original = manifest_path.read_bytes()

    with pytest.raises(installation.InstallationError, match="root changed after acquisition"):
        installation.apply_acquisition(acquisition_receipt, root)

    assert manifest_path.read_bytes() == original
    assert first["manifest_written"] is True


def test_prepare_failure_keeps_failure_receipt_and_does_not_commit_manifest(monkeypatch, tmp_path) -> None:
    root, acquisition_receipt = _acquired(monkeypatch, tmp_path)
    monkeypatch.setattr(
        installation.subprocess,
        "run",
        lambda command, **_kwargs: _fake_prepare(command, prepare_result=2),
    )

    with pytest.raises(installation.InstallationError, match="environment preparation"):
        installation.apply_acquisition(acquisition_receipt, root)

    transaction = Path(acquisition_receipt).parent
    receipt = json.loads((transaction / "installation-receipt.json").read_text(encoding="utf-8"))
    assert receipt["status"] == "failed"
    assert receipt["current_step"] == "prepare-environments"
    assert not receipt["manifest_written"]
    assert not (root / "Config" / "installation.json").exists()
    assert not (root / "Recovery" / "install.lock").exists()


def test_verification_failure_does_not_commit_manifest(monkeypatch, tmp_path) -> None:
    root, acquisition_receipt = _acquired(monkeypatch, tmp_path)
    monkeypatch.setattr(
        installation.subprocess,
        "run",
        lambda command, **_kwargs: _fake_prepare(command, create_environments=False),
    )

    with pytest.raises(installation.InstallationError, match="has no Python interpreter"):
        installation.apply_acquisition(acquisition_receipt, root)

    receipt = json.loads(
        (Path(acquisition_receipt).parent / "installation-receipt.json").read_text(encoding="utf-8")
    )
    assert receipt["status"] == "failed"
    assert receipt["current_step"] == "verify-environments"
    assert not (root / "Config" / "installation.json").exists()


def test_changed_staged_source_is_rejected_before_managed_writes(monkeypatch, tmp_path) -> None:
    root, acquisition_receipt = _acquired(monkeypatch, tmp_path)
    receipt = json.loads(acquisition_receipt.read_text(encoding="utf-8"))
    runtime = next(item for item in receipt["components"] if item["id"] == "runtime")
    (Path(runtime["staged_path"]) / "src.txt").write_text("tampered", encoding="utf-8")

    with pytest.raises(installation.InstallationError, match="staged files changed"):
        installation.apply_acquisition(acquisition_receipt, root)

    assert set(path.name for path in root.iterdir()) == {"Recovery"}
    assert not (root / "Config" / "installation.json").exists()


def test_existing_root_change_is_preserved_and_rejected(monkeypatch, tmp_path) -> None:
    root, acquisition_receipt = _acquired(monkeypatch, tmp_path)
    sentinel = root / "operator-notes.txt"
    sentinel.write_text("keep me", encoding="utf-8")

    with pytest.raises(installation.InstallationError, match="root changed after acquisition"):
        installation.apply_acquisition(acquisition_receipt, root)

    assert sentinel.read_text(encoding="utf-8") == "keep me"
    assert not (root / "Runtime").exists()
    assert not (root / "Config" / "installation.json").exists()


def test_install_confirmation_cancellation_has_no_effects(monkeypatch, tmp_path, capsys) -> None:
    import vestigia_manager.cli as cli

    root = tmp_path / "install"
    preview = {
        "root": str(root),
        "suite_id": "fixture",
        "catalog_id": "catalog",
        "python_version": "3.12",
        "python_executable": "python",
        "components": [{
            "id": "runtime",
            "version": "1.2.3",
            "install_path": "Runtime",
            "extras": [],
            "source": f"{_REPOSITORY} at {_COMMIT}",
        }],
        "environments": [{"id": "runtime", "path": "Runtime/.venv", "component_ids": ["runtime"]}],
        "manifest_path": str(root / "Config" / "installation.json"),
    }
    monkeypatch.setattr(cli, "preview_install", lambda *_args: preview)
    monkeypatch.setattr("builtins.input", lambda *_args: "no")
    monkeypatch.setattr(cli, "apply_acquisition", lambda *_args: pytest.fail("cancelled install must not apply"))

    assert cli.main(["install", "apply", "--root", str(root), "--receipt", str(tmp_path / "acquisition.json")]) == 1
    output = capsys.readouterr().out
    assert "source:" in output
    assert "Installation cancelled." in output
    assert not root.exists()
