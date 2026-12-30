from __future__ import annotations

import json
import os
import shutil
import subprocess
import zipfile
from pathlib import Path

import pytest


pytestmark = pytest.mark.skipif(
    os.name != "nt" or not os.environ.get("VESTIGIA_MANAGER_BOOTSTRAP_BUNDLE"),
    reason="requires the Windows CI bootstrap bundle",
)


def test_prepare_helper_is_bundled_and_plan_only_has_no_side_effects(tmp_path: Path) -> None:
    bundle = Path(os.environ["VESTIGIA_MANAGER_BOOTSTRAP_BUNDLE"])
    with zipfile.ZipFile(bundle) as archive:
        names = set(archive.namelist())
        assert {"Prepare-VESTIGIA.cmd", "Prepare-VESTIGIA.ps1"} <= names
        archive.extractall(tmp_path)

    prepare_script = tmp_path / "Prepare-VESTIGIA.ps1"
    prepare_cmd = tmp_path / "Prepare-VESTIGIA.cmd"
    assert prepare_script.is_file()
    assert prepare_cmd.is_file()
    assert "powershell.exe" in prepare_cmd.read_text(encoding="utf-8").lower()

    powershell = shutil.which("powershell.exe")
    assert powershell, "Windows PowerShell is required for prerequisite acceptance"
    before = {path.relative_to(tmp_path) for path in tmp_path.rglob("*")}
    result = subprocess.run(
        [
            powershell,
            "-NoLogo",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(prepare_script),
            "-PlanOnly",
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    plan = json.loads(result.stdout)
    assert plan["schema_version"] == "vestigia.manager.prerequisite-plan.v0.1"
    assert plan["target_python_versions"] == ["3.11", "3.14"]
    assert plan["requires_user_consent_before_install"] is True
    assert isinstance(plan["actions"], list)
    assert {path.relative_to(tmp_path) for path in tmp_path.rglob("*")} == before

    source = prepare_script.read_text(encoding="utf-8")
    assert "Add-AppxPackage -AppInstallerFile $PythonManagerAppInstaller" in source
    assert "pymanager.exe" in source
    assert '"list" "--format=json"' in source
    assert '"-0p"' in source
    assert 'Invoke-WinGetInstall -PackageId "Git.Git" -UserScope' in source
    assert 'Read-Host "Install the listed prerequisites now? [y/N]"' in source
    assert "Start-Process -FilePath $GitForWindowsUrl" in source


@pytest.mark.parametrize(
    ("windows_build", "blocked"),
    [(19041, True), (19044, False)],
)
def test_prepare_plan_respects_python_manager_windows_floor(
    tmp_path: Path,
    windows_build: int,
    blocked: bool,
) -> None:
    bundle = Path(os.environ["VESTIGIA_MANAGER_BOOTSTRAP_BUNDLE"])
    with zipfile.ZipFile(bundle) as archive:
        archive.extractall(tmp_path)
    prepare_script = tmp_path / "Prepare-VESTIGIA.ps1"
    powershell = shutil.which("powershell.exe")
    assert powershell, "Windows PowerShell is required for prerequisite acceptance"

    empty_path = tmp_path / "empty-path"
    empty_path.mkdir()
    before = {path.relative_to(tmp_path) for path in tmp_path.rglob("*")}
    environment = os.environ.copy()
    environment["PATH"] = str(empty_path)
    result = subprocess.run(
        [
            powershell,
            "-NoLogo",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(prepare_script),
            "-PlanOnly",
            "-WindowsBuildOverride",
            str(windows_build),
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
        env=environment,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    plan = json.loads(result.stdout)
    assert plan["windows_build"] == windows_build
    assert plan["python_install_manager_minimum_build"] == 19044
    assert plan["missing_python_versions"] == ["3.11", "3.14"]
    action_ids = {action["id"] for action in plan["actions"]}
    if blocked:
        assert "python-windows-build" in action_ids
        assert "python-install-manager" not in action_ids
        assert "python-3.11" not in action_ids
        assert "python-3.14" not in action_ids
        assert "git-for-windows" in action_ids
    else:
        assert "python-windows-build" not in action_ids
        assert "python-install-manager" in action_ids
        assert "python-3.11" in action_ids
        assert "python-3.14" in action_ids
    assert {path.relative_to(tmp_path) for path in tmp_path.rglob("*")} == before
