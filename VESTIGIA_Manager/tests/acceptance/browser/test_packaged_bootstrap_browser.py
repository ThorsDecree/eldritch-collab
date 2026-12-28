from __future__ import annotations

import hashlib
import json
import os
import queue
import re
import subprocess
import threading
import time
import zipfile
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest

from ..harness import build_fresh_install_case


pytestmark = [
    pytest.mark.browser_acceptance,
    pytest.mark.skipif(
        os.name != "nt" or not os.environ.get("VESTIGIA_MANAGER_BOOTSTRAP_BUNDLE"),
        reason="requires the Windows CI bootstrap bundle",
    ),
]

_REPORT_SCHEMA = "vestigia.manager.packaged-browser-acceptance-report.v0.1"
_BUNDLE_ENV = "VESTIGIA_MANAGER_BOOTSTRAP_BUNDLE"
_REPORT_ENV = "VESTIGIA_MANAGER_BOOTSTRAP_BROWSER_REPORT"
_FIXTURE_ENV = "VESTIGIA_MANAGER_ACCEPTANCE_FIXTURE_ROOT"
_READY_ENV = "VESTIGIA_MANAGER_ACCEPTANCE_READY_FILE"
_URL_PATTERN = re.compile(r"(http://127\.0\.0\.1(?::[0-9]+)?/#session=[A-Za-z0-9_-]+)")


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _run_bootstrap(bundle_dir: Path, install_root: Path, state_root: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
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
        ],
        input="SET UP MANAGER\n",
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def _sitecustomize_source() -> str:
    return r'''from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path

import vestigia_manager
from vestigia_manager import acquisition, installation, planning, ui

fixture_root = Path(os.environ["VESTIGIA_MANAGER_ACCEPTANCE_FIXTURE_ROOT"])
if Path(sys.prefix).resolve() not in Path(vestigia_manager.__file__).resolve().parents:
    raise RuntimeError("packaged Manager did not load from its isolated bootstrap environment")
catalog_path = fixture_root / "acceptance-suite.json"
catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
catalog_origin = str(catalog_path.resolve())
source_archive = fixture_root / "synthetic-source.tar"


def load_catalog(_path=None):
    return catalog, catalog_origin


planning.load_catalog = load_catalog
acquisition.load_catalog = load_catalog
ui.load_catalog = load_catalog


def export_fixture(_repository, commit, destination, _cache):
    if commit != "d" * 40:
        raise RuntimeError("packaged browser acceptance received an unexpected source pin")
    shutil.copyfile(source_archive, destination)
    return {
        "resolved_commit": commit,
        "archive_sha256": acquisition._sha256_file(destination),
        "archive_bytes": destination.stat().st_size,
    }


acquisition._export_git_archive = export_fixture


def prepare_synthetic_environments(command, *, cwd, label, timeout):
    del cwd, label, timeout
    if "--runtime-root" not in command:
        return
    runtime_root = Path(command[command.index("--runtime-root") + 1])
    mcp_root = Path(command[command.index("--mcp-root") + 1])
    for package_root in (runtime_root, mcp_root):
        scripts = package_root / ".venv" / "Scripts"
        scripts.mkdir(parents=True)
        (scripts.parent / "pyvenv.cfg").write_text(
            "home = synthetic acceptance interpreter\n",
            encoding="utf-8",
        )
        (scripts / "python.exe").write_bytes(b"synthetic interpreter")
        (scripts / "vestigia-mcp.exe").write_bytes(b"synthetic entry point")
        if package_root == runtime_root:
            (scripts / "vestigia.exe").write_bytes(b"synthetic entry point")


installation._run_command = prepare_synthetic_environments
Path(os.environ["VESTIGIA_MANAGER_ACCEPTANCE_READY_FILE"]).write_text(
    "synthetic acceptance seams installed\n",
    encoding="utf-8",
)
'''


