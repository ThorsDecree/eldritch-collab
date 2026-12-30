from __future__ import annotations

import hashlib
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


def _run_bootstrap(
    bundle_dir: Path,
    install_root: Path,
    state_root: Path,
    *,
    confirm: bool = False,
) -> subprocess.CompletedProcess[str]:
    command = [
        "powershell.exe",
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
    return subprocess.run(
        command,
        input="SET UP MANAGER\n" if confirm else "",
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def _receipt(state_root: Path) -> dict[str, object]:
    return json.loads((state_root / "bootstrap-receipt.json").read_text(encoding="utf-8"))


def test_windows_bootstrap_installs_reuses_and_rejects_changed_wheel(tmp_path: Path) -> None:
    bundle_path = Path(os.environ["VESTIGIA_MANAGER_BOOTSTRAP_BUNDLE"])
    bundle_dir = tmp_path / "bootstrap bundle – café"
    bundle_dir.mkdir()
    with zipfile.ZipFile(bundle_path) as archive:
        names = set(archive.namelist())
        assert {"Prepare-VESTIGIA.cmd", "Prepare-VESTIGIA.ps1"} <= names
        archive.extractall(bundle_dir)

    home_fixture = tmp_path / "resident Home"
    credentials_fixture = tmp_path / "credential fixture.txt"
    home_fixture.mkdir()
    (home_fixture / "keep.txt").write_text("resident data stays put", encoding="utf-8")
    credentials_fixture.write_text("synthetic credential marker", encoding="utf-8")
    protected_before = {
        home_fixture / "keep.txt": hashlib.sha256((home_fixture / "keep.txt").read_bytes()).hexdigest(),
        credentials_fixture: hashlib.sha256(credentials_fixture.read_bytes()).hexdigest(),
    }

    install_root = tmp_path / "Manager destination with spaces – café"
    state_root = tmp_path / "bootstrap state – café"
    first = _run_bootstrap(bundle_dir, install_root, state_root, confirm=True)
    first_diagnostics = json.dumps(_receipt(state_root), ensure_ascii=False, indent=2)
    assert first.returncode == 0, first.stdout + first.stderr + first_diagnostics
    first_receipt = _receipt(state_root)
    assert first_receipt["status"] == "complete"
    assert first_receipt["phase"] == "manager-ready"
    installation = json.loads(
        (install_root / "bootstrap-installation.json").read_text(encoding="utf-8")
    )
    assert installation["status"] == "complete"
    assert installation["wheel_sha256"] == first_receipt["artifact"]["wheel_sha256"]
    assert subprocess.run(
        [str(install_root / ".venv" / "Scripts" / "python.exe"), "-m", "vestigia_manager", "--version"],
        check=False,
        capture_output=True,
        text=True,
        timeout=15,
    ).stdout.strip() == f"vestigia-manager {installation['package_version']}"

    second = _run_bootstrap(bundle_dir, install_root, state_root)
    assert second.returncode == 0, second.stdout + second.stderr
    assert _receipt(state_root)["status"] == "reused"

    tampered_dir = tmp_path / "tampered bootstrap"
    shutil.copytree(bundle_dir, tampered_dir)
    wheel = next(tampered_dir.glob("vestigia_manager-*-py3-none-any.whl"))
    with wheel.open("ab") as stream:
        stream.write(b"changed after packaging")
    rejected_root = tmp_path / "rejected Manager destination"
    rejected_state = tmp_path / "rejected bootstrap state"
    rejected = _run_bootstrap(tampered_dir, rejected_root, rejected_state)
    assert rejected.returncode != 0
    assert "checksum" in (rejected.stdout + rejected.stderr).lower()
    assert not rejected_root.exists()
    assert _receipt(rejected_state)["status"] == "failed"

    for path, digest in protected_before.items():
        assert hashlib.sha256(path.read_bytes()).hexdigest() == digest
