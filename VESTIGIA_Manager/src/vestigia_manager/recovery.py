from __future__ import annotations

import json
import os
import shutil
import stat
from pathlib import Path
from typing import Any

from .installation import (
    INSTALLATION_RECEIPT_SCHEMA_VERSION,
    InstallationError,
    _atomic_json,
    _claim_lock,
    _check_managed_path,
    _finalize_receipt_from_candidate,
    _is_reparse_info,
    _json_file,
    _lock_state,
    _preflight,
    _release_lock,
    _sha256_file,
    _tree_digest,
    _now,
    apply_acquisition,
)
from .layout import MANAGED_DIRECTORIES, MANIFEST_RELATIVE_PATH
from .manifest import ManifestValidationError, validate_manifest


def _installation_receipt_path(selected: dict[str, Any]) -> Path:
    return selected["transaction_root"] / "installation-receipt.json"


def _read_installation_receipt(selected: dict[str, Any]) -> dict[str, Any] | None:
    path = _installation_receipt_path(selected)
    if not path.exists() and not path.is_symlink():
        return None
    receipt = _json_file(path, "installation receipt")
    if receipt.get("schema_version") != INSTALLATION_RECEIPT_SCHEMA_VERSION:
        raise InstallationError("installation receipt uses an unsupported schema version")
    if receipt.get("transaction_id") != selected["receipt"].get("transaction_id"):
        raise InstallationError("installation receipt transaction ID does not match acquisition")
    if receipt.get("target_root") != str(selected["root"]):
        raise InstallationError("installation receipt targets a different root")
    if receipt.get("catalog_id") != selected["plan"]["candidate_sources"].get("catalog_id"):
        raise InstallationError("installation receipt catalog does not match acquisition")
    if receipt.get("suite_id") != selected["suite"]["id"]:
        raise InstallationError("installation receipt suite does not match acquisition")
    return receipt


def _matching_tree_subset(source: Path, destination: Path) -> bool:
    """Prove a partial copy contains only unchanged files from the staged source."""
    try:
        root_info = destination.lstat()
    except FileNotFoundError:
        return True
    except OSError:
        return False
    if stat.S_ISLNK(root_info.st_mode) or _is_reparse_info(root_info) or not stat.S_ISDIR(root_info.st_mode):
        return False
    try:
        for current_text, directories, filenames in os.walk(destination, followlinks=False):
            current = Path(current_text)
            relative_root = current.relative_to(destination)
            source_root = source / relative_root
            try:
                source_root_info = source_root.lstat()
            except OSError:
                return False
            if stat.S_ISLNK(source_root_info.st_mode) or _is_reparse_info(source_root_info) or not stat.S_ISDIR(source_root_info.st_mode):
                return False
            if relative_root == Path("."):
                directories[:] = [name for name in directories if name != ".venv"]
                filenames[:] = [name for name in filenames if name != ".venv"]
            directories.sort()
            filenames.sort()
            for name in directories:
                item = current / name
                info = item.lstat()
                expected = source_root / name
                try:
                    expected_info = expected.lstat()
                except OSError:
                    return False
                if (
                    stat.S_ISLNK(info.st_mode)
                    or _is_reparse_info(info)
                    or not stat.S_ISDIR(info.st_mode)
                    or stat.S_ISLNK(expected_info.st_mode)
                    or _is_reparse_info(expected_info)
                    or not stat.S_ISDIR(expected_info.st_mode)
                ):
                    return False
            for name in filenames:
                item = current / name
                expected = source_root / name
                info = item.lstat()
                try:
                    expected_info = expected.lstat()
                except OSError:
                    return False
                if (
                    stat.S_ISLNK(info.st_mode)
                    or _is_reparse_info(info)
                    or not stat.S_ISREG(info.st_mode)
                    or stat.S_ISLNK(expected_info.st_mode)
                    or _is_reparse_info(expected_info)
                    or not stat.S_ISREG(expected_info.st_mode)
                    or _sha256_file(item) != _sha256_file(expected)
                ):
                    return False
    except OSError:
        return False
    return True