def _start_manager(
    python_executable: Path,
    fixture_root: Path,
    support_root: Path,
    processes: list[subprocess.Popen[str]],
) -> tuple[str, Path]:
    child_env = os.environ.copy()
    child_env.pop("PYTHONHOME", None)
    child_env["PYTHONPATH"] = str(support_root)
    child_env[_FIXTURE_ENV] = str(fixture_root)
    ready_file = support_root / f"seams-ready-{time.monotonic_ns()}.txt"
    child_env[_READY_ENV] = str(ready_file)
    process = subprocess.Popen(
        [
            str(python_executable),
            "-u",
            "-m",
            "vestigia_manager",
            "ui",
            "--port",
            "0",
            "--no-browser",
        ],
        cwd=fixture_root,
        env=child_env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
    )
    processes.append(process)
    lines: queue.Queue[str] = queue.Queue()

    def read_output() -> None:
        if process.stdout is None:
            return
        for line in process.stdout:
            lines.put(line.rstrip())

    threading.Thread(target=read_output, daemon=True).start()
    deadline = time.monotonic() + 30
    observed: list[str] = []
    while time.monotonic() < deadline:
        if process.poll() is not None and lines.empty():
            break
        try:
            line = lines.get(timeout=min(0.5, max(0.01, deadline - time.monotonic())))
        except queue.Empty:
            continue
        observed.append(line)
        match = _URL_PATTERN.search(line)
        if match:
            if not ready_file.is_file():
                raise AssertionError("the packaged Manager test seams did not load")
            return match.group(1), ready_file
    raise AssertionError(
        "packaged Manager did not publish its loopback browser URL; "
        + "\n".join(observed[-12:])
    )


def _stop_manager(process: subprocess.Popen[str]) -> bool:
    if process.poll() is None:
        try:
            process.terminate()
        except OSError:
            pass
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        try:
            process.kill()
        except OSError:
            pass
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            return process.poll() is not None
    return process.poll() is not None


def _open_destination_inspection(page: Any, url: str, root: Path) -> None:
    from playwright.sync_api import expect

    page.goto(url, wait_until="domcontentloaded")
    expect(page.locator("#connection-state")).to_contain_text("Connected", timeout=10_000)
    page.locator("#start-guided-plan").click()
    page.get_by_role("button", name="Choose destination").click()
    page.locator("#wizard-root").fill(str(root))
    page.get_by_role("button", name="Check this destination").click()


def _api_route(request: object) -> str:
    method = str(getattr(request, "method"))
    path = urlsplit(str(getattr(request, "url"))).path
    if path.startswith("/api/operations/") and path not in {
        "/api/operations/acquire",
        "/api/operations/install",
    }:
        path = "/api/operations/{id}"
    return f"{method} {path}"


