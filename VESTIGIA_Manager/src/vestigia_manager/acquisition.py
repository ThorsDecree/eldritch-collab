from __future__ import annotations

import hashlib
import json
import os
import platform
import shutil
import stat
import subprocess
import sys
import tarfile
import tomllib
import unicodedata
import urllib.error
import urllib.request
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath, PureWindowsPath
from urllib.parse import urlsplit
from typing import Any, BinaryIO, Callable

from .catalog import CATALOG_RESOURCE, load_catalog, platform_id, resolve_suite


RECEIPT_SCHEMA_VERSION = "vestigia.acquisition-receipt.v0.1"
MAX_SOURCE_BYTES = 1024 * 1024 * 1024
MAX_EXTRACTED_BYTES = 2 * 1024 * 1024 * 1024
MAX_ARCHIVE_MEMBERS = 100_000
MAX_PROJECT_METADATA_BYTES = 1024 * 1024
_DOWNLOAD_CHUNK_BYTES = 1024 * 1024
_GIT_TIMEOUT_SECONDS = 300
_WINDOWS_INVALID = set('<>:"|?*')
_WINDOWS_RESERVED = {"CON", "PRN", "AUX", "NUL"} | {
    f"COM{number}" for number in range(1, 10)
} | {f"LPT{number}" for number in range(1, 10)}


