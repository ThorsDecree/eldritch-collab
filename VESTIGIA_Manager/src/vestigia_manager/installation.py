from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .acquisition import (
    RECEIPT_SCHEMA_VERSION as ACQUISITION_RECEIPT_SCHEMA_VERSION,
    AcquisitionError,
    _load_plan_and_suite,
    _sha256_file,
    _source_key,
    _validate_project,
)
from .layout import MANAGED_DIRECTORIES, MANAGED_FILES, MANIFEST_RELATIVE_PATH, ManagedLayout
from .manifest import ManifestValidationError, validate_manifest


INSTALLATION_RECEIPT_SCHEMA_VERSION = "vestigia.installation-receipt.v0.1"
_PREPARE_TIMEOUT_SECONDS = 1800
_VERIFY_TIMEOUT_SECONDS = 60
_JSON_LIMIT_BYTES = 16 * 1024 * 1024
_INSTALL_ID = re.compile(r"^txn-[0-9]{8}T[0-9]{6}Z-[a-f0-9]{8}$")
_SECRET_ASSIGNMENT = re.compile(
    r"(?i)\b(token|password|secret|api[_-]?key|authorization|refresh[_-]?token)"
    r"(\s*[:=]\s*)([^\s,;]+)"
)
_URL_CREDENTIALS = re.compile(r"(?i)(https?://)[^/\s:@]+:[^/@\s]+@")
_QUERY_SECRET = re.compile(
    r"(?i)([?&](?:token|key|secret|password|sig|signature|credential)=)[^&\s]+"
)