def _assert_removable_tree(path: Path) -> None:
    """Prove removal will not traverse a Windows reparse point or mount."""
    try:
        info = path.lstat()
    except OSError as exc:
        raise InstallationError(f"cannot inspect managed path before removal: {path}") from exc
    if stat.S_ISLNK(info.st_mode) or _is_reparse_info(info) or not stat.S_ISDIR(info.st_mode):
        raise InstallationError(f"refusing to remove an unsafe managed path: {path}")
    if os.path.ismount(path):
        raise InstallationError(f"refusing to remove a mounted managed path: {path}")
    def fail_on_walk_error(error: OSError) -> None:
        raise error

    try:
        for current_text, directories, filenames in os.walk(path, followlinks=False, onerror=fail_on_walk_error):
            current = Path(current_text)
            for name in directories + filenames:
                child = current / name
                child_info = child.lstat()
                if _is_reparse_info(child_info):
                    raise InstallationError(f"refusing to remove a tree containing a Windows reparse point: {child}")
                if stat.S_ISDIR(child_info.st_mode) and not stat.S_ISLNK(child_info.st_mode) and os.path.ismount(child):
                    raise InstallationError(f"refusing to remove a tree containing a mount point: {child}")
    except OSError as exc:
        raise InstallationError(f"cannot inspect managed tree before removal: {path}") from exc


def _safe_remove_tree(path: Path) -> None:
    """Remove a transaction-owned managed tree without traversing links or mount points."""
    _assert_removable_tree(path)
    try:
        shutil.rmtree(path)
    except OSError as exc:
        raise InstallationError(f"could not remove transaction-owned path {path}: {exc.__class__.__name__}") from exc


def _component_states(selected: dict[str, Any]) -> list[dict[str, str]]:
    states = []
    for component in selected["suite"]["components"]:
        source = selected["transaction_root"] / "staged" / Path(*component["install_path"].split("/"))
        destination = _check_managed_path(selected["layout"], component["install_path"], final_kind="directory")
        if not destination.exists():
            state = "absent"
        else:
            try:
                if _tree_digest(source, exclude_top_level=frozenset({'.venv'})) == _tree_digest(destination, exclude_top_level=frozenset({'.venv'})):
                    state = "complete"
                elif _matching_tree_subset(source, destination):
                    state = "partial_owned"
                else:
                    state = "modified_or_unsafe"
            except (OSError, InstallationError):
                state = "modified_or_unsafe"
        states.append({"id": component["id"], "path": str(destination), "state": state})
    return states


def _environment_states(selected: dict[str, Any], receipt: dict[str, Any] | None) -> list[dict[str, str]]:
    intents = {
        item.get("id"): item
        for item in (receipt or {}).get("environment_intents", [])
        if isinstance(item, dict)
    }
    states = []
    for environment in selected["suite"]["environments"]:
        env_id = environment["id"]
        path = _check_managed_path(selected["layout"], environment["path"], final_kind="directory")
        intent = intents.get(env_id)
        verified_legacy = any(
            isinstance(item, dict)
            and item.get("id") == env_id
            and item.get("path") == str(path)
            and item.get("status") == "verified"
            for item in (receipt or {}).get("environments", [])
        )
        if not path.exists():
            state = "absent"
        elif not intent or intent.get("observed_absent") is not True or intent.get("path") != str(path):
            state = "unowned"
        else:
            try:
                _assert_removable_tree(path)
            except InstallationError:
                state = "unsafe"
            else:
                if (receipt or {}).get("status") == "verified" and verified_legacy:
                    state = "verified"
                else:
                    scripts = "Scripts" if os.name == "nt" else "bin"
                    python_name = "python.exe" if os.name == "nt" else "python"
                    try:
                        cfg_info = (path / "pyvenv.cfg").lstat()
                        python_info = (path / scripts / python_name).lstat()
                    except FileNotFoundError:
                        state = "incomplete"
                    except OSError:
                        state = "unsafe"
                    else:
                        cfg_unsafe = stat.S_ISLNK(cfg_info.st_mode) or _is_reparse_info(cfg_info)
                        python_unsafe = _is_reparse_info(python_info) or (
                            stat.S_ISLNK(python_info.st_mode) and os.name == "nt"
                        )
                        if cfg_unsafe or python_unsafe:
                            state = "unsafe"
                        elif (
                            stat.S_ISREG(cfg_info.st_mode)
                            and (
                                stat.S_ISREG(python_info.st_mode)
                                or (os.name != "nt" and stat.S_ISLNK(python_info.st_mode))
                            )
                        ):
                            state = "usable"
                        else:
                            state = "incomplete"
        states.append({"id": env_id, "path": str(path), "state": state})
    return states