class AcquisitionError(ValueError):
    """A selected source cannot be safely acquired or staged."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _write_json(path: Path, value: dict[str, Any]) -> None:
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        with temporary.open("x", encoding="utf-8", newline="\n") as stream:
            json.dump(value, stream, indent=2, ensure_ascii=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass


def _mkdir_checked(path: Path) -> None:
    try:
        path.mkdir()
    except FileExistsError:
        pass
    try:
        mode = path.lstat().st_mode
    except OSError as exc:
        raise AcquisitionError(f"cannot inspect staging directory {path}: {exc.__class__.__name__}") from exc
    if stat.S_ISLNK(mode) or not stat.S_ISDIR(mode):
        raise AcquisitionError(f"staging path is not a real directory: {path}")


def _prepare_transaction_parent(root: Path) -> Path:
    if root.is_symlink():
        raise AcquisitionError("the selected installation root is a symbolic link; choose its resolved target")
    try:
        if root.exists() and not root.is_dir():
            raise AcquisitionError("the selected installation root is not a directory")
        root.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise AcquisitionError(f"cannot create or inspect the selected installation root: {exc.__class__.__name__}") from exc

    try:
        children = {entry.name: entry for entry in os.scandir(root)}
    except OSError as exc:
        raise AcquisitionError(f"cannot inspect the selected installation root: {exc.__class__.__name__}") from exc
    allowed_root_names = {"recovery"}
    for name in children:
        if name.casefold() not in allowed_root_names:
            raise AcquisitionError(
                f"the selected installation root changed after planning (unexpected entry {name!r}); re-plan and review it"
            )
        if name != "Recovery":
            raise AcquisitionError("the selected root has a case-colliding Recovery path; review it manually")

    recovery = root / "Recovery"
    _mkdir_checked(recovery)
    try:
        recovery_children = {entry.name: entry for entry in os.scandir(recovery)}
    except OSError as exc:
        raise AcquisitionError(f"cannot inspect the Recovery directory: {exc.__class__.__name__}") from exc
    for name in recovery_children:
        if name.casefold() not in {"transactions", "backups"}:
            raise AcquisitionError(f"the Recovery directory has an unexpected entry {name!r}; review it manually")
        if name.casefold() == "transactions" and name != "transactions":
            raise AcquisitionError("the Recovery directory has a case-colliding transactions path")
        if name.casefold() == "backups" and name != "backups":
            raise AcquisitionError("the Recovery directory has a case-colliding backups path")

    transactions = recovery / "transactions"
    _mkdir_checked(transactions)
    return transactions


def _new_transaction(transactions: Path) -> tuple[str, Path]:
    transaction_id = f"txn-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}-{uuid.uuid4().hex[:8]}"
    path = transactions / transaction_id
    try:
        path.mkdir()
    except OSError as exc:
        raise AcquisitionError(f"cannot create the transaction workspace: {exc.__class__.__name__}") from exc
    for name in ("sources", "staged"):
        _mkdir_checked(path / name)
    return transaction_id, path


def _relative_parts(value: Any, location: str) -> tuple[str, ...]:
    if not isinstance(value, str) or not value or "\x00" in value:
        raise AcquisitionError(f"{location} must be a non-empty relative path")
    if "\\" in value or value.startswith("/") or PurePosixPath(value).is_absolute():
        raise AcquisitionError(f"{location} must use a normalized relative path with forward slashes")
    if PureWindowsPath(value).drive or PureWindowsPath(value).root or ":" in value:
        raise AcquisitionError(f"{location} must not contain a drive or stream separator")
    parts = value.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        raise AcquisitionError(f"{location} contains an unsafe path segment")
    return tuple(parts)


def _windows_segment(segment: str, location: str) -> str:
    normalized = unicodedata.normalize("NFC", segment)
    if not normalized or normalized in {".", ".."}:
        raise AcquisitionError(f"{location} contains an empty or dot path segment")
    if normalized[-1] in {" ", "."} or any(ord(char) < 32 or char in _WINDOWS_INVALID for char in normalized):
        raise AcquisitionError(f"{location} contains a name that is unsafe on Windows")
    base = normalized.split(".", 1)[0].upper()
    if base in _WINDOWS_RESERVED:
        raise AcquisitionError(f"{location} contains a reserved Windows device name")
    return normalized


def _archive_parts(raw_name: str) -> tuple[str, ...]:
    if not isinstance(raw_name, str) or not raw_name or "\x00" in raw_name:
        raise AcquisitionError("archive contains an empty or invalid member path")
    if "\\" in raw_name or raw_name.startswith("/") or PureWindowsPath(raw_name).drive:
        raise AcquisitionError(f"archive member path is absolute or uses backslashes: {raw_name!r}")
    name = raw_name[:-1] if raw_name.endswith("/") else raw_name
    if not name or name.startswith("/") or PurePosixPath(name).is_absolute():
        raise AcquisitionError(f"archive member path is absolute or empty: {raw_name!r}")
    raw_parts = name.split("/")
    if any(part in {"", ".", ".."} for part in raw_parts):
        raise AcquisitionError(f"archive member path contains traversal or empty segments: {raw_name!r}")
    return tuple(_windows_segment(part, f"archive member {raw_name!r}") for part in raw_parts)


class _ArchivePathRegistry:
    def __init__(self) -> None:
        self._entries: dict[str, tuple[str, str, bool]] = {}

    def register(self, parts: tuple[str, ...], kind: str) -> None:
        for end in range(1, len(parts)):
            self._register_one(parts[:end], "directory", explicit=False)
        self._register_one(parts, kind, explicit=True)

    def _register_one(self, parts: tuple[str, ...], kind: str, *, explicit: bool) -> None:
        name = "/".join(parts)
        key = unicodedata.normalize("NFC", name).casefold()
        prior = self._entries.get(key)
        if prior is None:
            self._entries[key] = (name, kind, explicit)
            return
        prior_name, prior_kind, prior_explicit = prior
        if prior_name != name:
            raise AcquisitionError(f"archive contains a Windows case or Unicode name collision: {prior_name!r} and {name!r}")
        if prior_kind != kind:
            raise AcquisitionError(f"archive uses one path as both a file and directory: {name!r}")
        if explicit and prior_explicit:
            raise AcquisitionError(f"archive contains a duplicate member path: {name!r}")
        if explicit:
            self._entries[key] = (prior_name, prior_kind, True)


def _safe_child(root: Path, parts: tuple[str, ...]) -> Path:
    candidate = root.joinpath(*parts)
    try:
        candidate.resolve(strict=False).relative_to(root.resolve())
    except (OSError, RuntimeError, ValueError) as exc:
        raise AcquisitionError("archive member would escape its staging directory") from exc
    return candidate


def _ensure_parent_directories(root: Path, parent: Path) -> None:
    try:
        relative = parent.relative_to(root)
    except ValueError as exc:
        raise AcquisitionError("archive member would escape its staging directory") from exc
    current = root
    for part in relative.parts:
        current = current / part
        try:
            current.mkdir()
        except FileExistsError:
            pass
        except OSError as exc:
            raise AcquisitionError(f"cannot create staged directory {current}: {exc.__class__.__name__}") from exc
        try:
            mode = current.lstat().st_mode
        except OSError as exc:
            raise AcquisitionError(f"cannot inspect staged directory {current}: {exc.__class__.__name__}") from exc
        if stat.S_ISLNK(mode) or not stat.S_ISDIR(mode):
            raise AcquisitionError(f"staged parent is not a real directory: {current}")


def _write_member(stream: BinaryIO, destination: Path, remaining_bytes: int, expected_size: int | None) -> int:
    written = 0
    try:
        with destination.open("xb") as output:
            while True:
                chunk = stream.read(_DOWNLOAD_CHUNK_BYTES)
                if not chunk:
                    break
                written += len(chunk)
                if written > remaining_bytes:
                    raise AcquisitionError("archive exceeds the maximum extracted size")
                output.write(chunk)
            if expected_size is not None and written != expected_size:
                raise AcquisitionError("archive member size did not match its metadata")
    except OSError as exc:
        raise AcquisitionError(f"cannot write staged archive member: {exc.__class__.__name__}") from exc
    return written


def _extract_archive(archive_path: Path, destination: Path) -> dict[str, int]:
    try:
        archive_size = archive_path.stat().st_size
    except OSError as exc:
        raise AcquisitionError("the acquired archive is missing or unreadable") from exc
    if archive_size > MAX_SOURCE_BYTES:
        raise AcquisitionError("source archive exceeds the configured acquisition size limit")
    _mkdir_checked(destination)
    registry = _ArchivePathRegistry()
    members = 0
    extracted_bytes = 0

    def target_for(raw_name: str, kind: str) -> tuple[tuple[str, ...], Path]:
        nonlocal members
        members += 1
        if members > MAX_ARCHIVE_MEMBERS:
            raise AcquisitionError("archive contains too many members")
        parts = _archive_parts(raw_name)
        registry.register(parts, kind)
        return parts, _safe_child(destination, parts)

    if zipfile.is_zipfile(archive_path):
        try:
            with zipfile.ZipFile(archive_path) as archive:
                for item in archive.infolist():
                    mode = (item.external_attr >> 16) & 0xFFFF
                    is_directory = item.is_dir()
                    file_type = stat.S_IFMT(mode)
                    if file_type == stat.S_IFLNK:
                        raise AcquisitionError(f"archive contains a symbolic link: {item.filename!r}")
                    if file_type not in {0, stat.S_IFDIR, stat.S_IFREG}:
                        raise AcquisitionError(f"archive contains a special file: {item.filename!r}")
                    if is_directory and file_type == stat.S_IFREG:
                        raise AcquisitionError(f"archive directory has conflicting type metadata: {item.filename!r}")
                    if not is_directory and file_type == stat.S_IFDIR:
                        raise AcquisitionError(f"archive file has conflicting type metadata: {item.filename!r}")
                    kind = "directory" if is_directory else "file"
                    _parts, target = target_for(item.filename, kind)
                    if is_directory:
                        _ensure_parent_directories(destination, target)
                        continue
                    if item.file_size > MAX_EXTRACTED_BYTES - extracted_bytes:
                        raise AcquisitionError("archive exceeds the maximum extracted size")
                    _ensure_parent_directories(destination, target.parent)
                    with archive.open(item, "r") as source:
                        extracted_bytes += _write_member(
                            source, target, MAX_EXTRACTED_BYTES - extracted_bytes, item.file_size
                        )
        except (OSError, zipfile.BadZipFile, RuntimeError) as exc:
            if isinstance(exc, AcquisitionError):
                raise
            raise AcquisitionError(f"cannot safely read ZIP source archive: {exc.__class__.__name__}") from exc
    else:
        try:
            with tarfile.open(archive_path, mode="r:*") as archive:
                for item in archive:
                    if item.isdir():
                        kind = "directory"
                    elif item.isreg():
                        kind = "file"
                    else:
                        raise AcquisitionError(f"archive contains a link or special file: {item.name!r}")
                    _parts, target = target_for(item.name, kind)
                    if kind == "directory":
                        _ensure_parent_directories(destination, target)
                        continue
                    if item.size < 0 or item.size > MAX_EXTRACTED_BYTES - extracted_bytes:
                        raise AcquisitionError("archive exceeds the maximum extracted size")
                    source = archive.extractfile(item)
                    if source is None:
                        raise AcquisitionError(f"cannot read regular archive member: {item.name!r}")
                    with source:
                        extracted_bytes += _write_member(
                            source, target, MAX_EXTRACTED_BYTES - extracted_bytes, item.size
                        )
        except (OSError, tarfile.TarError) as exc:
            if isinstance(exc, AcquisitionError):
                raise
            raise AcquisitionError(f"cannot safely read TAR source archive: {exc.__class__.__name__}") from exc

    return {"member_count": members, "extracted_bytes": extracted_bytes}


def _git_run(arguments: list[str], *, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    environment = os.environ.copy()
    environment["GIT_TERMINAL_PROMPT"] = "0"
    environment["GIT_LFS_SKIP_SMUDGE"] = "1"
    environment["GIT_CONFIG_NOSYSTEM"] = "1"
    try:
        result = subprocess.run(
            ["git", *arguments],
            cwd=cwd,
            env=environment,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=_GIT_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise AcquisitionError(f"Git source operation could not complete: {exc.__class__.__name__}") from exc
    if result.returncode != 0:
        detail = result.stderr.strip().splitlines()
        suffix = f": {detail[-1][:400]}" if detail else ""
        raise AcquisitionError(f"Git source operation failed with exit code {result.returncode}{suffix}")
    return result


def _export_git_archive(repository: str, commit: str, archive_path: Path, cache_path: Path) -> dict[str, str | int]:
    _git_run(["init", "--bare", str(cache_path)])
    _git_run(["-C", str(cache_path), "remote", "add", "origin", repository])
    _git_run(["-C", str(cache_path), "fetch", "--depth=1", "--no-tags", "origin", commit])
    actual = _git_run(["-C", str(cache_path), "rev-parse", "FETCH_HEAD^{commit}"]).stdout.strip()
    if actual.lower() != commit.lower():
        raise AcquisitionError("Git returned a revision different from the catalogued full commit")
    _git_run(["-C", str(cache_path), "archive", "--format=tar", f"--output={archive_path}", actual])
    size = archive_path.stat().st_size
    if size > MAX_SOURCE_BYTES:
        raise AcquisitionError("Git source archive exceeds the configured acquisition size limit")
    return {"resolved_commit": actual, "archive_sha256": _sha256_file(archive_path), "archive_bytes": size}


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        while chunk := source.read(_DOWNLOAD_CHUNK_BYTES):
            digest.update(chunk)
    return digest.hexdigest()


def _download_release(url: str, expected_sha256: str, archive_path: Path) -> dict[str, str | int]:
    request = urllib.request.Request(url, headers={"User-Agent": "VESTIGIA-Manager/0.1"})
    digest = hashlib.sha256()
    size = 0
    try:
        with urllib.request.urlopen(request, timeout=60) as response, archive_path.open("xb") as output:
            final_url = urlsplit(response.geturl())
            if final_url.scheme != "https" or final_url.username is not None or final_url.password is not None:
                raise AcquisitionError("release artifact redirected to an unsafe URL")
            while chunk := response.read(_DOWNLOAD_CHUNK_BYTES):
                size += len(chunk)
                if size > MAX_SOURCE_BYTES:
                    raise AcquisitionError("release artifact exceeds the configured download size limit")
                digest.update(chunk)
                output.write(chunk)
            output.flush()
            os.fsync(output.fileno())
    except AcquisitionError:
        try:
            archive_path.unlink()
        except OSError:
            pass
        raise
    except (OSError, urllib.error.URLError, TimeoutError) as exc:
        try:
            archive_path.unlink()
        except OSError:
            pass
        raise AcquisitionError(f"release artifact download failed: {exc.__class__.__name__}") from exc
    actual = digest.hexdigest()
    if actual.lower() != expected_sha256.lower():
        try:
            archive_path.unlink()
        except OSError:
            pass
        raise AcquisitionError("release artifact SHA-256 did not match the catalog")
    return {"resolved_sha256": actual, "archive_bytes": size}


def _validate_project(project_path: Path, expected_version: str, component_id: str) -> dict[str, str]:
    try:
        mode = project_path.lstat().st_mode
    except OSError as exc:
        raise AcquisitionError(f"component {component_id} project path is missing") from exc
    if stat.S_ISLNK(mode) or not stat.S_ISDIR(mode):
        raise AcquisitionError(f"component {component_id} project path is not a real directory")
    metadata_path = project_path / "pyproject.toml"
    try:
        metadata_mode = metadata_path.lstat().st_mode
        if stat.S_ISLNK(metadata_mode) or not stat.S_ISREG(metadata_mode):
            raise AcquisitionError(f"component {component_id} pyproject.toml is not a regular file")
        if metadata_path.stat().st_size > MAX_PROJECT_METADATA_BYTES:
            raise AcquisitionError(f"component {component_id} pyproject.toml is unexpectedly large")
        metadata = tomllib.loads(metadata_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, tomllib.TOMLDecodeError) as exc:
        raise AcquisitionError(f"component {component_id} has invalid or unreadable Python package metadata") from exc
    project = metadata.get("project")
    if not isinstance(project, dict):
        raise AcquisitionError(f"component {component_id} is missing a PEP 621 project table")
    name = project.get("name")
    version = project.get("version")
    if not isinstance(name, str) or not name.strip():
        raise AcquisitionError(f"component {component_id} has no static package name")
    if not isinstance(version, str) or version != expected_version:
        raise AcquisitionError(f"component {component_id} package version does not match the selected catalog version")
    return {"package_name": name, "version": version}


def _copy_project(source: Path, destination: Path, transaction_root: Path) -> None:
    try:
        source.relative_to(transaction_root)
    except ValueError as exc:
        raise AcquisitionError("component source path escaped the transaction workspace") from exc
    for directory, dirnames, filenames in os.walk(source, followlinks=False):
        current = Path(directory)
        for name in [*dirnames, *filenames]:
            child = current / name
            try:
                mode = child.lstat().st_mode
            except OSError as exc:
                raise AcquisitionError("cannot inspect a project source entry") from exc
            if stat.S_ISLNK(mode) or not (stat.S_ISDIR(mode) or stat.S_ISREG(mode)):
                raise AcquisitionError(f"component source contains a link or special file: {child.relative_to(source)}")
    if destination.exists() or destination.is_symlink():
        raise AcquisitionError(f"component staging destination already exists: {destination}")
    try:
        shutil.copytree(source, destination, symlinks=True)
    except OSError as exc:
        raise AcquisitionError(f"cannot stage component source: {exc.__class__.__name__}") from exc


def _suite_report(catalog: dict[str, Any], origin: str, suite: dict[str, Any]) -> dict[str, Any]:
    system = platform.system()
    current_platform = platform_id(system)
    python_version = f"{sys.version_info.major}.{sys.version_info.minor}"
    tested = any(
        item["platform"] == current_platform and item["python"] == python_version
        for item in suite["tested_matrix"]
    )
    components = []
    for component in suite["components"]:
        source = component["source"]
        components.append({
            "id": component["id"],
            "kind": component["kind"],
            "version": component["version"],
            "source_kind": source["kind"],
            "repository": source.get("repository"),
            "commit": source.get("commit"),
            "url": source.get("url"),
            "artifact_sha256": source.get("sha256"),
            "project_path": component["project_path"],
            "install_path": component["install_path"],
            "environment_ids": component["environment_ids"],
            "extras": component["extras"],
            "install_method": component["install_method"],
            "immutable_pin": True,
            "locator_available": True,
        })
    return {
        "mode": "suite-catalog",
        "status": "pinned",
        "catalog_id": catalog["catalog_id"],
        "catalog_origin": origin,
        "suite_id": suite["id"],
        "label": suite["label"],
        "release_channel": suite["channel"],
        "components": components,
        "environments": suite["environments"],
        "tested_matrix": suite["tested_matrix"],
        "compatibility": "verified" if tested else "unsupported",
        "compatibility_evidence": suite["evidence"],
        "estimated_install_bytes": suite["estimated_install_bytes"],
        "requires_git": any(item["source_kind"] == "git-commit" for item in components),
    }


def _load_plan_and_suite(plan_path: Path | dict[str, Any], root: Path) -> tuple[dict[str, Any], dict[str, Any], str]:
    if isinstance(plan_path, dict):
        plan = plan_path
    else:
        try:
            plan = json.loads(plan_path.expanduser().read_text(encoding="utf-8-sig"))
        except (OSError, json.JSONDecodeError) as exc:
            raise AcquisitionError("cannot read the selected install plan as JSON") from exc
    if not isinstance(plan, dict) or plan.get("schema_version") != "vestigia.install-plan.v0.1":
        raise AcquisitionError("the selected file is not a supported install plan")
    if plan.get("writes_files") is not False or plan.get("executable") is not False:
        raise AcquisitionError("the selected plan has an unexpected execution contract")
    if plan.get("readiness") != "ready_for_2a3_execution" or plan.get("blocking_checks"):
        raise AcquisitionError("the selected install plan is blocked; resolve its checks and create a fresh plan")
    planned_root = plan.get("root")
    if not isinstance(planned_root, dict) or not isinstance(planned_root.get("resolved_path"), str):
        raise AcquisitionError("the install plan does not identify its resolved target root")
    try:
        if Path(planned_root["resolved_path"]).expanduser().resolve() != root.resolve():
            raise AcquisitionError("the install plan targets a different installation root")
    except OSError as exc:
        raise AcquisitionError("the install plan target root cannot be resolved") from exc
    if planned_root.get("status") not in {"missing", "empty"}:
        raise AcquisitionError("source acquisition requires a plan for a missing or empty installation root")

    host = plan.get("host")
    if not isinstance(host, dict) or host.get("system") != platform.system():
        raise AcquisitionError("the install plan was prepared for a different operating system")
    python = host.get("python")
    if not isinstance(python, dict) or not isinstance(python.get("version"), str):
        raise AcquisitionError("the install plan does not record its Python version")
    current_python = f"{sys.version_info.major}.{sys.version_info.minor}"
    if ".".join(python["version"].split(".")[:2]) != current_python:
        raise AcquisitionError("the install plan was prepared for a different Python version")

    selected = plan.get("candidate_sources")
    if not isinstance(selected, dict) or selected.get("mode") != "suite-catalog" or selected.get("status") != "pinned":
        raise AcquisitionError("source acquisition requires an explicitly selected catalog suite")

    origin = selected.get("catalog_origin")
    if not isinstance(origin, str) or not origin:
        raise AcquisitionError("the plan does not identify its catalog source")
    if origin.startswith("bundled:"):
        if origin != f"bundled:{CATALOG_RESOURCE}":
            raise AcquisitionError("the plan names an unknown bundled catalog")
        catalog_path = None
    else:
        catalog_path = Path(origin)
        if not catalog_path.is_absolute():
            raise AcquisitionError("the plan's custom catalog path must be absolute")
    try:
        catalog, actual_origin = load_catalog(catalog_path)
        suite = resolve_suite(catalog, str(selected.get("suite_id", "")))
    except (OSError, ValueError) as exc:
        raise AcquisitionError(f"the selected suite catalog is no longer valid: {exc}") from exc
    expected = _suite_report(catalog, actual_origin, suite)
    if selected != expected:
        raise AcquisitionError("the install plan no longer matches its current catalog; create a fresh plan")
    if expected["compatibility"] != "verified":
        raise AcquisitionError("the selected suite has no tested record for this host and Python version")

    disk = plan.get("disk")
    minimum = disk.get("minimum_free_bytes") if isinstance(disk, dict) else None
    if minimum is not None and (
        not isinstance(minimum, int) or isinstance(minimum, bool) or minimum < 0
    ):
        raise AcquisitionError("the install plan has an invalid free-space threshold")
    estimate = suite.get("estimated_install_bytes")
    if estimate is None and minimum is None:
        raise AcquisitionError("source acquisition needs a catalog estimate or an operator free-space threshold")
    return plan, suite, actual_origin


def _source_key(source: dict[str, Any]) -> str:
    if source["kind"] == "git-commit":
        identity = f"git\n{source['repository']}\n{source['commit'].lower()}"
    else:
        identity = f"release\n{source['url']}\n{source['sha256'].lower()}"
    return hashlib.sha256(identity.encode("utf-8")).hexdigest()[:20]


def _validate_install_paths(components: list[dict[str, Any]]) -> None:
    seen: list[tuple[str, str]] = []
    for component in components:
        path = "/".join(_windows_segment(part, f"component {component['id']} install_path") for part in _relative_parts(
            component["install_path"], f"component {component['id']} install_path"
        ))
        folded = path.casefold()
        for prior, prior_id in seen:
            prior_folded = prior.casefold()
            if folded == prior_folded or folded.startswith(prior_folded + "/") or prior_folded.startswith(folded + "/"):
                raise AcquisitionError(f"component install paths overlap on Windows: {prior_id} and {component['id']}")
        seen.append((path, component["id"]))


def acquire_plan(
    plan_path: str | Path | dict[str, Any],
    root: str | Path,
    *,
    on_transaction_created: Callable[[Path], None] | None = None,
) -> dict[str, Any]:
    """Acquire and verify the sources from one current, ready catalog install plan."""
    root_path = Path(root).expanduser().absolute()
    if root_path.is_symlink():
        raise AcquisitionError("the selected installation root is a symbolic link; choose its resolved target")
    root_path = root_path.resolve(strict=False)
    if not root_path.resolve(strict=False).is_absolute():
        raise AcquisitionError("the selected installation root must be absolute")
    if not isinstance(plan_path, dict):
        plan_path = Path(plan_path).expanduser().absolute()
    plan, suite, catalog_origin = _load_plan_and_suite(plan_path, root_path)
    components = suite["components"]
    _validate_install_paths(components)

    disk_path = root_path if root_path.exists() else root_path.parent
    while not disk_path.exists() and disk_path.parent != disk_path:
        disk_path = disk_path.parent
    if not disk_path.is_dir():
        disk_path = disk_path.parent
    disk = shutil.disk_usage(disk_path)
    minimum = plan["disk"].get("minimum_free_bytes") if isinstance(plan.get("disk"), dict) else None
    estimate = suite.get("estimated_install_bytes")
    required_free = max(minimum or 0, estimate or 0)
    if disk.free < required_free:
        raise AcquisitionError("available disk space is now below the catalog estimate or operator threshold")

    transactions = _prepare_transaction_parent(root_path)
    transaction_id, transaction_root = _new_transaction(transactions)
    source_root = transaction_root / "sources"
    staged_root = transaction_root / "staged"
    receipt_path = transaction_root / "acquisition.json"
    receipt: dict[str, Any] = {
        "schema_version": RECEIPT_SCHEMA_VERSION,
        "transaction_id": transaction_id,
        "status": "acquiring",
        "started_at": _now(),
        "completed_at": None,
        "catalog_origin": catalog_origin,
        "catalog_id": plan["candidate_sources"]["catalog_id"],
        "suite_id": suite["id"],
        "target_root": str(root_path.resolve(strict=False)),
        "transaction_path": str(transaction_root),
        "network_access": True,
        "writes_installation": False,
        "sources": [],
        "components": [],
        "errors": [],
    }
    _write_json(transaction_root / "plan.json", plan)
    _write_json(receipt_path, receipt)
    if on_transaction_created is not None:
        on_transaction_created(receipt_path)

    acquired: dict[str, tuple[Path, dict[str, Any]]] = {}
    try:
        for component in components:
            source = component["source"]
            key = _source_key(source)
            if key in acquired:
                continue
            archive_path = source_root / f"{key}.archive"
            snapshot = source_root / key
            _mkdir_checked(snapshot)
            source_receipt: dict[str, Any] = {
                "source_key": key,
                "kind": source["kind"],
                "status": "acquiring",
                "repository": source.get("repository"),
                "commit": source.get("commit"),
                "url": source.get("url"),
                "expected_sha256": source.get("sha256"),
                "archive_path": str(archive_path),
            }
            receipt["sources"].append(source_receipt)
            _write_json(receipt_path, receipt)
            if source["kind"] == "git-commit":
                cache = source_root / f"{key}.git"
                _mkdir_checked(cache)
                info = _export_git_archive(source["repository"], source["commit"], archive_path, cache)
                source_receipt.update(info)
            elif source["kind"] == "release":
                info = _download_release(source["url"], source["sha256"], archive_path)
                source_receipt.update(info)
            else:
                raise AcquisitionError(f"unsupported source kind for component {component['id']}")
            extraction = _extract_archive(archive_path, snapshot)
            source_receipt.update(extraction)
            source_receipt["snapshot_path"] = str(snapshot)
            source_receipt["status"] = "verified"
            acquired[key] = (snapshot, source_receipt)
            _write_json(receipt_path, receipt)

        for component in components:
            source = component["source"]
            key = _source_key(source)
            snapshot, _source_receipt = acquired[key]
            project_parts = tuple(
                _windows_segment(part, f"component {component['id']} project_path")
                for part in _relative_parts(component["project_path"], f"component {component['id']} project_path")
            )
            project_path = _safe_child(snapshot, project_parts)
            metadata = _validate_project(project_path, component["version"], component["id"])
            install_parts = tuple(
                _windows_segment(part, f"component {component['id']} install_path")
                for part in _relative_parts(component["install_path"], f"component {component['id']} install_path")
            )
            staged_path = _safe_child(staged_root, install_parts)
            _ensure_parent_directories(staged_root, staged_path.parent)
            _copy_project(project_path, staged_path, transaction_root)
            component_receipt = {
                "id": component["id"],
                "kind": component["kind"],
                "version": component["version"],
                "package_name": metadata["package_name"],
                "source_key": key,
                "project_path": component["project_path"],
                "staged_path": str(staged_path),
                "install_method": component["install_method"],
                "extras": component["extras"],
                "status": "verified",
            }
            receipt["components"].append(component_receipt)
            _write_json(receipt_path, receipt)

        receipt["status"] = "verified"
        receipt["completed_at"] = _now()
        _write_json(receipt_path, receipt)
        return receipt
    except BaseException as exc:
        receipt["status"] = "failed"
        receipt["completed_at"] = _now()
        receipt["errors"].append({
            "type": exc.__class__.__name__,
            "message": str(exc)[:1000] or "Acquisition was interrupted.",
        })
        try:
            _write_json(receipt_path, receipt)
        except OSError:
            pass
        if isinstance(exc, (KeyboardInterrupt, SystemExit)):
            raise
        raise AcquisitionError(
            f"source acquisition failed; transaction receipt: {receipt_path}"
        ) from exc
