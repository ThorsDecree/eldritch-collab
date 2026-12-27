from __future__ import annotations

import hashlib
import io
import json
import platform
import shutil
import stat
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

import pytest

import vestigia_manager.acquisition as acquisition
from vestigia_manager.catalog import validate_catalog


_COMMIT = "a" * 40
_REPOSITORY = "https://example.com/eldritch-collab.git"


def _catalog(*, source_kind: str = "git-commit", package_version: str = "1.2.3") -> dict:
    if source_kind == "git-commit":
        source = {"kind": "git-commit", "repository": _REPOSITORY, "commit": _COMMIT}
        evidence = {"kind": "github-actions", "pull_request": 1, "run_id": 2, "tested_commit": _COMMIT, "summary": "fixture"}
    else:
        source = {"kind": "release", "url": "https://example.com/release.zip", "sha256": "b" * 64}
        evidence = {"kind": "github-actions", "pull_request": 1, "run_id": 2, "summary": "fixture"}
    return {
        "schema_version": "vestigia.suite-catalog.v0.1",
        "catalog_id": "test-catalog",
        "suites": [{
            "id": "test-suite",
            "channel": "development",
            "label": "Acquisition test suite",
            "components": [
                {
                    "id": "runtime",
                    "kind": "runtime",
                    "version": package_version,
                    "source": source,
                    "project_path": "VESTIGIA_Runtime",
                    "install_path": "Runtime",
                    "environment_ids": ["runtime"],
                    "extras": [],
                    "install_method": "python-package",
                },
                {
                    "id": "mcp-server",
                    "kind": "mcp-server",
                    "version": package_version,
                    "source": source,
                    "project_path": "VESTIGIA_MCP_Server",
                    "install_path": "MCP_Server",
                    "environment_ids": ["runtime"],
                    "extras": [],
                    "install_method": "python-package",
                },
            ],
            "environments": [{
                "id": "runtime",
                "path": "Runtime/.venv",
                "component_ids": ["runtime", "mcp-server"],
            }],
            "tested_matrix": [{
                "platform": acquisition.platform_id(platform.system()),
                "python": f"{sys.version_info.major}.{sys.version_info.minor}",
            }],
            "evidence": evidence,
            "estimated_install_bytes": 1,
        }],
    }


def _make_plan(root: Path, catalog: dict, origin: str, path: Path) -> None:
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
        "candidate_sources": acquisition._suite_report(catalog, origin, suite),
    }
    path.write_text(json.dumps(plan), encoding="utf-8")


def _tar_fixture(path: Path, *, package_version: str = "1.2.3") -> None:
    work = path.parent / "source-fixture"
    for name, package in (
        ("VESTIGIA_Runtime", "vestigia-runtime"),
        ("VESTIGIA_MCP_Server", "vestigia-mcp-server"),
    ):
        project = work / name
        project.mkdir(parents=True)
        (project / "pyproject.toml").write_text(
            f'[project]\nname = "{package}"\nversion = "{package_version}"\n',
            encoding="utf-8",
        )
        (project / "src.txt").write_text("fixture", encoding="utf-8")
    with tarfile.open(path, "w") as archive:
        for name in ("VESTIGIA_Runtime", "VESTIGIA_MCP_Server"):
            archive.add(work / name, arcname=name)


def _zip_fixture() -> bytes:
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(
            "VESTIGIA_Runtime/pyproject.toml",
            '[project]\nname = "vestigia-runtime"\nversion = "1.2.3"\n',
        )
        archive.writestr("VESTIGIA_Runtime/src.txt", "fixture")
        archive.writestr(
            "VESTIGIA_MCP_Server/pyproject.toml",
            '[project]\nname = "vestigia-mcp-server"\nversion = "1.2.3"\n',
        )
        archive.writestr("VESTIGIA_MCP_Server/src.txt", "fixture")
    return output.getvalue()


class _Response(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *_args):
        self.close()

    def geturl(self) -> str:
        return "https://example.com/release.zip"


