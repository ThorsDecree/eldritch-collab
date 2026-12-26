from __future__ import annotations

import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import tarfile
import venv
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
        '[project]\nname = "vestigia-runtime"\nversion = "1.2.3"\n',
        encoding="utf-8",
    )
    (runtime / "src.txt").write_text("runtime fixture", encoding="utf-8")
    helper = runtime / "tools" / "prepare_environment.py"
    helper.parent.mkdir()
    helper.write_text("raise SystemExit('the test must mock this helper')\n", encoding="utf-8")
    (mcp / "pyproject.toml").write_text(
        '[project]\nname = "vestigia-mcp-server"\nversion = "1.2.3"\n',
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
                environment_root = package_root / ".venv"
                scripts_root = environment_root / scripts
                scripts_root.mkdir(parents=True, exist_ok=True)
                (environment_root / "pyvenv.cfg").write_text("home = test-python\n", encoding="utf-8")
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



def test_failed_install_can_resume_after_environment_setup_recovers(monkeypatch, tmp_path) -> None:
    root, acquisition_receipt = _acquired(monkeypatch, tmp_path)
    attempts = 0

    def prepare(command, **_kwargs):
        nonlocal attempts
        attempts += 1
        return _fake_prepare(command, prepare_result=2 if attempts == 1 else 0)

    monkeypatch.setattr(installation.subprocess, "run", prepare)
    with pytest.raises(installation.InstallationError, match="environment preparation"):
        installation.apply_acquisition(acquisition_receipt, root)

    receipt = installation.apply_acquisition(acquisition_receipt, root, resume=True)

    assert attempts >= 2
    assert receipt["status"] == "verified"
    assert (root / "Config" / "installation.json").is_file()
    assert not (root / "Recovery" / "install.lock").exists()


def test_interrupted_manifest_commit_can_be_finalized_without_reinstall(monkeypatch, tmp_path) -> None:
    import vestigia_manager.recovery as recovery

    root, acquisition_receipt = _acquired(monkeypatch, tmp_path)
    monkeypatch.setattr(installation.subprocess, "run", lambda command, **_kwargs: _fake_prepare(command))
    original_atomic_json = installation._atomic_json
    interrupted = False

    def fail_once_after_manifest(path, value):
        nonlocal interrupted
        commit = next((step for step in value.get("steps", []) if step.get("id") == "commit-manifest"), None)
        if (
            not interrupted
            and path.name == "installation-receipt.json"
            and value.get("current_step") == "commit-manifest"
            and commit is not None
            and commit.get("status") == "passed"
        ):
            interrupted = True
            raise KeyboardInterrupt()
        return original_atomic_json(path, value)

    monkeypatch.setattr(installation, "_atomic_json", fail_once_after_manifest)
    with pytest.raises(KeyboardInterrupt):
        installation.apply_acquisition(acquisition_receipt, root)
    monkeypatch.setattr(installation, "_atomic_json", original_atomic_json)

    report = recovery.inspect_recovery(acquisition_receipt, root)
    assert report["status"] == "finalizable"
    changed = root / "Runtime" / "src.txt"
    original_text = changed.read_text(encoding="utf-8")
    changed.write_text("changed after manifest commit", encoding="utf-8")
    assert recovery.inspect_recovery(acquisition_receipt, root)["status"] == "blocked"
    with pytest.raises(installation.InstallationError, match="component changed"):
        recovery.finalize_installation(acquisition_receipt, root)
    changed.write_text(original_text, encoding="utf-8")
    result = recovery.finalize_installation(acquisition_receipt, root)
    assert result["status"] == "verified"
    assert report["manifest"] == "matches_candidate"


def test_stale_same_host_lock_requires_and_allows_explicit_unlock(monkeypatch, tmp_path) -> None:
    import socket
    import vestigia_manager.recovery as recovery

    root, acquisition_receipt = _acquired(monkeypatch, tmp_path)
    lock_path = root / "Recovery" / "install.lock"
    lock_path.write_text(json.dumps({
        "schema_version": "vestigia.install-lock.v0.1",
        "transaction_id": json.loads(acquisition_receipt.read_text(encoding="utf-8"))["transaction_id"],
        "token": "test-token",
        "hostname": socket.gethostname(),
        "pid": 2**30,
        "started_at": "2026-12-26T00:00:00Z",
    }), encoding="utf-8")

    report = recovery.inspect_recovery(acquisition_receipt, root)
    assert report["lock"]["state"] == "stale"
    assert report["actions"] == ["unlock", "inspect"]
    result = recovery.remove_stale_lock(acquisition_receipt, root)
    assert result["status"] == "stale_lock_removed"
    assert not lock_path.exists()


def test_rollback_removes_only_matching_incomplete_installation(monkeypatch, tmp_path) -> None:
    import vestigia_manager.recovery as recovery

    root, acquisition_receipt = _acquired(monkeypatch, tmp_path)
    monkeypatch.setattr(
        installation.subprocess,
        "run",
        lambda command, **_kwargs: _fake_prepare(command, prepare_result=2),
    )
    with pytest.raises(installation.InstallationError):
        installation.apply_acquisition(acquisition_receipt, root)

    result = recovery.rollback_installation(acquisition_receipt, root)

    assert result["status"] == "rolled_back"
    assert not (root / "Runtime").exists()
    assert not (root / "MCP_Server").exists()
    assert not (root / "Config" / "installation.json").exists()
    assert {path.name for path in root.iterdir()} == {"Recovery"}


def test_rollback_preserves_changed_component_and_stops(monkeypatch, tmp_path) -> None:
    import vestigia_manager.recovery as recovery

    root, acquisition_receipt = _acquired(monkeypatch, tmp_path)
    monkeypatch.setattr(
        installation.subprocess,
        "run",
        lambda command, **_kwargs: _fake_prepare(command, prepare_result=2),
    )
    with pytest.raises(installation.InstallationError):
        installation.apply_acquisition(acquisition_receipt, root)
    changed = root / "Runtime" / "src.txt"
    changed.write_text("operator edit", encoding="utf-8")

    with pytest.raises(installation.InstallationError, match="changed or unsafe"):
        recovery.rollback_installation(acquisition_receipt, root)

    assert changed.read_text(encoding="utf-8") == "operator edit"


def test_rollback_blocks_unsafe_environment_before_marking_transaction(monkeypatch, tmp_path) -> None:
    import vestigia_manager.recovery as recovery

    root, acquisition_receipt = _acquired(monkeypatch, tmp_path)
    monkeypatch.setattr(
        installation.subprocess,
        "run",
        lambda command, **_kwargs: _fake_prepare(command, prepare_result=2),
    )
    with pytest.raises(installation.InstallationError):
        installation.apply_acquisition(acquisition_receipt, root)

    environment = root / "Runtime" / ".venv"
    environment.mkdir()
    marker = environment / "unsafe-marker"
    marker.write_text("simulated reparse point", encoding="utf-8")
    marker_info = marker.lstat()
    marker_identity = (marker_info.st_ino, marker_info.st_mtime_ns, marker_info.st_size)
    monkeypatch.setattr(
        recovery,
        "_is_reparse_info",
        lambda info: (info.st_ino, info.st_mtime_ns, info.st_size) == marker_identity,
    )

    report = recovery.inspect_recovery(acquisition_receipt, root)
    assert next(item for item in report["environments"] if item["id"] == "runtime")["state"] == "unsafe"
    assert "rollback" not in report["actions"]

    receipt_path = Path(acquisition_receipt).parent / "installation-receipt.json"
    with pytest.raises(installation.InstallationError, match="environment runtime is unsafe"):
        recovery.rollback_installation(acquisition_receipt, root)

    assert json.loads(receipt_path.read_text(encoding="utf-8"))["status"] == "failed"
    assert marker.is_file()
    assert (root / "Runtime" / "src.txt").is_file()
    assert not (root / "Recovery" / "install.lock").exists()


def test_real_venv_interpreter_identity_accepts_supported_posix_symlink(tmp_path) -> None:
    environment = tmp_path / "isolated-env"
    venv.EnvBuilder(with_pip=False, symlinks=(os.name != "nt")).create(environment)
    python = environment / ("Scripts/python.exe" if os.name == "nt" else "bin/python")

    installation._validate_environment_python(environment, python, windows=(os.name == "nt"))
    result = subprocess.run(
        [str(python), "-I", "-c", "import sys; from pathlib import Path; assert Path(sys.prefix).resolve() == Path(sys.argv[1]).resolve()", str(environment)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0


def test_windows_reparse_attribute_is_detected() -> None:
    class FakeStat:
        st_file_attributes = 0x400

    assert installation._is_reparse_info(FakeStat()) is True


def test_recover_cli_requires_exact_confirmation(monkeypatch, tmp_path, capsys) -> None:
    import vestigia_manager.cli as cli

    receipt = tmp_path / "acquisition.json"
    root = tmp_path / "install"
    report = {
        "status": "resumable",
        "transaction_id": "txn-20261226T000000Z-abcdef01",
        "lock": {"state": "absent"},
        "manifest": "absent",
        "components": [],
        "environments": [],
        "actions": ["resume", "rollback", "inspect"],
        "blockers": [],
    }
    monkeypatch.setattr(cli, "inspect_recovery", lambda *_args: report)
    monkeypatch.setattr("builtins.input", lambda *_args: "no")
    monkeypatch.setattr(cli, "perform_recovery", lambda *_args: pytest.fail("cancelled recovery must not run"))

    result = cli.main([
        "install", "recover", "--root", str(root), "--receipt", str(receipt),
        "--action", "rollback",
    ])

    assert result == 1
    assert "Recovery cancelled." in capsys.readouterr().out



@pytest.mark.parametrize(
    "step_id",
    ["materialize-layout", "copy-components", "prepare-environments", "verify-environments", "validate-manifest", "commit-manifest"],
)
def test_interruption_after_durable_checkpoint_can_resume(monkeypatch, tmp_path, step_id) -> None:
    root, acquisition_receipt = _acquired(monkeypatch, tmp_path)
    monkeypatch.setattr(installation.subprocess, "run", lambda command, **_kwargs: _fake_prepare(command))
    original_checkpoint = installation._checkpoint
    interrupted = False

    def interrupt_after_checkpoint(receipt, path, current_step, status, detail=None):
        nonlocal interrupted
        original_checkpoint(receipt, path, current_step, status, detail)
        if not interrupted and current_step == step_id and status == "passed":
            interrupted = True
            raise KeyboardInterrupt()

    monkeypatch.setattr(installation, "_checkpoint", interrupt_after_checkpoint)
    with pytest.raises(KeyboardInterrupt):
        installation.apply_acquisition(acquisition_receipt, root)
    monkeypatch.setattr(installation, "_checkpoint", original_checkpoint)

    result = installation.apply_acquisition(acquisition_receipt, root, resume=True)

    assert interrupted is True
    assert result["status"] == "verified"
    assert (root / "Config" / "installation.json").is_file()


def test_rollback_accepts_partial_copy_only_when_every_file_matches_stage(monkeypatch, tmp_path) -> None:
    import vestigia_manager.recovery as recovery

    root, acquisition_receipt = _acquired(monkeypatch, tmp_path)
    original_copytree = installation.shutil.copytree
    copied_once = False

    def interrupted_copy(source, destination, **kwargs):
        nonlocal copied_once
        if not copied_once:
            copied_once = True
            Path(destination).mkdir()
            shutil.copyfile(Path(source) / "src.txt", Path(destination) / "src.txt")
            raise OSError("simulated interruption during copy")
        return original_copytree(source, destination, **kwargs)

    monkeypatch.setattr(installation.shutil, "copytree", interrupted_copy)
    with pytest.raises(installation.InstallationError):
        installation.apply_acquisition(acquisition_receipt, root)

    result = recovery.rollback_installation(acquisition_receipt, root)

    assert result["status"] == "rolled_back"
    assert not (root / "Runtime").exists()
    assert {path.name for path in root.iterdir()} == {"Recovery"}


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