class InstallationError(ValueError):
    """A verified acquisition cannot be safely applied."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _json_file(path: Path, label: str) -> dict[str, Any]:
    try:
        mode = path.lstat().st_mode
        if stat.S_ISLNK(mode) or not stat.S_ISREG(mode):
            raise InstallationError(f"{label} must be a regular file")
        if path.stat().st_size > _JSON_LIMIT_BYTES:
            raise InstallationError(f"{label} is larger than the supported limit")
        value = json.loads(path.read_text(encoding="utf-8-sig"))
    except InstallationError:
        raise
    except (OSError, json.JSONDecodeError, UnicodeError) as exc:
        raise InstallationError(f"cannot read {label}: {exc.__class__.__name__}") from exc
    if not isinstance(value, dict):
        raise InstallationError(f"{label} must contain a JSON object")
    return value


def _atomic_json(path: Path, value: dict[str, Any]) -> None:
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


def _new_json(path: Path, value: dict[str, Any]) -> None:
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        with temporary.open("x", encoding="utf-8", newline="\n") as stream:
            json.dump(value, stream, indent=2, ensure_ascii=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        # A hard-link publish is atomic and fails if a manifest appeared meanwhile.
        os.link(temporary, path)
    except FileExistsError as exc:
        raise InstallationError(f"refusing to replace existing file: {path}") from exc
    except OSError as exc:
        raise InstallationError(f"cannot atomically publish {path}: {exc.__class__.__name__}") from exc
    finally:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass


def _safe_diagnostic(output: str) -> str:
    cleaned = _URL_CREDENTIALS.sub(r"\1[redacted]@", output)
    cleaned = _QUERY_SECRET.sub(r"\1[redacted]", cleaned)
    cleaned = _SECRET_ASSIGNMENT.sub(r"\1\2[redacted]", cleaned)
    lines = [line.strip() for line in cleaned.replace("\x1b", "").splitlines() if line.strip()]
    if not lines:
        return ""
    return "; detail: " + " | ".join(lines[-3:])[:600]


def _tree_digest(root: Path) -> str:
    try:
        root_mode = root.lstat().st_mode
    except OSError as exc:
        raise InstallationError(f"staged project is missing: {root}") from exc
    if stat.S_ISLNK(root_mode) or not stat.S_ISDIR(root_mode):
        raise InstallationError(f"staged project is not a real directory: {root}")
    digest = hashlib.sha256()
    try:
        def walk_error(error: OSError) -> None:
            raise InstallationError(f"cannot inspect project tree: {error.__class__.__name__}")

        for current_text, directories, filenames in os.walk(root, followlinks=False, onerror=walk_error):
            current = Path(current_text)
            directories.sort(key=lambda item: (item.casefold(), item))
            filenames.sort(key=lambda item: (item.casefold(), item))
            for name in directories:
                path = current / name
                mode = path.lstat().st_mode
                if stat.S_ISLNK(mode) or not stat.S_ISDIR(mode):
                    raise InstallationError(f"project contains a link or special directory: {path}")
                relative = path.relative_to(root).as_posix()
                digest.update(b"D\0" + relative.encode("utf-8") + b"\0")
            for name in filenames:
                path = current / name
                mode = path.lstat().st_mode
                if stat.S_ISLNK(mode) or not stat.S_ISREG(mode):
                    raise InstallationError(f"project contains a link or special file: {path}")
                relative = path.relative_to(root).as_posix()
                digest.update(b"F\0" + relative.encode("utf-8") + b"\0")
                with path.open("rb") as stream:
                    while chunk := stream.read(1024 * 1024):
                        digest.update(chunk)
                    digest.update(b"\0")
    except InstallationError:
        raise
    except OSError as exc:
        raise InstallationError(f"cannot inspect staged project: {exc.__class__.__name__}") from exc
    return digest.hexdigest()


def _validate_recipe(suite: dict[str, Any]) -> None:
    components = suite.get("components")
    if not isinstance(components, list) or len(components) != 2:
        raise InstallationError("this installation slice supports the catalogued Runtime and MCP Server pair")
    by_kind = {component.get("kind"): component for component in components if isinstance(component, dict)}
    if set(by_kind) != {"runtime", "mcp-server"}:
        raise InstallationError("the selected suite must contain one Runtime and one MCP Server component")
    if {component.get("id") for component in components if isinstance(component, dict)} != {"runtime", "mcp-server"}:
        raise InstallationError("the selected suite uses component IDs outside the supported install recipe")
    if by_kind["runtime"].get("install_path") != "Runtime":
        raise InstallationError("the selected Runtime install path is not supported by the current environment recipe")
    if by_kind["mcp-server"].get("install_path") != "MCP_Server":
        raise InstallationError("the selected MCP install path is not supported by the current environment recipe")
    expected_extras = {
        "runtime": ["web-ui", "mcp-context"],
        "mcp-server": [],
    }
    for component in components:
        if component.get("install_method") != "python-package":
            raise InstallationError(f"unsupported install method for component {component.get('id')}")
        if component.get("extras") != expected_extras[component["id"]]:
            raise InstallationError(
                f"component {component.get('id')} extras do not match the current environment preparation recipe"
            )
    environments = suite.get("environments")
    if not isinstance(environments, list):
        raise InstallationError("the selected suite has no environment recipe")
    recipes = {item.get("id"): item for item in environments if isinstance(item, dict)}
    expected = {
        "runtime": ("Runtime/.venv", {"runtime", "mcp-server"}),
        "house-mcp": ("MCP_Server/.venv", {"mcp-server"}),
    }
    if set(recipes) != set(expected):
        raise InstallationError("the selected suite's environment IDs do not match the supported install recipe")
    for env_id, (path, component_ids) in expected.items():
        record = recipes[env_id]
        if record.get("path") != path or set(record.get("component_ids", [])) != component_ids:
            raise InstallationError(f"environment recipe {env_id} does not match the supported component layout")


def _transaction_from_receipt(receipt_path: str | Path, root: Path) -> tuple[Path, dict[str, Any]]:
    raw_path = Path(receipt_path).expanduser().absolute()
    if raw_path.is_symlink():
        raise InstallationError("the acquisition receipt cannot be a symbolic link")
    receipt = _json_file(raw_path, "acquisition receipt")
    transaction_id = receipt.get("transaction_id")
    if not isinstance(transaction_id, str) or not _INSTALL_ID.fullmatch(transaction_id):
        raise InstallationError("the acquisition receipt has an invalid transaction ID")
    transaction_root = root / "Recovery" / "transactions" / transaction_id
    try:
        transaction_mode = transaction_root.lstat().st_mode
    except OSError as exc:
        raise InstallationError("the acquisition transaction directory is missing") from exc
    if stat.S_ISLNK(transaction_mode) or not stat.S_ISDIR(transaction_mode):
        raise InstallationError("the acquisition transaction path is not a real directory")
    expected_receipt = transaction_root / "acquisition.json"
    try:
        if raw_path.resolve(strict=True) != expected_receipt.resolve(strict=True):
            raise InstallationError("the receipt is not inside this installation root's transaction workspace")
    except OSError as exc:
        raise InstallationError("the acquisition transaction path cannot be resolved") from exc
    if receipt.get("schema_version") != ACQUISITION_RECEIPT_SCHEMA_VERSION:
        raise InstallationError("the acquisition receipt uses an unsupported schema version")
    if receipt.get("status") != "verified":
        raise InstallationError("only a verified acquisition can be installed")
    if receipt.get("writes_installation") is not False:
        raise InstallationError("the acquisition receipt has an unexpected write contract")
    return transaction_root, receipt


def _root_preflight(root: Path) -> ManagedLayout:
    if root.is_symlink():
        raise InstallationError("the selected installation root is a symbolic link; choose its resolved target")
    try:
        mode = root.lstat().st_mode
    except OSError as exc:
        raise InstallationError("the acquired installation root is missing") from exc
    if stat.S_ISLNK(mode) or not stat.S_ISDIR(mode):
        raise InstallationError("the acquired installation root is not a real directory")
    try:
        with os.scandir(root) as entries:
            names = {entry.name for entry in entries}
    except OSError as exc:
        raise InstallationError(f"cannot inspect the installation root: {exc.__class__.__name__}") from exc
    if names != {"Recovery"}:
        raise InstallationError("the installation root changed after acquisition; review existing paths and use recovery")
    recovery = root / "Recovery"
    transactions = recovery / "transactions"
    for path in (recovery, transactions):
        try:
            path_mode = path.lstat().st_mode
        except OSError as exc:
            raise InstallationError(f"required transaction directory is missing: {path}") from exc
        if stat.S_ISLNK(path_mode) or not stat.S_ISDIR(path_mode):
            raise InstallationError(f"required transaction path is not a real directory: {path}")
    layout = ManagedLayout(root)
    for kind, relative, path in layout.planned_paths():
        if relative.startswith("Recovery/"):
            continue
        if relative == "Recovery":
            continue
        if path.exists() or path.is_symlink():
            raise InstallationError(f"managed destination already exists and will be preserved: {relative}")
    return layout


def _preflight(receipt_path: str | Path, root: str | Path) -> dict[str, Any]:
    root_path = Path(root).expanduser().absolute()
    if root_path.is_symlink():
        raise InstallationError("the selected installation root is a symbolic link; choose its resolved target")
    root_path = root_path.resolve(strict=False)
    layout = _root_preflight(root_path)
    transaction_root, receipt = _transaction_from_receipt(receipt_path, root_path)
    plan_path = transaction_root / "plan.json"
    plan, suite, catalog_origin = _load_plan_and_suite(plan_path, root_path)
    if receipt.get("target_root") != str(root_path):
        raise InstallationError("the acquisition receipt targets a different installation root")
    if receipt.get("catalog_origin") != catalog_origin:
        raise InstallationError("the acquisition receipt does not match the current suite catalog")
    if receipt.get("catalog_id") != plan["candidate_sources"].get("catalog_id"):
        raise InstallationError("the acquisition receipt does not match the selected catalog")
    if receipt.get("suite_id") != suite["id"]:
        raise InstallationError("the acquisition receipt does not match the selected suite")
    _validate_recipe(suite)

    source_by_key: dict[str, dict[str, Any]] = {}
    for component in suite["components"]:
        key = _source_key(component["source"])
        source_by_key[key] = component["source"]
    source_rows = receipt.get("sources")
    if not isinstance(source_rows, list) or len(source_rows) != len(source_by_key):
        raise InstallationError("the acquisition receipt has an incomplete source list")
    receipt_sources: dict[str, dict[str, Any]] = {}
    for item in source_rows:
        if not isinstance(item, dict) or not isinstance(item.get("source_key"), str):
            raise InstallationError("the acquisition receipt contains a malformed source record")
        key = item["source_key"]
        if key in receipt_sources:
            raise InstallationError("the acquisition receipt contains duplicate source records")
        receipt_sources[key] = item
    if set(receipt_sources) != set(source_by_key):
        raise InstallationError("the acquisition receipt source pins no longer match the selected suite")

    for key, source in source_by_key.items():
        item = receipt_sources[key]
        if item.get("status") != "verified" or item.get("kind") != source["kind"]:
            raise InstallationError(f"source {key} was not recorded as verified")
        if source["kind"] == "git-commit":
            if item.get("repository") != source["repository"] or str(item.get("commit", "")).lower() != source["commit"].lower():
                raise InstallationError(f"Git source {key} no longer matches the selected catalog pin")
        else:
            if item.get("url") != source["url"] or str(item.get("expected_sha256", "")).lower() != source["sha256"].lower():
                raise InstallationError(f"release source {key} no longer matches the selected catalog pin")
        archive_path = transaction_root / "sources" / f"{key}.archive"
        snapshot_path = transaction_root / "sources" / key
        try:
            if Path(item.get("archive_path", "")).resolve(strict=True) != archive_path.resolve(strict=True):
                raise InstallationError(f"source {key} archive path is outside its transaction")
            if Path(item.get("snapshot_path", "")).resolve(strict=True) != snapshot_path.resolve(strict=True):
                raise InstallationError(f"source {key} snapshot path is outside its transaction")
            archive_mode = archive_path.lstat().st_mode
            snapshot_mode = snapshot_path.lstat().st_mode
            if stat.S_ISLNK(archive_mode) or not stat.S_ISREG(archive_mode):
                raise InstallationError(f"source {key} archive is not a regular file")
            if stat.S_ISLNK(snapshot_mode) or not stat.S_ISDIR(snapshot_mode):
                raise InstallationError(f"source {key} snapshot is not a real directory")
            archive_digest = _sha256_file(archive_path)
        except OSError as exc:
            raise InstallationError(f"source {key} data is missing or unreadable") from exc
        if item.get("kind") == "git-commit":
            expected_archive_digest = item.get("archive_sha256")
            if item.get("resolved_commit") != source["commit"] or archive_digest != expected_archive_digest:
                raise InstallationError(f"Git source {key} archive no longer matches its verified receipt")
        else:
            if archive_digest.lower() != source["sha256"].lower() or item.get("resolved_sha256") != source["sha256"]:
                raise InstallationError(f"release source {key} archive no longer matches its catalogued digest")
        if archive_path.stat().st_size != item.get("archive_bytes"):
            raise InstallationError(f"source {key} archive size no longer matches its receipt")

    component_rows = receipt.get("components")
    if not isinstance(component_rows, list) or len(component_rows) != len(suite["components"]):
        raise InstallationError("the acquisition receipt has an incomplete component list")
    by_id: dict[str, dict[str, Any]] = {}
    for item in component_rows:
        if not isinstance(item, dict) or not isinstance(item.get("id"), str) or item["id"] in by_id:
            raise InstallationError("the acquisition receipt contains malformed or duplicate components")
        by_id[item["id"]] = item
    expected_ids = {item["id"] for item in suite["components"]}
    if set(by_id) != expected_ids:
        raise InstallationError("the acquired component set no longer matches the selected suite")

    for component in suite["components"]:
        item = by_id[component["id"]]
        source_key = _source_key(component["source"])
        expected_stage = transaction_root / "staged" / Path(*component["install_path"].split("/"))
        if (
            item.get("status") != "verified"
            or item.get("kind") != component["kind"]
            or item.get("version") != component["version"]
            or item.get("source_key") != source_key
            or item.get("project_path") != component["project_path"]
            or item.get("install_method") != component["install_method"]
            or item.get("extras") != component["extras"]
        ):
            raise InstallationError(f"acquired component {component['id']} no longer matches the selected suite")
        try:
            recorded_stage = Path(item.get("staged_path", "")).resolve(strict=True)
            source_project = transaction_root / "sources" / source_key / Path(*component["project_path"].split("/"))
            staged_project = expected_stage
            if recorded_stage != staged_project.resolve(strict=True):
                raise InstallationError(f"component {component['id']} staged path is outside its transaction")
            metadata = _validate_project(staged_project, component["version"], component["id"])
        except (OSError, AcquisitionError) as exc:
            raise InstallationError(f"component {component['id']} staged project is missing or invalid") from exc
        if item.get("package_name") != metadata["package_name"]:
            raise InstallationError(f"component {component['id']} package name no longer matches its receipt")
        if _tree_digest(source_project) != _tree_digest(staged_project):
            raise InstallationError(f"component {component['id']} staged files changed after acquisition")

    disk = plan.get("disk")
    minimum = disk.get("minimum_free_bytes") if isinstance(disk, dict) else None
    if isinstance(minimum, int) and not isinstance(minimum, bool) and minimum > 0:
        try:
            free = shutil.disk_usage(root_path).free
        except OSError as exc:
            raise InstallationError("cannot measure free space for environment preparation") from exc
        if free < minimum:
            raise InstallationError("available disk space is now below the operator-supplied threshold")

    return {
        "root": root_path,
        "layout": layout,
        "transaction_root": transaction_root,
        "receipt": receipt,
        "plan": plan,
        "suite": suite,
        "catalog_origin": catalog_origin,
        "components_by_id": by_id,
    }


def preview_install(receipt_path: str | Path, root: str | Path) -> dict[str, Any]:
    """Return the verified installation effects without changing files."""
    selected = _preflight(receipt_path, root)
    suite = selected["suite"]
    return {
        "root": str(selected["root"]),
        "suite_id": suite["id"],
        "catalog_id": selected["plan"]["candidate_sources"]["catalog_id"],
        "python_executable": sys.executable,
        "python_version": f"{sys.version_info.major}.{sys.version_info.minor}",
        "components": [
            {
                "id": component["id"],
                "kind": component["kind"],
                "version": component["version"],
                "install_path": component["install_path"],
                "extras": component["extras"],
                "source": (
                    f"{component['source']['repository']} at {component['source']['commit']}"
                    if component["source"]["kind"] == "git-commit"
                    else f"{component['source']['url']} (SHA-256 {component['source']['sha256']})"
                ),
            }
            for component in suite["components"]
        ],
        "environments": [
            {"id": item["id"], "path": item["path"], "component_ids": item["component_ids"]}
            for item in suite["environments"]
        ],
        "network_access": True,
        "manifest_path": str(selected["layout"].resolve_managed(MANIFEST_RELATIVE_PATH)),
    }


def _claim_lock(root: Path, transaction_id: str) -> tuple[Path, str]:
    lock_path = root / "Recovery" / "install.lock"
    token = f"{transaction_id}:{uuid.uuid4().hex}"
    try:
        descriptor = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(descriptor, "w", encoding="ascii", newline="\n") as stream:
            stream.write(token + "\n")
            stream.flush()
            os.fsync(stream.fileno())
    except FileExistsError as exc:
        raise InstallationError("another installation operation is active or needs recovery") from exc
    except OSError as exc:
        raise InstallationError(f"cannot claim the installation lock: {exc.__class__.__name__}") from exc
    return lock_path, token


def _release_lock(path: Path, token: str) -> None:
    try:
        if path.read_text(encoding="ascii").strip() == token:
            path.unlink()
    except OSError:
        pass


def _start_receipt(selected: dict[str, Any]) -> dict[str, Any]:
    suite = selected["suite"]
    return {
        "schema_version": INSTALLATION_RECEIPT_SCHEMA_VERSION,
        "transaction_id": selected["receipt"]["transaction_id"],
        "status": "installing",
        "started_at": _now(),
        "completed_at": None,
        "catalog_origin": selected["catalog_origin"],
        "catalog_id": selected["plan"]["candidate_sources"]["catalog_id"],
        "suite_id": suite["id"],
        "target_root": str(selected["root"]),
        "transaction_path": str(selected["transaction_root"]),
        "current_step": None,
        "network_access": True,
        "manifest_written": False,
        "manifest_path": str(selected["layout"].resolve_managed(MANIFEST_RELATIVE_PATH)),
        "steps": [],
        "components": [],
        "environments": [],
        "errors": [],
    }


def _checkpoint(receipt: dict[str, Any], path: Path, step_id: str, status: str, detail: str | None = None) -> None:
    receipt["current_step"] = step_id
    step = next((item for item in receipt["steps"] if item["id"] == step_id), None)
    if step is None:
        step = {"id": step_id, "status": status, "started_at": _now(), "completed_at": None}
        receipt["steps"].append(step)
    step["status"] = status
    if status in {"passed", "failed"}:
        step["completed_at"] = _now()
    if detail:
        step["detail"] = detail[:800]
    _atomic_json(path, receipt)


def _materialize_layout(layout: ManagedLayout, component_paths: set[str]) -> None:
    for relative in MANAGED_DIRECTORIES:
        # copytree creates these exact destination roots. Pre-creating them would
        # make its default no-overwrite behavior reject the verified install.
        if relative in component_paths:
            continue
        path = layout.resolve_managed(relative)
        try:
            path.mkdir()
        except FileExistsError:
            mode = path.lstat().st_mode
            if stat.S_ISLNK(mode) or not stat.S_ISDIR(mode):
                raise InstallationError(f"managed directory conflicts with a non-directory: {relative}")
        except OSError as exc:
            raise InstallationError(f"cannot create managed directory {relative}: {exc.__class__.__name__}") from exc


def _copy_sources(selected: dict[str, Any], receipt: dict[str, Any], receipt_path: Path) -> None:
    suite = selected["suite"]
    transaction_root = selected["transaction_root"]
    layout = selected["layout"]
    for component in suite["components"]:
        component_receipt = {
            "id": component["id"],
            "version": component["version"],
            "install_path": component["install_path"],
            "status": "copying",
        }
        receipt["components"].append(component_receipt)
        _atomic_json(receipt_path, receipt)
        source = transaction_root / "staged" / Path(*component["install_path"].split("/"))
        destination = layout.resolve_managed(component["install_path"])
        try:
            shutil.copytree(source, destination, symlinks=False)
        except OSError as exc:
            raise InstallationError(
                f"cannot materialize {component['id']} at its managed path: {exc.__class__.__name__}"
            ) from exc
        component_receipt["status"] = "copied"
        component_receipt["tree_sha256"] = _tree_digest(destination)
        _atomic_json(receipt_path, receipt)


def _run_command(command: list[str], *, cwd: Path, label: str, timeout: int) -> None:
    try:
        result = subprocess.run(
            command,
            cwd=cwd,
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as exc:
        raise InstallationError(f"{label} timed out after {timeout} seconds") from exc
    except OSError as exc:
        raise InstallationError(f"{label} could not start: {exc.__class__.__name__}") from exc
    if result.returncode:
        detail = _safe_diagnostic((result.stdout or "") + "\n" + (result.stderr or ""))
        raise InstallationError(f"{label} failed with exit code {result.returncode}{detail}")


def _prepare_environments(selected: dict[str, Any]) -> dict[str, Any]:
    root = selected["root"]
    layout = selected["layout"]
    runtime_root = layout.resolve_managed("Runtime")
    mcp_root = layout.resolve_managed("MCP_Server")
    helper = runtime_root / "tools" / "prepare_environment.py"
    try:
        mode = helper.lstat().st_mode
    except OSError as exc:
        raise InstallationError("the staged Runtime does not contain tools/prepare_environment.py") from exc
    if stat.S_ISLNK(mode) or not stat.S_ISREG(mode):
        raise InstallationError("the Runtime environment preparation helper is not a regular file")
    _run_command(
        [
            sys.executable,
            "-I",
            str(helper),
            "--runtime-root",
            str(runtime_root),
            "--mcp-root",
            str(mcp_root),
            "--standalone-mcp",
        ],
        cwd=root,
        label="Runtime and standalone MCP environment preparation",
        timeout=_PREPARE_TIMEOUT_SECONDS,
    )
    return {
        "runtime": runtime_root / ".venv",
        "house-mcp": mcp_root / ".venv",
    }


def _verify_environments(environments: dict[str, Path], selected: dict[str, Any]) -> list[dict[str, Any]]:
    windows = os.name == "nt"
    scripts_dir = "Scripts" if windows else "bin"
    python_name = "python.exe" if windows else "python"
    executable_suffix = ".exe" if windows else ""
    runtime_root = selected["layout"].resolve_managed("Runtime")
    mcp_root = selected["layout"].resolve_managed("MCP_Server")
    probes: list[tuple[str, Path, str]] = [
        ("runtime", environments["runtime"], str(runtime_root)),
        ("house-mcp", environments["house-mcp"], str(runtime_root)),
    ]
    report = []
    for env_id, environment, runtime_path in probes:
        python = environment / scripts_dir / python_name
        try:
            mode = python.lstat().st_mode
        except OSError as exc:
            raise InstallationError(f"environment {env_id} has no Python interpreter") from exc
        if stat.S_ISLNK(mode) or not stat.S_ISREG(mode):
            raise InstallationError(f"environment {env_id} interpreter is not a regular file")
        mcp_path = str(mcp_root)
        code = (
            "from pathlib import Path; "
            "import vestigia, vestigia_mcp.cli; "
            f"assert Path(vestigia.__file__).resolve().is_relative_to(Path({runtime_path!r}) / 'src'); "
            f"assert Path(vestigia_mcp.cli.__file__).resolve().is_relative_to(Path({mcp_path!r}) / 'src')"
        )
        _run_command([str(python), "-I", "-m", "pip", "check"], cwd=selected["root"], label=f"{env_id} dependency check", timeout=_VERIFY_TIMEOUT_SECONDS)
        _run_command([str(python), "-I", "-c", code], cwd=selected["root"], label=f"{env_id} import-origin check", timeout=_VERIFY_TIMEOUT_SECONDS)
        mcp_entry = environment / scripts_dir / f"vestigia-mcp{executable_suffix}"
        _run_command([str(mcp_entry), "--help"], cwd=selected["root"], label=f"{env_id} MCP CLI check", timeout=_VERIFY_TIMEOUT_SECONDS)
        if env_id == "runtime":
            runtime_entry = environment / scripts_dir / f"vestigia{executable_suffix}"
            _run_command([str(runtime_entry), "--help"], cwd=selected["root"], label="Runtime CLI check", timeout=_VERIFY_TIMEOUT_SECONDS)
        report.append({
            "id": env_id,
            "path": str(environment),
            "python": str(python),
            "status": "verified",
        })
    return report


def _software_manifest(selected: dict[str, Any]) -> dict[str, Any]:
    suite = selected["suite"]
    components = []
    for component in suite["components"]:
        source = component["source"]
        if source["kind"] == "git-commit":
            source_record = {
                "kind": "git-commit",
                "repository": source["repository"],
                "commit": source["commit"],
            }
        else:
            source_record = {
                "kind": "release",
                "artifact_sha256": source["sha256"],
            }
        components.append({
            "id": component["id"],
            "kind": component["kind"],
            "version": component["version"],
            "source": source_record,
            "install_path": {"kind": "managed", "path": component["install_path"]},
            "extras": list(component["extras"]),
        })
    environments = [
        {
            "id": item["id"],
            "path": {"kind": "managed", "path": item["path"]},
            "component_ids": list(item["component_ids"]),
        }
        for item in suite["environments"]
    ]
    manifest = {
        "schema_version": "vestigia.installation.v0.1",
        "installation_id": f"welcome-home-{uuid.uuid4().hex[:24]}",
        "release_channel": suite["channel"],
        "components": components,
        "environments": environments,
        "homes": [],
        "deployments": [],
        "runtime_instances": [],
        "module_selections": [],
    }
    try:
        validate_manifest(manifest, selected["layout"])
    except ManifestValidationError as exc:
        raise InstallationError(f"generated software-only manifest failed validation: {exc}") from exc
    return manifest


def apply_acquisition(receipt_path: str | Path, root: str | Path) -> dict[str, Any]:
    """Install one verified staged suite and commit its software-only manifest."""
    first = _preflight(receipt_path, root)
    transaction_id = first["receipt"]["transaction_id"]
    lock_path, token = _claim_lock(first["root"], transaction_id)
    installation_receipt_path = first["transaction_root"] / "installation-receipt.json"
    try:
        selected = _preflight(receipt_path, root)
        if installation_receipt_path.exists() or installation_receipt_path.is_symlink():
            raise InstallationError("this acquisition transaction already has an installation receipt; use recovery review")
        receipt = _start_receipt(selected)
        _new_json(installation_receipt_path, receipt)
        try:
            _checkpoint(receipt, installation_receipt_path, "materialize-layout", "running")
            _materialize_layout(
                selected["layout"],
                {component["install_path"] for component in selected["suite"]["components"]},
            )
            _checkpoint(receipt, installation_receipt_path, "materialize-layout", "passed")

            _checkpoint(receipt, installation_receipt_path, "copy-components", "running")
            _copy_sources(selected, receipt, installation_receipt_path)
            _checkpoint(receipt, installation_receipt_path, "copy-components", "passed")

            _checkpoint(receipt, installation_receipt_path, "prepare-environments", "running")
            environments = _prepare_environments(selected)
            _checkpoint(receipt, installation_receipt_path, "prepare-environments", "passed")
            _checkpoint(receipt, installation_receipt_path, "verify-environments", "running")
            receipt["environments"] = _verify_environments(environments, selected)
            _checkpoint(receipt, installation_receipt_path, "verify-environments", "passed")

            _checkpoint(receipt, installation_receipt_path, "validate-manifest", "running")
            manifest = _software_manifest(selected)
            _checkpoint(receipt, installation_receipt_path, "validate-manifest", "passed")

            manifest_path = selected["layout"].resolve_managed(MANIFEST_RELATIVE_PATH)
            _checkpoint(receipt, installation_receipt_path, "commit-manifest", "running")
            _new_json(manifest_path, manifest)
            receipt["manifest_written"] = True
            receipt["manifest_sha256"] = _sha256_file(manifest_path)
            _checkpoint(receipt, installation_receipt_path, "commit-manifest", "passed")

            receipt["status"] = "verified"
            receipt["completed_at"] = _now()
            receipt["current_step"] = "complete"
            _atomic_json(installation_receipt_path, receipt)
            return receipt
        except BaseException as exc:
            receipt["status"] = "failed"
            receipt["completed_at"] = _now()
            if receipt.get("current_step"):
                step = next((item for item in receipt["steps"] if item["id"] == receipt["current_step"]), None)
                if step is not None and step.get("status") == "running":
                    step["status"] = "failed"
                    step["completed_at"] = _now()
            receipt["errors"].append({
                "type": exc.__class__.__name__,
                "message": _safe_diagnostic(str(exc))[:800] or exc.__class__.__name__,
            })
            try:
                _atomic_json(installation_receipt_path, receipt)
            except OSError:
                pass
            if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                raise
            if isinstance(exc, InstallationError):
                raise InstallationError(
                    f"installation failed; receipt: {installation_receipt_path}; {exc}"
                ) from exc
            raise InstallationError(
                f"installation failed; receipt: {installation_receipt_path}; {exc.__class__.__name__}"
            ) from exc
    finally:
        _release_lock(lock_path, token)