def test_acquire_plan_stages_one_shared_git_snapshot_and_writes_receipt(monkeypatch, tmp_path) -> None:
    catalog = _catalog()
    validate_catalog(catalog)
    origin = "bundled:suite-catalog.v0.1.json"
    root = tmp_path / "new install"
    plan_path = tmp_path / "plan.json"
    _make_plan(root, catalog, origin, plan_path)
    archive = tmp_path / "fixture.tar"
    _tar_fixture(archive)
    calls: list[tuple[str, str]] = []

    def export(_repository, commit, archive_path, _cache_path):
        calls.append((_repository, commit))
        shutil.copyfile(archive, archive_path)
        return {"resolved_commit": commit, "archive_sha256": acquisition._sha256_file(archive_path), "archive_bytes": archive_path.stat().st_size}

    monkeypatch.setattr(acquisition, "load_catalog", lambda _path=None: (catalog, origin))
    monkeypatch.setattr(acquisition, "_export_git_archive", export)

    created_receipts = []
    reviewed_plan = json.loads(plan_path.read_text(encoding="utf-8"))
    receipt = acquisition.acquire_plan(
        reviewed_plan,
        root,
        on_transaction_created=created_receipts.append,
    )

    assert receipt["status"] == "verified"
    assert len(calls) == 1
    assert len(receipt["sources"]) == 1
    assert {item["id"] for item in receipt["components"]} == {"runtime", "mcp-server"}
    assert all(Path(item["staged_path"], "pyproject.toml").is_file() for item in receipt["components"])
    assert Path(receipt["transaction_path"], "plan.json").is_file()
    assert Path(receipt["transaction_path"], "acquisition.json").is_file()
    assert created_receipts == [Path(receipt["transaction_path"], "acquisition.json")]
    assert not (root / "Runtime" / ".venv").exists()



def test_git_source_fetches_exact_full_commit_without_checkout(tmp_path) -> None:
    if shutil.which("git") is None:
        pytest.skip("Git is required for the local acquisition integration test")
    repository = tmp_path / "local-repository"
    repository.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repository, check=True)
    subprocess.run(["git", "config", "user.name", "VESTIGIA Test"], cwd=repository, check=True)
    subprocess.run(["git", "config", "user.email", "vestigia-test@example.invalid"], cwd=repository, check=True)
    (repository / "payload.txt").write_text("pinned snapshot", encoding="utf-8")
    subprocess.run(["git", "add", "payload.txt"], cwd=repository, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "fixture"], cwd=repository, check=True)
    commit = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=repository,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    archive_path = tmp_path / "snapshot.tar"
    cache_path = tmp_path / "cache.git"

    result = acquisition._export_git_archive(repository.as_uri(), commit, archive_path, cache_path)

    assert result["resolved_commit"] == commit
    assert result["archive_bytes"] == archive_path.stat().st_size
    extracted = tmp_path / "extracted"
    extracted.mkdir()
    acquisition._extract_archive(archive_path, extracted)
    assert (extracted / "payload.txt").read_text(encoding="utf-8") == "pinned snapshot"


def test_acquire_plan_downloads_and_verifies_release_digest(monkeypatch, tmp_path) -> None:
    data = _zip_fixture()
    catalog = _catalog(source_kind="release")
    for component in catalog["suites"][0]["components"]:
        component["source"]["sha256"] = hashlib.sha256(data).hexdigest()
    validate_catalog(catalog)
    origin = "bundled:suite-catalog.v0.1.json"
    root = tmp_path / "release install"
    plan_path = tmp_path / "plan.json"
    _make_plan(root, catalog, origin, plan_path)
    calls = 0

    def open_release(_request, timeout):
        nonlocal calls
        calls += 1
        assert timeout == 60
        return _Response(data)

    monkeypatch.setattr(acquisition, "load_catalog", lambda _path=None: (catalog, origin))
    monkeypatch.setattr(acquisition.urllib.request, "urlopen", open_release)

    receipt = acquisition.acquire_plan(plan_path, root)

    assert receipt["status"] == "verified"
    assert calls == 1
    assert receipt["sources"][0]["resolved_sha256"] == hashlib.sha256(data).hexdigest()
    assert len(receipt["components"]) == 2


def test_release_digest_mismatch_is_rejected_and_partial_file_removed(monkeypatch, tmp_path) -> None:
    archive_path = tmp_path / "release.zip"
    monkeypatch.setattr(acquisition.urllib.request, "urlopen", lambda *_args, **_kwargs: _Response(b"not the artifact"))

    with pytest.raises(acquisition.AcquisitionError, match="SHA-256"):
        acquisition._download_release("https://example.com/release.zip", "0" * 64, archive_path)

    assert not archive_path.exists()



def test_release_redirect_away_from_https_is_rejected(monkeypatch, tmp_path) -> None:
    class RedirectResponse(_Response):
        def geturl(self) -> str:
            return "http://example.com/release.zip"

    monkeypatch.setattr(
        acquisition.urllib.request,
        "urlopen",
        lambda *_args, **_kwargs: RedirectResponse(b"payload"),
    )

    with pytest.raises(acquisition.AcquisitionError, match="unsafe URL"):
        acquisition._download_release("https://example.com/release.zip", "0" * 64, tmp_path / "release.zip")


