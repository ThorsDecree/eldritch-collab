from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import zipfile
from pathlib import Path
from xml.etree import ElementTree

import pytest


pytestmark = pytest.mark.skipif(
    os.name != "nt" or not os.environ.get("VESTIGIA_MANAGER_BOOTSTRAP_BUNDLE"),
    reason="requires the Windows CI bootstrap artifact",
)


def _run_initializer(
    script: Path,
    bundle: Path,
    expected_commit: str | None,
    receipt: Path,
    environment_kind: str = "ci_runner",
) -> subprocess.CompletedProcess[str]:
    powershell = shutil.which("powershell.exe")
    assert powershell, "Windows PowerShell is required for rehearsal-kit acceptance"
    command = [
        powershell,
        "-NoLogo",
        "-NoProfile",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(script),
        "-BundlePath",
        str(bundle),
    ]
    if expected_commit is not None:
        command.extend(["-ExpectedSourceCommit", expected_commit])
    command.extend(["-ReceiptPath", str(receipt), "-EnvironmentKind", environment_kind])
    return subprocess.run(
        command,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )

def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_windows_rehearsal_kit_verifies_exact_artifact_and_writes_path_free_receipt(
    tmp_path: Path,
) -> None:
    manager_root = Path(__file__).resolve().parents[2]
    kit_root = manager_root / "bootstrap" / "rehearsal"
    initializer = kit_root / "Initialize-VESTIGIA-Rehearsal.ps1"
    initializer_cmd = kit_root / "Initialize-VESTIGIA-Rehearsal.cmd"
    sandbox_file = kit_root / "VESTIGIA-Manager-Rehearsal.wsb"
    bundle = Path(os.environ["VESTIGIA_MANAGER_BOOTSTRAP_BUNDLE"])
    sidecar = Path(f"{bundle}.sha256")
    provenance_path = bundle.parent / "windows-rehearsal-provenance.json"

    assert initializer.is_file()
    assert initializer_cmd.is_file()
    initializer_cmd_text = initializer_cmd.read_text(encoding="utf-8")
    assert "Paste the full source commit" not in initializer_cmd_text
    assert "-ExpectedSourceCommit" not in initializer_cmd_text
    assert sidecar.is_file()
    assert provenance_path.is_file()

    with zipfile.ZipFile(bundle) as archive:
        manifest = json.loads(archive.read("manager-bootstrap.json"))
    expected_commit = manifest["source_commit"]
    assert manifest["source_commit"] == expected_commit

    receipt = tmp_path / "Evidence" / "windows-rehearsal-receipt.json"
    accepted = _run_initializer(initializer, bundle, None, receipt)
    assert accepted.returncode == 0, accepted.stdout + accepted.stderr
    result = json.loads(accepted.stdout)
    assert result["verified"] is True
    assert result["source_commit"] == expected_commit
    assert result["bootstrap_sha256"] == _sha256(bundle)
    assert result["wheel_sha256"] == manifest["wheel_sha256"]

    receipt_data = json.loads(receipt.read_text(encoding="utf-8"))
    schema_path = manager_root.parent / "docs" / "operation-welcome-home" / "windows-rehearsal-receipt.v0.1.schema.json"
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    assert receipt_data["schema_version"] == schema["properties"]["schema_version"]["const"]
    assert receipt_data["status"] == "pending"
    assert receipt_data["artifact"]["source_commit"] == expected_commit
    assert receipt_data["artifact"]["bootstrap_sha256"] == _sha256(bundle)
    assert receipt_data["artifact"]["wheel_sha256"] == manifest["wheel_sha256"]
    assert receipt_data["artifact"]["sidecar_verified"] is True
    expected_steps = {
        "bootstrap-entrypoint",
        "guided-installer-open",
        "destination-and-suite",
        "preflight-review",
        "pinned-source-acquisition",
        "installation-confirmation",
        "runtime-and-mcp-environments",
        "manager-restart-rediscovery",
        "no-resident-data-or-credentials",
    }
    assert len(receipt_data["steps"]) == schema["properties"]["steps"]["maxItems"] == 9
    assert {step["step_id"] for step in receipt_data["steps"]} == expected_steps
    assert all(step["status"] == "pending" for step in receipt_data["steps"])
    serialized_receipt = receipt.read_text(encoding="utf-8").casefold()
    assert str(tmp_path).casefold() not in serialized_receipt
    assert str(bundle.parent).casefold() not in serialized_receipt

    missing_bundle_path = tmp_path / "source-checkout" / bundle.name
    missing_bundle_receipt = tmp_path / "Evidence" / "missing-bundle.json"
    missing_bundle = _run_initializer(initializer, missing_bundle_path, None, missing_bundle_receipt)
    missing_bundle_output = (missing_bundle.stdout + missing_bundle.stderr).lower()
    assert missing_bundle.returncode != 0
    assert "source checkout" in missing_bundle_output
    assert "vestigia-manager-bootstrap" in missing_bundle_output
    assert "same folder" in missing_bundle_output or "beside initialize-vestigia-rehearsal.cmd" in missing_bundle_output
    assert not missing_bundle_receipt.exists()

    existing_receipt = tmp_path / "Evidence" / "preserve-this.json"
    existing_bytes = b"existing field evidence\n"
    existing_receipt.write_bytes(existing_bytes)
    rerun = _run_initializer(initializer, bundle, None, existing_receipt)
    assert rerun.returncode == 0, rerun.stdout + rerun.stderr
    rerun_result = json.loads(rerun.stdout)
    new_receipt = Path(rerun_result["receipt_path"])
    assert new_receipt == existing_receipt.with_name("preserve-this-2.json")
    assert existing_receipt.read_bytes() == existing_bytes
    assert new_receipt.is_file()

    # The CI job can validate PR artifacts, but a field run must reject them.
    if os.environ.get("GITHUB_EVENT_NAME") != "push" or os.environ.get("GITHUB_REF") != "refs/heads/main":
        field_receipt = tmp_path / "Evidence" / "pr-artifact-field-run.json"
        field_attempt = _run_initializer(
            initializer,
            bundle,
            None,
            field_receipt,
            environment_kind="windows_sandbox",
        )
        assert field_attempt.returncode != 0
        assert "push artifact from the main branch" in (field_attempt.stdout + field_attempt.stderr)
        assert not field_receipt.exists()

    wrong_commit = "0" * 40 if expected_commit != "0" * 40 else "1" * 40
    rejected_receipt = tmp_path / "Evidence" / "wrong-commit.json"
    rejected = _run_initializer(initializer, bundle, wrong_commit, rejected_receipt)
    assert rejected.returncode != 0
    assert not rejected_receipt.exists()

    mismatched_dir = tmp_path / "mismatched-provenance"
    mismatched_dir.mkdir()
    mismatched_bundle = mismatched_dir / bundle.name
    shutil.copy2(bundle, mismatched_bundle)
    shutil.copy2(sidecar, Path(f"{mismatched_bundle}.sha256"))
    mismatched_provenance_path = mismatched_dir / provenance_path.name
    mismatched_provenance = json.loads(provenance_path.read_text(encoding="utf-8"))
    mismatched_provenance["source_commit"] = wrong_commit
    mismatched_provenance_path.write_text(
        json.dumps(mismatched_provenance),
        encoding="utf-8",
    )
    provenance_receipt = tmp_path / "Evidence" / "mismatched-provenance.json"
    provenance_rejected = _run_initializer(
        initializer,
        mismatched_bundle,
        None,
        provenance_receipt,
    )
    assert provenance_rejected.returncode != 0
    assert "manifest and same-run provenance do not agree" in (
        provenance_rejected.stdout + provenance_rejected.stderr
    )
    assert not provenance_receipt.exists()

    tampered_dir = tmp_path / "tampered-input"
    tampered_dir.mkdir()
    tampered_bundle = tampered_dir / bundle.name
    shutil.copy2(bundle, tampered_bundle)
    shutil.copy2(sidecar, Path(f"{tampered_bundle}.sha256"))
    shutil.copy2(provenance_path, tampered_dir / provenance_path.name)
    with tampered_bundle.open("ab") as stream:
        stream.write(b"rehearsal-kit-integrity-check")
    tampered_receipt = tmp_path / "Evidence" / "tampered-bundle.json"
    tampered = _run_initializer(initializer, tampered_bundle, expected_commit, tampered_receipt)
    assert tampered.returncode != 0
    assert "sidecar" in (tampered.stdout + tampered.stderr).lower()
    assert not tampered_receipt.exists()

    sandbox = ElementTree.parse(sandbox_file).getroot()
    assert sandbox.findtext("Networking") == "Enable"
    assert sandbox.findtext("ClipboardRedirection") == "Disable"
    mapped = sandbox.findall("./MappedFolders/MappedFolder")
    assert len(mapped) == 2
    mappings = {
        item.findtext("SandboxFolder"): item.findtext("ReadOnly")
        for item in mapped
    }
    assert mappings == {
        r"C:\VESTIGIA-Rehearsal\Input": "true",
        r"C:\VESTIGIA-Rehearsal\Evidence": "false",
    }