def _manifest_state(selected: dict[str, Any], receipt: dict[str, Any] | None) -> str:
    path = _check_managed_path(selected["layout"], MANIFEST_RELATIVE_PATH, final_kind="file")
    if not path.exists():
        return "absent"
    try:
        digest = _sha256_file(path)
    except OSError:
        return "unsafe"
    expected = (receipt or {}).get("manifest_candidate_sha256")
    candidate = (receipt or {}).get("manifest_candidate")
    if isinstance(expected, str) and isinstance(candidate, dict) and digest == expected:
        try:
            actual = _json_file(path, "installation manifest")
            if actual == candidate:
                validate_manifest(actual, selected["layout"])
                return "matches_candidate"
        except (InstallationError, ManifestValidationError):
            pass
    if (receipt or {}).get("status") == "verified" and digest == (receipt or {}).get("manifest_sha256"):
        try:
            actual = _json_file(path, "installation manifest")
            validate_manifest(actual, selected["layout"])
            return "matches_verified_receipt"
        except (InstallationError, ManifestValidationError):
            pass
    return "conflict"


def inspect_recovery(receipt_path: str | Path, root: str | Path) -> dict[str, Any]:
    """Inspect one acquired transaction without changing files."""
    root_path = Path(root).expanduser().resolve(strict=False)
    lock = _lock_state(root_path / "Recovery" / "install.lock")
    try:
        selected = _preflight(receipt_path, root_path, allow_recovery=True)
        receipt = _read_installation_receipt(selected)
        components = _component_states(selected)
        environments = _environment_states(selected, receipt)
        manifest = _manifest_state(selected, receipt)
    except (InstallationError, OSError, ValueError) as exc:
        return {
            "schema_version": "vestigia.recovery-report.v0.1",
            "status": "blocked",
            "transaction_id": None,
            "lock": lock,
            "installation_receipt": None,
            "components": [],
            "environments": [],
            "manifest": "unknown",
            "actions": ["inspect"],
            "blockers": [str(exc)],
        }

    if receipt is None:
        blockers = []
        if manifest != "absent" or any(item["state"] != "absent" for item in components + environments):
            status = "blocked"
            blockers.append("managed installation paths exist without an installation receipt; preserve them for manual review")
        else:
            status = "ready_to_apply"
    elif receipt.get("status") == "verified" and manifest in {"matches_candidate", "matches_verified_receipt"}:
        status = "verified"
        blockers = []
    elif manifest == "matches_candidate":
        blockers = []
        if receipt.get("status") not in {"installing", "failed"}:
            blockers.append("installation receipt is not in a finalizable state")
        if any(item["state"] != "complete" for item in components):
            blockers.append("a managed component changed after verification")
        if any(item["state"] not in {"usable", "verified"} for item in environments):
            blockers.append("an installation environment is missing, changed, or unsafe")
        status = "finalizable" if not blockers else "blocked"
    elif receipt.get("status") == "rolled_back":
        status = "rolled_back"
        blockers = []
    else:
        blockers = []
        if manifest not in {"absent", "matches_candidate"}:
            blockers.append("installation manifest is changed or not proven to belong to this transaction")
        if any(item["state"] == "modified_or_unsafe" for item in components):
            blockers.append("a managed component contains changed or unsafe files")
        if any(item["state"] == "unowned" for item in environments):
            blockers.append("an environment exists without a transaction ownership record")
        if any(item["state"] == "unsafe" for item in environments):
            blockers.append("an installation environment contains an unsafe link, reparse point, mount, or unreadable path")
        if any(item["state"] == "incomplete" for item in environments):
            blockers.append("an installation environment is incomplete; it can be rolled back when ownership checks pass")
        if receipt and receipt.get("status") not in {"installing", "failed", "rolling_back"}:
            blockers.append("installation receipt status is not recoverable")
        status = "resumable" if not blockers and all(
            item["state"] in {"absent", "complete"} for item in components
        ) and all(item["state"] in {"absent", "usable"} for item in environments) else "blocked"
        if receipt and receipt.get("status") == "rolling_back":
            status = "rollback_in_progress"

    if lock["state"] == "stale" and lock.get("transaction_id") == selected["receipt"]["transaction_id"]:
        actions = ["unlock", "inspect"]
    elif lock["state"] != "absent":
        actions = ["inspect"]
    elif status == "ready_to_apply":
        actions = ["apply", "inspect"]
    elif status == "finalizable":
        actions = ["finalize", "rollback", "inspect"]
    elif status in {"resumable", "rollback_in_progress"}:
        actions = ["resume", "rollback", "inspect"] if status == "resumable" else ["rollback", "inspect"]
    else:
        actions = ["inspect"]

    rollback_safe = (
        receipt is not None
        and receipt.get("status") in {"installing", "failed", "rolling_back"}
        and manifest in {"absent", "matches_candidate"}
        and all(item["state"] in {"absent", "complete", "partial_owned"} for item in components)
        and all(item["state"] in {"absent", "usable", "incomplete"} for item in environments)
    )
    if lock["state"] == "absent" and rollback_safe and "rollback" not in actions:
        actions.insert(0, "rollback")
    return {
        "schema_version": "vestigia.recovery-report.v0.1",
        "status": status,
        "transaction_id": selected["receipt"]["transaction_id"],
        "lock": lock,
        "installation_receipt": str(_installation_receipt_path(selected)) if receipt else None,
        "components": components,
        "environments": environments,
        "manifest": manifest,
        "actions": actions,
        "blockers": blockers,
    }