def test_acquire_cli_requires_confirmation_unless_yes_is_supplied(monkeypatch, tmp_path) -> None:
    from vestigia_manager.cli import _acquire, build_parser

    root = tmp_path / "install"
    plan_path = tmp_path / "plan.json"
    plan_path.write_text(
        json.dumps({
            "candidate_sources": {
                "suite_id": "test-suite",
                "components": [{
                    "id": "runtime",
                    "version": "1.2.3",
                    "source_kind": "git-commit",
                    "repository": _REPOSITORY,
                    "commit": _COMMIT,
                }],
            },
        }),
        encoding="utf-8",
    )
    args = build_parser().parse_args([
        "install", "acquire", "--root", str(root), "--plan", str(plan_path)
    ])
    monkeypatch.setattr("builtins.input", lambda _prompt: "no")
    monkeypatch.setattr(acquisition, "acquire_plan", lambda *_args: pytest.fail("cancelled acquisition ran"))

    assert _acquire(args) == 1
    assert not root.exists()


def test_failed_version_verification_leaves_a_failure_receipt(monkeypatch, tmp_path) -> None:
    catalog = _catalog()
    validate_catalog(catalog)
    origin = "bundled:suite-catalog.v0.1.json"
    root = tmp_path / "version mismatch"
    plan_path = tmp_path / "plan.json"
    _make_plan(root, catalog, origin, plan_path)
    archive = tmp_path / "fixture.tar"
    _tar_fixture(archive, package_version="9.9.9")

    def export(_repository, commit, archive_path, _cache_path):
        shutil.copyfile(archive, archive_path)
        return {"resolved_commit": commit, "archive_sha256": acquisition._sha256_file(archive_path), "archive_bytes": archive_path.stat().st_size}

    monkeypatch.setattr(acquisition, "load_catalog", lambda _path=None: (catalog, origin))
    monkeypatch.setattr(acquisition, "_export_git_archive", export)

    with pytest.raises(acquisition.AcquisitionError, match="transaction receipt"):
        acquisition.acquire_plan(plan_path, root)

    receipts = list((root / "Recovery" / "transactions").glob("*/acquisition.json"))
    assert len(receipts) == 1
    assert json.loads(receipts[0].read_text(encoding="utf-8"))["status"] == "failed"


@pytest.mark.parametrize(
    ("members", "match"),
    [
        ([("../outside.txt", "escape")], "traversal"),
        ([("Folder/file.txt", "one"), ("folder/other.txt", "two")], "collision"),
        ([("CON.txt", "reserved")], "reserved Windows"),
    ],
)
def test_archive_rejects_traversal_collisions_and_reserved_names(tmp_path, members, match) -> None:
    archive_path = tmp_path / "hostile.zip"
    with zipfile.ZipFile(archive_path, "w") as archive:
        for name, value in members:
            archive.writestr(name, value)
    destination = tmp_path / "staged"
    destination.mkdir()

    with pytest.raises(acquisition.AcquisitionError, match=match):
        acquisition._extract_archive(archive_path, destination)

    assert not (tmp_path / "outside.txt").exists()


def test_archive_rejects_zip_symlinks(tmp_path) -> None:
    archive_path = tmp_path / "symlink.zip"
    item = zipfile.ZipInfo("link")
    item.create_system = 3
    item.external_attr = (stat.S_IFLNK | 0o777) << 16
    with zipfile.ZipFile(archive_path, "w") as archive:
        archive.writestr(item, "../outside")
    destination = tmp_path / "staged"
    destination.mkdir()

    with pytest.raises(acquisition.AcquisitionError, match="symbolic link"):
        acquisition._extract_archive(archive_path, destination)


def test_acquire_revalidates_plan_before_creating_root(monkeypatch, tmp_path) -> None:
    catalog = _catalog()
    origin = "bundled:suite-catalog.v0.1.json"
    root = tmp_path / "install"
    plan_path = tmp_path / "plan.json"
    _make_plan(root, catalog, origin, plan_path)
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    plan["candidate_sources"]["components"][0]["commit"] = "f" * 40
    plan_path.write_text(json.dumps(plan), encoding="utf-8")
    monkeypatch.setattr(acquisition, "load_catalog", lambda _path=None: (catalog, origin))

    with pytest.raises(acquisition.AcquisitionError, match="no longer matches"):
        acquisition.acquire_plan(plan_path, root)

    assert not root.exists()
