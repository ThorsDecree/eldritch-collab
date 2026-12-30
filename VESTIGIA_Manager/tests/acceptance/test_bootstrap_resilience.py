from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path
from typing import Any

import pytest


pytestmark = pytest.mark.skipif(
    os.name != "nt" or not os.environ.get("VESTIGIA_MANAGER_BOOTSTRAP_BUNDLE"),
    reason="requires the Windows CI bootstrap bundle",
)


def _run_bootstrap(
    bundle_dir: Path,
    install_root: Path,
    state_root: Path,
    *,
    confirm: bool = False,
    env_overrides: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    powershell = shutil.which("powershell.exe") or shutil.which("powershell")
    assert powershell, "Windows PowerShell is required for bootstrap acceptance"
    command = [
        powershell,
        "-NoLogo",
        "-NoProfile",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(bundle_dir / "Bootstrap-VESTIGIA-Manager.ps1"),
        "-InstallRoot",
        str(install_root),
        "-StateRoot",
        str(state_root),
        "-SkipLaunch",
    ]
    environment = os.environ.copy()
    if env_overrides:
        environment.update(env_overrides)
    return subprocess.run(
        command,
        input="SET UP MANAGER\n" if confirm else "",
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
        env=environment,
    )


def _receipt(state_root: Path) -> dict[str, Any]:
    path = state_root / "bootstrap-receipt.json"
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _copy_bundle(source: Path, target: Path) -> Path:
    shutil.copytree(source, target)
    return target


def _record(
    scenarios: list[dict[str, Any]],
    scenario_id: str,
    receipt: dict[str, Any],
    checks: dict[str, bool],
    fixtures: dict[Path, str],
) -> None:
    checks["receipt_written"] = bool(receipt)
    checks["external_home_and_credentials_unchanged"] = all(
        path.is_file() and _digest(path) == digest for path, digest in fixtures.items()
    )
    scenarios.append(
        {
            "scenario_id": scenario_id,
            "result": "passed" if all(checks.values()) else "failed",
            "receipt_status": receipt.get("status", "missing"),
            "receipt_phase": receipt.get("phase", "missing"),
            "checks": checks,
        }
    )


def test_windows_bootstrap_resilience_matrix(tmp_path: Path) -> None:
    source_bundle = Path(os.environ["VESTIGIA_MANAGER_BOOTSTRAP_BUNDLE"])
    extracted = tmp_path / "bootstrap bundle – café"
    extracted.mkdir()
    with zipfile.ZipFile(source_bundle) as archive:
        archive.extractall(extracted)
    manifest = json.loads((extracted / "manager-bootstrap.json").read_text(encoding="utf-8"))

    home = tmp_path / "resident Home – preserve"
    home.mkdir()
    home_sentinel = home / "resident-data.txt"
    home_sentinel.write_text("synthetic resident data", encoding="utf-8")
    credential_sentinel = tmp_path / "credential fixture – preserve.txt"
    credential_sentinel.write_text("synthetic credential marker", encoding="utf-8")
    fixtures = {
        home_sentinel: _digest(home_sentinel),
        credential_sentinel: _digest(credential_sentinel),
    }

    scenarios: list[dict[str, Any]] = []
    paths_for_redaction: list[Path] = [tmp_path, home, credential_sentinel]

    # No Python: the bootstrap can still record a receipt, but cannot create the destination.
    no_python_bundle = _copy_bundle(extracted, tmp_path / "case-missing-python-bundle")
    no_python_destination = tmp_path / "case-missing-python-destination"
    no_python_state = tmp_path / "case-missing-python-state"
    empty_path = tmp_path / "case-empty-path"
    empty_path.mkdir()
    no_python = _run_bootstrap(
        no_python_bundle,
        no_python_destination,
        no_python_state,
        env_overrides={"PATH": str(empty_path)},
    )
    no_python_receipt = _receipt(no_python_state)
    no_python_detail = str(no_python_receipt.get("failure_detail", "")).lower()
    no_python_next = str(no_python_receipt.get("next_step", "")).lower()
    _record(
        scenarios,
        "missing-python",
        no_python_receipt,
        {
            "stopped_before_destination": no_python.returncode != 0 and not no_python_destination.exists(),
            "names_tested_python_versions": "3.11" in no_python_detail and "3.14" in no_python_detail,
            "offers_prerequisite_preparation": "prepare-vestigia.cmd" in no_python_next and "after you confirm" in no_python_next,
        },
        fixtures,
    )
    paths_for_redaction.extend((no_python_destination, no_python_state, empty_path))

    # Missing Git: expose only the selected test Python directory on PATH.
    no_git_bundle = _copy_bundle(extracted, tmp_path / "case-missing-git-bundle")
    no_git_destination = tmp_path / "case-missing-git-destination"
    no_git_state = tmp_path / "case-missing-git-state"
    python_only_path = Path(sys.executable).parent
    no_git = _run_bootstrap(
        no_git_bundle,
        no_git_destination,
        no_git_state,
        env_overrides={"PATH": str(python_only_path)},
    )
    no_git_receipt = _receipt(no_git_state)
    no_git_detail = str(no_git_receipt.get("failure_detail", "")).lower()
    no_git_next = str(no_git_receipt.get("next_step", "")).lower()
    _record(
        scenarios,
        "missing-git",
        no_git_receipt,
        {
            "stopped_before_destination": no_git.returncode != 0 and not no_git_destination.exists(),
            "identifies_git_for_windows": "git for windows" in no_git_detail,
            "offers_prerequisite_preparation": "prepare-vestigia.cmd" in no_git_next and "after you confirm" in no_git_next,
        },
        fixtures,
    )
    paths_for_redaction.extend((no_git_destination, no_git_state))

    # A changed wheel must be rejected before the install root is created.
    changed_bundle = _copy_bundle(extracted, tmp_path / "case-changed-wheel-bundle")
    changed_wheel = next(changed_bundle.glob("vestigia_manager-*-py3-none-any.whl"))
    with changed_wheel.open("ab") as stream:
        stream.write(b"controlled checksum change")
    changed_destination = tmp_path / "case-changed-wheel-destination"
    changed_state = tmp_path / "case-changed-wheel-state"
    changed = _run_bootstrap(changed_bundle, changed_destination, changed_state)
    changed_receipt = _receipt(changed_state)
    changed_detail = str(changed_receipt.get("failure_detail", "")).lower()
    changed_next = str(changed_receipt.get("next_step", "")).lower()
    _record(
        scenarios,
        "changed-wheel-checksum",
        changed_receipt,
        {
            "stopped_before_destination": changed.returncode != 0 and not changed_destination.exists(),
            "identifies_checksum_failure": "checksum" in changed_detail,
            "offers_verified_bundle_restore": "download the complete ci bootstrap artifact" in changed_next,
        },
        fixtures,
    )
    paths_for_redaction.extend((changed_destination, changed_state))

    # An incomplete archive identifies the missing wheel and gives a restore action.
    incomplete_bundle = _copy_bundle(extracted, tmp_path / "case-incomplete-bundle")
    missing_wheel = next(incomplete_bundle.glob("vestigia_manager-*-py3-none-any.whl"))
    missing_wheel.unlink()
    incomplete_destination = tmp_path / "case-incomplete-destination"
    incomplete_state = tmp_path / "case-incomplete-state"
    incomplete = _run_bootstrap(incomplete_bundle, incomplete_destination, incomplete_state)
    incomplete_receipt = _receipt(incomplete_state)
    incomplete_detail = str(incomplete_receipt.get("failure_detail", "")).lower()
    incomplete_next = str(incomplete_receipt.get("next_step", "")).lower()
    _record(
        scenarios,
        "incomplete-bundle",
        incomplete_receipt,
        {
            "stopped_before_destination": incomplete.returncode != 0 and not incomplete_destination.exists(),
            "identifies_missing_wheel": "package wheel is missing" in incomplete_detail,
            "offers_bundle_restore": "restore the complete bundle" in incomplete_next,
        },
        fixtures,
    )
    paths_for_redaction.extend((incomplete_destination, incomplete_state))

    # Patch only the child Python process so venv creation leaves a controlled partial directory.
    interrupted_bundle = _copy_bundle(extracted, tmp_path / "case-interrupted-venv-bundle")
    interruption_support = tmp_path / "case-interruption-support"
    interruption_support.mkdir()
    (interruption_support / "sitecustomize.py").write_text(
        "import os\n"
        "from pathlib import Path\n"
        "if os.environ.get('VESTIGIA_MANAGER_TEST_INTERRUPT_VENV') == '1':\n"
        "    import venv\n"
        "    def interrupt_create(self, env_dir, *args, **kwargs):\n"
        "        root = Path(env_dir)\n"
        "        root.mkdir(parents=True, exist_ok=True)\n"
        "        (root / 'controlled-interruption.txt').write_text('partial environment evidence', encoding='utf-8')\n"
        "        raise RuntimeError('controlled environment creation interruption')\n"
        "    venv.EnvBuilder.create = interrupt_create\n",
        encoding="utf-8",
    )
    interrupted_destination = tmp_path / "case-interrupted-venv-destination"
    interrupted_state = tmp_path / "case-interrupted-venv-state"
    support_path = str(interruption_support)
    existing_pythonpath = os.environ.get("PYTHONPATH", "")
    if existing_pythonpath:
        support_path += os.pathsep + existing_pythonpath
    interrupted = _run_bootstrap(
        interrupted_bundle,
        interrupted_destination,
        interrupted_state,
        confirm=True,
        env_overrides={
            "PYTHONPATH": support_path,
            "VESTIGIA_MANAGER_TEST_INTERRUPT_VENV": "1",
        },
    )
    interrupted_receipt = _receipt(interrupted_state)
    interrupted_detail = str(interrupted_receipt.get("failure_detail", "")).lower()
    interrupted_next = str(interrupted_receipt.get("next_step", "")).lower()
    partial_marker = interrupted_destination / ".venv" / "controlled-interruption.txt"
    _record(
        scenarios,
        "interrupted-environment-creation",
        interrupted_receipt,
        {
            "reports_environment_creation_failure": interrupted.returncode != 0
            and "environment could not be created" in interrupted_detail,
            "preserves_partial_environment": partial_marker.is_file(),
            "preserves_failure_receipt": interrupted_receipt.get("status") == "failed"
            and interrupted_receipt.get("phase") == "stopped_safely",
            "offers_safe_recovery_review": "preserve the manager folder and bootstrap receipt" in interrupted_next,
        },
        fixtures,
    )
    paths_for_redaction.extend((interrupted_destination, interrupted_state, interruption_support))

    # A valid first launch followed by a second launch must verify and reuse the same installation.
    repeat_bundle = _copy_bundle(extracted, tmp_path / "case-repeat-launch-bundle")
    repeat_destination = tmp_path / "case-repeat-launch-destination"
    repeat_state = tmp_path / "case-repeat-launch-state"
    first_launch = _run_bootstrap(repeat_bundle, repeat_destination, repeat_state, confirm=True)
    installation_receipt_path = repeat_destination / "bootstrap-installation.json"
    before_relaunch = _digest(installation_receipt_path) if installation_receipt_path.is_file() else ""
    repeated_launch = _run_bootstrap(repeat_bundle, repeat_destination, repeat_state)
    repeated_receipt = _receipt(repeat_state)
    _record(
        scenarios,
        "repeated-launch-reuses-verified-manager",
        repeated_receipt,
        {
            "initial_install_completed": first_launch.returncode == 0 and bool(before_relaunch),
            "second_launch_succeeded": repeated_launch.returncode == 0,
            "receipt_reports_reuse": repeated_receipt.get("status") == "reused"
            and repeated_receipt.get("phase") == "manager-reused",
            "installation_receipt_unchanged": bool(before_relaunch)
            and _digest(installation_receipt_path) == before_relaunch,
        },
        fixtures,
    )
    paths_for_redaction.extend((repeat_destination, repeat_state))

    # Unknown destination contents stay byte-for-byte intact and block replacement.
    ambiguous_bundle = _copy_bundle(extracted, tmp_path / "case-ambiguous-bundle")
    ambiguous_destination = tmp_path / "case-ambiguous-destination"
    ambiguous_destination.mkdir()
    unknown_file = ambiguous_destination / "operator-notes.txt"
    unknown_file.write_text("leave this unknown file alone", encoding="utf-8")
    unknown_digest = _digest(unknown_file)
    ambiguous_state = tmp_path / "case-ambiguous-state"
    ambiguous = _run_bootstrap(ambiguous_bundle, ambiguous_destination, ambiguous_state)
    ambiguous_receipt = _receipt(ambiguous_state)
    ambiguous_detail = str(ambiguous_receipt.get("failure_detail", "")).lower()
    ambiguous_next = str(ambiguous_receipt.get("next_step", "")).lower()
    _record(
        scenarios,
        "ambiguous-existing-installation",
        ambiguous_receipt,
        {
            "refuses_replacement": ambiguous.returncode != 0
            and "without a matching bootstrap receipt" in ambiguous_detail,
            "preserves_unknown_file": unknown_file.is_file() and _digest(unknown_file) == unknown_digest,
            "offers_manual_review": "preserve the files for manual review" in ambiguous_next,
        },
        fixtures,
    )
    paths_for_redaction.extend((ambiguous_destination, ambiguous_state, unknown_file))

    # Declining the typed confirmation leaves the install destination absent.
    declined_bundle = _copy_bundle(extracted, tmp_path / "case-declined-bundle")
    declined_destination = tmp_path / "case-declined-destination"
    declined_state = tmp_path / "case-declined-state"
    declined = _run_bootstrap(declined_bundle, declined_destination, declined_state)
    declined_receipt = _receipt(declined_state)
    _record(
        scenarios,
        "declined-confirmation",
        declined_receipt,
        {
            "receipt_marks_cancelled": declined.returncode != 0
            and declined_receipt.get("status") == "cancelled"
            and declined_receipt.get("phase") == "cancelled-before-writes",
            "destination_was_not_created": not declined_destination.exists(),
            "guidance_says_no_install_started": "no manager installation was started"
            in str(declined_receipt.get("next_step", "")).lower(),
        },
        fixtures,
    )
    paths_for_redaction.extend((declined_destination, declined_state))

    report = {
        "schema_version": "vestigia.manager.bootstrap-resilience-report.v0.1",
        "scenario_id": "windows-bootstrap-resilience-matrix",
        "entrypoint": "windows-powershell-bootstrap",
        "outcome": "passed" if all(item["result"] == "passed" for item in scenarios) else "failed",
        "artifact": {
            "package_version": manifest["package_version"],
            "source_commit": manifest["source_commit"],
            "wheel_sha256": manifest["wheel_sha256"],
        },
        "scenarios": scenarios,
    }
    serialized_report = json.dumps(report, ensure_ascii=False, indent=2)
    path_redacted = all(str(path).casefold() not in serialized_report.casefold() for path in paths_for_redaction)
    report["path_redacted"] = path_redacted
    report_path = Path(
        os.environ.get(
            "VESTIGIA_MANAGER_BOOTSTRAP_RESILIENCE_REPORT",
            str(tmp_path / "bootstrap-resilience-report.json"),
        )
    )
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    failures = [item["scenario_id"] for item in scenarios if item["result"] != "passed"]
    assert path_redacted, "bootstrap resilience report contains a disposable path"
    assert not failures, f"bootstrap resilience scenarios failed: {failures}; report: {report_path}"