def finalize_installation(receipt_path: str | Path, root: str | Path) -> dict[str, Any]:
    selected = _preflight(receipt_path, root, allow_recovery=True)
    lock_path = selected["root"] / "Recovery" / "install.lock"
    if _lock_state(lock_path)["state"] != "absent":
        raise InstallationError("an installation lock exists; inspect or unlock it before finalizing")
    lock_path, token = _claim_lock(
        selected["root"], selected["receipt"]["transaction_id"]
    )
    try:
        receipt = _read_installation_receipt(selected)
        if receipt is None:
            raise InstallationError("this acquisition has no installation receipt to finalize")
        if receipt.get("status") == "verified":
            report = inspect_recovery(receipt_path, root)
            if report["status"] == "verified":
                return receipt
            raise InstallationError("verified receipt no longer matches the installation state")
        if any(item["state"] != "complete" for item in _component_states(selected)):
            raise InstallationError("a managed component changed after verification; finalization is unsafe")
        if any(item["state"] not in {"usable", "verified"} for item in _environment_states(selected, receipt)):
            raise InstallationError("an installation environment is missing, changed, or unsafe")
        return _finalize_receipt_from_candidate(selected, receipt, _installation_receipt_path(selected))
    finally:
        _release_lock(lock_path, token)


def _rollback_plan(
    selected: dict[str, Any], receipt: dict[str, Any]
) -> tuple[Path | None, list[Path], list[Path]]:
    """Preflight every transaction-owned deletion before changing rollback state."""
    manifest = _check_managed_path(selected["layout"], MANIFEST_RELATIVE_PATH, final_kind="file")
    manifest_to_remove = None
    if manifest.exists():
        if _manifest_state(selected, receipt) != "matches_candidate":
            raise InstallationError("manifest is not proven to belong to this transaction; preserving it")
        manifest_to_remove = manifest

    environment_paths = []
    intents = {
        item.get("id"): item
        for item in receipt.get("environment_intents", [])
        if isinstance(item, dict)
    }
    for environment in selected["suite"]["environments"]:
        path = _check_managed_path(selected["layout"], environment["path"], final_kind="directory")
        if not path.exists():
            continue
        intent = intents.get(environment["id"])
        if not intent or intent.get("observed_absent") is not True or intent.get("path") != str(path):
            raise InstallationError(f"environment {environment['id']} is not proven transaction-owned; preserving it")
        try:
            _assert_removable_tree(path)
        except InstallationError as exc:
            raise InstallationError(f"environment {environment['id']} is unsafe; preserving it") from exc
        environment_paths.append(path)

    component_paths = []
    for component in selected["suite"]["components"]:
        path = _check_managed_path(selected["layout"], component["install_path"], final_kind="directory")
        if not path.exists():
            continue
        source = selected["transaction_root"] / "staged" / Path(*component["install_path"].split("/"))
        if not _matching_tree_subset(source, path):
            raise InstallationError(f"component {component['id']} has changed or unsafe files; preserving it")
        try:
            _assert_removable_tree(path)
        except InstallationError as exc:
            raise InstallationError(f"component {component['id']} contains an unsafe path; preserving it") from exc
        component_paths.append(path)
    return manifest_to_remove, environment_paths, component_paths