def _write_report(path: Path, report: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def test_windows_bootstrap_wheel_drives_packaged_ui_and_restart_discovery(tmp_path: Path) -> None:
    if os.environ.get("VESTIGIA_MANAGER_BROWSER_ACCEPTANCE") != "1":
        pytest.skip("run only in the dedicated Windows packaged-browser acceptance job")

    from playwright.sync_api import expect, sync_playwright

    bundle_path = Path(os.environ[_BUNDLE_ENV])
    bundle_dir = tmp_path / "bootstrap bundle – café"
    bundle_dir.mkdir()
    with zipfile.ZipFile(bundle_path) as archive:
        archive.extractall(bundle_dir)
    bundle_manifest = json.loads(
        (bundle_dir / "manager-bootstrap.json").read_text(encoding="utf-8")
    )
    artifact = {
        "source_commit": bundle_manifest["source_commit"],
        "package_version": bundle_manifest["package_version"],
        "wheel_sha256": bundle_manifest["wheel_sha256"],
    }
    checks: dict[str, bool] = {
        "bootstrap-wheel-digest-matches-bundle": False,
        "isolated-manager-installed-from-bundle": False,
        "packaged-ui-served-on-loopback": False,
        "rendered-guided-install-completed": False,
        "manager-process-restarted": False,
        "completion-rediscovered-from-durable-receipt": False,
        "resident-home-preserved": False,
        "credential-marker-preserved": False,
        "manager-processes-terminated": False,
    }
    evidence: dict[str, Any] = {
        "transaction_id": "",
        "api_routes": [],
        "visible_milestones": [],
        "manager_process_restarted": False,
        "completion_rediscovered": False,
    }
    preservation = {
        "resident_home_unchanged": False,
        "credential_marker_unchanged": False,
    }
    processes: list[subprocess.Popen[str]] = []
    case = None

    try:
        wheel_path = bundle_dir / bundle_manifest["wheel_filename"]
        checks["bootstrap-wheel-digest-matches-bundle"] = (
            _sha256(wheel_path) == bundle_manifest["wheel_sha256"]
        )
        assert checks["bootstrap-wheel-digest-matches-bundle"]

        install_root = tmp_path / "Manager install – café"
        state_root = tmp_path / "bootstrap state – café"
        bootstrap = _run_bootstrap(bundle_dir, install_root, state_root)
        assert bootstrap.returncode == 0, bootstrap.stdout + bootstrap.stderr
        bootstrap_receipt = json.loads(
            (state_root / "bootstrap-receipt.json").read_text(encoding="utf-8")
        )
        installation_receipt = json.loads(
            (install_root / "bootstrap-installation.json").read_text(encoding="utf-8")
        )
        assert bootstrap_receipt["status"] == "complete"
        assert bootstrap_receipt["artifact"]["wheel_sha256"] == artifact["wheel_sha256"]
        assert bootstrap_receipt["artifact"]["source_commit"] == artifact["source_commit"]
        assert installation_receipt["status"] == "complete"
        assert installation_receipt["wheel_sha256"] == artifact["wheel_sha256"]
        assert installation_receipt["source_commit"] == artifact["source_commit"]
        assert installation_receipt["package_version"] == artifact["package_version"]
        checks["isolated-manager-installed-from-bundle"] = True
        manager_python = install_root / ".venv" / "Scripts" / "python.exe"
        assert manager_python.is_file()

        case = build_fresh_install_case(tmp_path / "case")
        support_root = tmp_path / "test process support"
        support_root.mkdir()
        (support_root / "sitecustomize.py").write_text(
            _sitecustomize_source(),
            encoding="utf-8",
        )
        route_set: set[str] = set()

        first_url, first_seams_ready = _start_manager(
            manager_python,
            case.workspace,
            support_root,
            processes,
        )
        assert first_seams_ready.read_text(encoding="utf-8") == "synthetic acceptance seams installed\n"
        assert first_url.startswith("http://127.0.0.1:")
        checks["packaged-ui-served-on-loopback"] = True
        evidence["visible_milestones"].append("packaged-manager-ready")

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            try:
                page = browser.new_page()
                page.on(
                    "request",
                    lambda request: route_set.add(_api_route(request))
                    if _api_route(request).startswith(("GET /api/", "POST /api/"))
                    else None,
                )
                page.goto(first_url, wait_until="domcontentloaded")
                expect(page.locator("#connection-state")).to_contain_text("Connected", timeout=10_000)
                page.locator("#start-guided-plan").click()
                page.get_by_role("button", name="Choose destination").click()
                page.locator("#wizard-root").fill(str(case.root))
                page.get_by_role("button", name="Choose suite").click()
                suite = page.locator('input[name="wizard-suite"]')
                expect(suite).to_have_value(case.suite_id)
                suite.check()
                page.get_by_role("button", name="Continue to preflight").click()
                page.locator("#wizard-threshold").fill("0.1")
                page.get_by_role("button", name="Check this plan").click()
                review = page.get_by_role("button", name="Review plan")
                expect(review).to_be_enabled(timeout=10_000)
                expect(page.locator("#preflight-results")).to_contain_text("Ready")
                review.click()
                expect(page.get_by_text("Ready to acquire sources", exact=True)).to_be_visible()
                page.locator("#confirm-acquisition").check()
                page.get_by_role("button", name="Acquire pinned sources").click()
                expect(page.get_by_text("Sources are ready for your review", exact=True)).to_be_visible(
                    timeout=30_000
                )
                page.locator("#confirm-install").check()
                page.get_by_role("button", name="Install verified suite").click()
                expect(page.get_by_text("Verified installation complete", exact=True)).to_be_visible(
                    timeout=30_000
                )
                expect(
                    page.get_by_text(
                        "No resident Home, provider, credentials, deployment, or service was configured.",
                        exact=True,
                    )
                ).to_be_visible()
                expect(page.get_by_text("runtime 1.2.3 → Runtime", exact=True)).to_be_visible()
                expect(page.get_by_text("house-mcp → MCP_Server/.venv", exact=True)).to_be_visible()
                checks["rendered-guided-install-completed"] = True
                evidence["visible_milestones"].extend(
                    ["plan-reviewed", "pinned-sources-acquired", "installation-confirmed", "installation-complete"]
                )
                page.close()

                transaction_receipts = list(
                    (case.root / "Recovery" / "transactions").glob("*/installation-receipt.json")
                )
                assert len(transaction_receipts) == 1
                installation_result = json.loads(
                    transaction_receipts[0].read_text(encoding="utf-8")
                )
                evidence["transaction_id"] = installation_result["transaction_id"]

                assert _stop_manager(processes[-1])
                restart_url, restart_seams_ready = _start_manager(
                    manager_python,
                    case.workspace,
                    support_root,
                    processes,
                )
                assert restart_seams_ready.read_text(encoding="utf-8") == "synthetic acceptance seams installed\n"
                checks["manager-process-restarted"] = True
                evidence["manager_process_restarted"] = True
                page = browser.new_page()
                page.on(
                    "request",
                    lambda request: route_set.add(_api_route(request))
                    if _api_route(request).startswith(("GET /api/", "POST /api/"))
                    else None,
                )
                _open_destination_inspection(page, restart_url, case.root)
                expect(page.get_by_text("Verified software-only installation", exact=True)).to_be_visible(
                    timeout=15_000
                )
                expect(page.get_by_text("runtime 1.2.3 → Runtime", exact=True)).to_be_visible()
                expect(page.get_by_text("house-mcp → MCP_Server/.venv", exact=True)).to_be_visible()
                expect(
                    page.get_by_text(
                        "No resident Home, provider, credentials, deployment, or service was configured.",
                        exact=True,
                    )
                ).to_be_visible()
                checks["completion-rediscovered-from-durable-receipt"] = True
                evidence["completion_rediscovered"] = True
                evidence["visible_milestones"].append("completion-rediscovered-after-manager-restart")
                page.close()
            finally:
                browser.close()
    finally:
        termination_results = [_stop_manager(process) for process in processes]
        terminated = all(termination_results)
        checks["manager-processes-terminated"] = terminated
        if case is not None:
            preservation["resident_home_unchanged"] = (
                _sha256(case.home_file) == case.home_sha256
            )
            preservation["credential_marker_unchanged"] = (
                _sha256(case.credential_marker) == case.credential_sha256
            )
            checks["resident-home-preserved"] = preservation["resident_home_unchanged"]
            checks["credential-marker-preserved"] = preservation["credential_marker_unchanged"]
        evidence["api_routes"] = sorted(route_set) if "route_set" in locals() else []
        report = {
            "schema_version": _REPORT_SCHEMA,
            "scenario_id": "packaged-bootstrap-browser-restart",
            "entrypoint": "windows-bootstrap-wheel-to-browser",
            "outcome": "passed" if all(checks.values()) else "failed",
            "browser": {"engine": "chromium"},
            "artifact": artifact,
            "target": {
                "suite_id": "acceptance-runtime-mcp",
                "path_shape": "unicode-and-spaces",
            },
            "evidence": evidence,
            "preservation": preservation,
            "checks": [{"id": key, "passed": value} for key, value in checks.items()],
        }
        report_path = Path(
            os.environ.get(
                _REPORT_ENV,
                tmp_path / "packaged-browser-acceptance-report.json",
            )
        )
        _write_report(report_path, report)
        report_text = report_path.read_text(encoding="utf-8")
        assert str(tmp_path) not in report_text

    assert report["outcome"] == "passed"
