from __future__ import annotations

import hashlib
import json
import zipfile

import pytest

from tools.package_bootstrap_bundle import build_bundle


def _wheel(path, version: str = "0.1.0") -> None:
    with zipfile.ZipFile(path, "w") as wheel:
        wheel.writestr(
            f"vestigia_manager-{version}.dist-info/METADATA",
            f"Metadata-Version: 2.1\nName: vestigia-manager\nVersion: {version}\n",
        )
        wheel.writestr(f"vestigia_manager-{version}.dist-info/RECORD", "")


def test_bootstrap_bundle_identifies_and_hashes_exact_wheel(tmp_path) -> None:
    bootstrap = tmp_path / "bootstrap"
    bootstrap.mkdir()
    (bootstrap / "Start-VESTIGIA-Manager.cmd").write_text("@echo off\n", encoding="utf-8")
    (bootstrap / "Bootstrap-VESTIGIA-Manager.ps1").write_text("# bootstrap\n", encoding="utf-8")
    (bootstrap / "Prepare-VESTIGIA.cmd").write_text("@echo off\n", encoding="utf-8")
    (bootstrap / "Prepare-VESTIGIA.ps1").write_text("# prepare\n", encoding="utf-8")
    wheel = tmp_path / "vestigia_manager-0.1.0-py3-none-any.whl"
    _wheel(wheel)

    bundle_path = build_bundle(wheel, "a" * 40, tmp_path / "out", bootstrap)

    with zipfile.ZipFile(bundle_path) as bundle:
        assert set(bundle.namelist()) == {
            "Bootstrap-VESTIGIA-Manager.ps1",
            "Prepare-VESTIGIA.cmd",
            "Prepare-VESTIGIA.ps1",
            "Start-VESTIGIA-Manager.cmd",
            "manager-bootstrap.json",
            wheel.name,
        }
        manifest = json.loads(bundle.read("manager-bootstrap.json"))
        assert manifest["source_commit"] == "a" * 40
        assert manifest["wheel_sha256"] == hashlib.sha256(wheel.read_bytes()).hexdigest()
        assert manifest["tested_python_versions"] == ["3.11", "3.14"]


@pytest.mark.parametrize(
    ("wheel_name", "source_commit", "expected"),
    [
        ("other_project-0.1.0-py3-none-any.whl", "a" * 40, "wheel filename"),
        ("vestigia_manager-0.1.0-py3-none-any.whl", "a" * 39, "source commit"),
    ],
)
def test_bootstrap_bundle_rejects_ambiguous_artifact_identity(tmp_path, wheel_name, source_commit, expected) -> None:
    bootstrap = tmp_path / "bootstrap"
    bootstrap.mkdir()
    (bootstrap / "Start-VESTIGIA-Manager.cmd").write_text("@echo off\n", encoding="utf-8")
    (bootstrap / "Bootstrap-VESTIGIA-Manager.ps1").write_text("# bootstrap\n", encoding="utf-8")
    (bootstrap / "Prepare-VESTIGIA.cmd").write_text("@echo off\n", encoding="utf-8")
    (bootstrap / "Prepare-VESTIGIA.ps1").write_text("# prepare\n", encoding="utf-8")
    wheel = tmp_path / wheel_name
    _wheel(wheel)

    with pytest.raises(ValueError, match=expected):
        build_bundle(wheel, source_commit, tmp_path / "out", bootstrap)