def rollback_installation(receipt_path: str | Path, root: str | Path) -> dict[str, Any]:
    selected = _preflight(receipt_path, root, allow_recovery=True)
    lock_path = selected["root"] / "Recovery" / "install.lock"
    if _lock_state(lock_path)["state"] != "absent":
        raise InstallationError("an installation lock exists; inspect or unlock it before rollback")
    installation_receipt_path = _installation_receipt_path(selected)
    receipt = _read_installation_receipt(selected)
    if receipt is None or receipt.get("status") not in {"installing", "failed", "rolling_back"}:
        raise InstallationError("rollback is limited to incomplete installations with a matching transaction receipt")
    lock_path, token = _claim_lock(selected["root"], selected["receipt"]["transaction_id"])
    try:
        manifest, environments, components = _rollback_plan(selected, receipt)
        receipt["status"] = "rolling_back"
        receipt["completed_at"] = None
        _atomic_json(installation_receipt_path, receipt)
        if manifest is not None:
            manifest.unlink()
        for path in environments:
            _safe_remove_tree(path)
        for path in components:
            _safe_remove_tree(path)

        for relative in reversed(MANAGED_DIRECTORIES):
            if relative == "Recovery":
                continue
            path = _check_managed_path(selected["layout"], relative, final_kind="directory")
            try:
                path.rmdir()
            except OSError:
                pass
        receipt["status"] = "rolled_back"
        receipt["completed_at"] = _now()
        receipt["current_step"] = "rolled-back"
        receipt["manifest_written"] = False
        receipt.pop("manifest_sha256", None)
        _atomic_json(installation_receipt_path, receipt)
        return receipt
    finally:
        _release_lock(lock_path, token)


def remove_stale_lock(receipt_path: str | Path, root: str | Path) -> dict[str, Any]:
    selected = _preflight(receipt_path, root, allow_recovery=True)
    lock_path = selected["root"] / "Recovery" / "install.lock"
    try:
        before = lock_path.read_bytes()
    except OSError as exc:
        raise InstallationError("installation lock is missing or unreadable") from exc
    state = _lock_state(lock_path)
    if state.get("state") != "stale":
        raise InstallationError(f"installation lock is {state.get('state')}; only a verified stale lock can be removed")
    if state.get("transaction_id") != selected["receipt"]["transaction_id"]:
        raise InstallationError("stale lock belongs to a different transaction")
    if _lock_state(lock_path).get("state") != "stale" or lock_path.read_bytes() != before:
        raise InstallationError("installation lock changed during stale-owner verification")
    lock_path.unlink()
    return {"status": "stale_lock_removed", "transaction_id": selected["receipt"]["transaction_id"]}


def perform_recovery(action: str, receipt_path: str | Path, root: str | Path) -> dict[str, Any]:
    if action == "inspect":
        return inspect_recovery(receipt_path, root)
    if action == "resume":
        return apply_acquisition(receipt_path, root, resume=True)
    if action == "finalize":
        return finalize_installation(receipt_path, root)
    if action == "rollback":
        return rollback_installation(receipt_path, root)
    if action == "unlock":
        return remove_stale_lock(receipt_path, root)
    raise InstallationError(f"unsupported recovery action: {action}")
