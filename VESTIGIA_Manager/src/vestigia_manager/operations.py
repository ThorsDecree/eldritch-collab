from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import threading
from pathlib import Path
from typing import Any

from .acquisition import AcquisitionError, _load_plan_and_suite, acquire_plan
from .installation import _check_managed_path, _is_reparse_info, _json_file, apply_acquisition, preview_install
from .layout import MANIFEST_RELATIVE_PATH, ManagedLayout
from .manifest import validate_manifest_file
from .planning import build_install_plan
from .recovery import inspect_recovery, perform_recovery


_OPERATION_ID = re.compile(r"^[A-Za-z0-9_-]{16,128}$")
_TRANSACTION_ID = re.compile(r"^txn-[0-9]{8}T[0-9]{6}Z-[a-f0-9]{8}$")
_RECEIPT_LIMIT_BYTES = 4 * 1024 * 1024
_DISCOVERY_LIMIT = 64
_RECOVERY_ACTIONS = {"apply", "resume", "finalize", "rollback", "unlock"}


class OperationError(ValueError):
    """A confirmed local Manager operation could not be accepted safely."""

    def __init__(self, code: str, message: str, *, status: int = 400):
        super().__init__(message)
        self.code = code
        self.status = status


def _canonical_digest(value: Any) -> str:
    payload = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _root_key(root: str | Path) -> str:
    return os.path.normcase(str(Path(root).expanduser().resolve(strict=False)))


def _read_receipt(path: Path | None) -> dict[str, Any] | None:
    if path is None:
        return None
    try:
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_size > _RECEIPT_LIMIT_BYTES:
            return None
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError, RecursionError):
        return None
    return value if isinstance(value, dict) else None


def _acquisition_failure_message(receipt_path: Path | None) -> str:
    """Return bounded operator guidance without exposing raw receipt diagnostics."""
    receipt = _read_receipt(receipt_path)
    errors = receipt.get("errors") if isinstance(receipt, dict) else None
    messages = [
        item.get("message", "").casefold()
        for item in errors
        if isinstance(item, dict) and isinstance(item.get("message"), str)
    ] if isinstance(errors, list) else []
    if any(any(term in message for term in ("network", "download", "connection", "timeout")) for message in messages):
        return (
            "The pinned source could not be downloaded. Check your network connection and source availability, "
            "then review the saved transaction before choosing another action."
        )
    return "Source acquisition stopped before verification. Review the saved transaction before choosing another action."


def _safe_status(value: Any) -> str:
    allowed = {"acquiring", "installing", "verified", "failed", "running", "passed", "unknown"}
    return value if isinstance(value, str) and value in allowed else "unknown"


def _safe_id(value: Any, fallback: str) -> str:
    return value if isinstance(value, str) and re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,62}", value) else fallback


def _safe_recovery_report(report: dict[str, Any], transaction_id: str) -> dict[str, Any]:
    states = {"absent", "complete", "partial_owned", "modified_or_unsafe", "unowned", "unsafe", "incomplete", "usable", "verified"}
    lock = report.get("lock") if isinstance(report.get("lock"), dict) else {}
    lock_state = lock.get("state") if isinstance(lock.get("state"), str) and lock.get("state") in {"absent", "active", "stale", "indeterminate"} else "indeterminate"
    status = report.get("status") if isinstance(report.get("status"), str) and report.get("status") in {
        "blocked", "ready_to_apply", "verified", "finalizable", "resumable", "rolled_back", "rollback_in_progress"
    } else "blocked"

    def rows(key: str) -> list[dict[str, str]]:
        values = report.get(key)
        if not isinstance(values, list):
            return []
        projected = []
        for item in values[:32]:
            if not isinstance(item, dict):
                continue
            item_id = _safe_id(item.get("id"), "item")
            state = item.get("state") if isinstance(item.get("state"), str) and item.get("state") in states else "unknown"
            projected.append({"id": item_id, "state": state})
        return projected

    actions = report.get("actions")
    safe_actions = [item for item in actions[:5] if isinstance(item, str) and item in _RECOVERY_ACTIONS] if isinstance(actions, list) else []
    manifest = report.get("manifest") if isinstance(report.get("manifest"), str) and report.get("manifest") in {"absent", "matches_candidate", "matches_verified_receipt", "conflict", "unknown"} else "unknown"
    return {
        "transaction_id": transaction_id,
        "status": status,
        "lock_state": lock_state,
        "components": rows("components"),
        "environments": rows("environments"),
        "manifest": manifest,
        "actions": safe_actions,
        "manual_review": status == "blocked" and not safe_actions,
        "blocker_count": min(len(report.get("blockers", [])) if isinstance(report.get("blockers"), list) else 0, 32),
    }


def _completion_summary(root: Path, receipt_path: Path, report: dict[str, Any]) -> dict[str, Any] | None:
    if report.get("status") != "verified":
        return None
    layout = ManagedLayout(root)
    try:
        manifest_path = _check_managed_path(layout, MANIFEST_RELATIVE_PATH, final_kind="file")
        validation = validate_manifest_file(manifest_path, root)
        manifest = _json_file(manifest_path, "installation manifest")
    except (OSError, ValueError, TypeError, RecursionError):
        return None
    components = manifest.get("components")
    environments = manifest.get("environments")
    if not isinstance(components, list) or not isinstance(environments, list):
        return None
    safe_components = []
    for item in components[:32]:
        if not isinstance(item, dict):
            continue
        component_id = _safe_id(item.get("id"), "component")
        version = item.get("version")
        install_path_ref = item.get("install_path")
        install_path = (
            install_path_ref.get("path")
            if isinstance(install_path_ref, dict) and install_path_ref.get("kind") == "managed"
            else None
        )
        kind = item.get("kind")
        if not all(isinstance(value, str) and value and len(value) <= 256 for value in (version, install_path, kind)):
            continue
        safe_components.append({"id": component_id, "kind": kind, "version": version, "path": install_path})
    safe_environments = []
    for item in environments[:32]:
        if not isinstance(item, dict):
            continue
        env_id = item.get("id")
        path_ref = item.get("path")
        path = (
            path_ref.get("path")
            if isinstance(path_ref, dict) and path_ref.get("kind") == "managed"
            else None
        )
        if isinstance(env_id, str) and isinstance(path, str) and path and len(path) <= 256:
            safe_environments.append({"id": _safe_id(env_id, "environment"), "path": path})
    installation_receipt = receipt_path.parent / "installation-receipt.json"
    return {
        "verified": True,
        "manifest_path": str(manifest_path),
        "acquisition_receipt": str(receipt_path),
        "installation_receipt": str(installation_receipt),
        "release_channel": manifest.get("release_channel") if isinstance(manifest.get("release_channel"), str) and manifest.get("release_channel") in {"stable", "preview", "development"} else "unknown",
        "components": safe_components,
        "environments": safe_environments,
        "configured_sections": validation.get("counts", {}),
        "software_only": validation.get("state") == "software-only",
        "next_steps": ["Create or import a resident Home", "Choose provider settings", "Set up credentials", "Review and start resident services"],
    }


def _receipt_progress(receipt: dict[str, Any] | None) -> dict[str, Any] | None:
    if receipt is None:
        return None
    sources = receipt.get("sources")
    components = receipt.get("components")
    safe_sources = [
        {"kind": item.get("kind") if isinstance(item.get("kind"), str) and item.get("kind") in {"git-commit", "release"} else "source",
         "status": _safe_status(item.get("status"))}
        for item in sources if isinstance(item, dict)
    ] if isinstance(sources, list) else []
    safe_components = [
        {"id": _safe_id(item.get("id"), "component"), "status": _safe_status(item.get("status"))}
        for item in components if isinstance(item, dict)
    ] if isinstance(components, list) else []
    steps = receipt.get("steps")
    safe_steps = [
        {"id": _safe_id(item.get("id"), "step"), "status": _safe_status(item.get("status"))}
        for item in steps if isinstance(item, dict)
    ] if isinstance(steps, list) else []
    return {
        "status": _safe_status(receipt.get("status")),
        "sources": safe_sources,
        "components": safe_components,
        "steps": safe_steps,
        "current_step": _safe_id(receipt.get("current_step"), "") or None,
        "manifest_written": receipt.get("manifest_written") is True,
    }


def _plan_root(plan: dict[str, Any]) -> Path:
    root_data = plan.get("root")
    raw = root_data.get("resolved_path") if isinstance(root_data, dict) else None
    if not isinstance(raw, str) or not raw or len(raw) > 4096:
        raise OperationError("invalid_plan", "The reviewed plan does not contain a usable destination.")
    root = Path(raw).expanduser()
    if not root.is_absolute():
        raise OperationError("invalid_plan", "Choose an absolute installation destination and run preflight again.")
    return root


def _validate_current_plan(plan: dict[str, Any]) -> tuple[Path, str]:
    if plan.get("schema_version") != "vestigia.install-plan.v0.1":
        raise OperationError("invalid_plan", "Run preflight again to create a supported plan.")
    if plan.get("writes_files") is not False or plan.get("executable") is not False:
        raise OperationError("invalid_plan", "Run preflight again to create a read-only plan.")
    root = _plan_root(plan)
    reviewed_root = plan.get("root")
    reviewed_host = plan.get("host")
    reviewed_python = reviewed_host.get("python") if isinstance(reviewed_host, dict) else None
    if not isinstance(reviewed_root, dict) or not isinstance(reviewed_host, dict) or not isinstance(reviewed_python, dict):
        raise OperationError("invalid_plan", "Run preflight again to review the destination and host.")
    selected = plan.get("candidate_sources")
    suite_id = selected.get("suite_id") if isinstance(selected, dict) else None
    if not isinstance(suite_id, str) or not suite_id:
        raise OperationError("invalid_plan", "Choose a bundled suite and run preflight again.")
    disk = plan.get("disk")
    minimum = disk.get("minimum_free_bytes") if isinstance(disk, dict) else None
    try:
        current = build_install_plan(root, suite_id=suite_id, minimum_free_bytes=minimum)
        if (
            current.get("readiness") != "ready_for_2a3_execution"
            or current.get("blocking_checks")
            or current.get("root", {}).get("resolved_path") != plan.get("root", {}).get("resolved_path")
            or current.get("root", {}).get("status") != plan.get("root", {}).get("status")
            or current.get("host", {}).get("system") != plan.get("host", {}).get("system")
            or current.get("host", {}).get("python", {}).get("version") != plan.get("host", {}).get("python", {}).get("version")
            or current.get("candidate_sources") != selected
        ):
            raise OperationError(
                "stale_plan",
                "The destination, host, or selected catalog pin changed. Review a fresh preflight before continuing.",
                status=409,
            )
        _load_plan_and_suite(plan, root.resolve(strict=False))
    except OperationError:
        raise
    except (OSError, ValueError, RuntimeError, TypeError, KeyError, AttributeError) as exc:
        del exc
        raise OperationError(
            "stale_plan",
            "The reviewed plan is no longer ready. Run preflight again and review the updated findings.",
            status=409,
        ) from None
    return root, suite_id


class OperationRegistry:
    """In-process idempotency and receipt projection for the local guided UI."""

    def __init__(self):
        self._lock = threading.RLock()
        self._operations: dict[str, dict[str, Any]] = {}
        self._root_owners: dict[str, str] = {}

    def start_acquisition(self, operation_id: str, plan: dict[str, Any]) -> dict[str, Any]:
        self._validate_operation_id(operation_id)
        if not isinstance(plan, dict):
            raise OperationError("invalid_plan", "Run preflight again before acquiring sources.")
        try:
            plan_copy = json.loads(json.dumps(plan, ensure_ascii=False, allow_nan=False))
        except (TypeError, ValueError, RecursionError) as exc:
            del exc
            raise OperationError("invalid_plan", "The reviewed plan could not be read. Run preflight again.") from None
        fingerprint = _canonical_digest(plan_copy)
        with self._lock:
            existing = self._operations.get(operation_id)
            if existing is not None:
                if existing["plan_digest"] != fingerprint:
                    raise OperationError("operation_conflict", "This operation ID already belongs to a different reviewed plan.", status=409)
                return self._snapshot_locked(existing)
        root, _suite_id = _validate_current_plan(plan_copy)
        root_key = _root_key(root)
        with self._lock:
            existing = self._operations.get(operation_id)
            if existing is not None:
                if existing["plan_digest"] != fingerprint:
                    raise OperationError("operation_conflict", "This operation ID already belongs to a different reviewed plan.", status=409)
                return self._snapshot_locked(existing)
            owner = self._root_owners.get(root_key)
            if owner is not None and owner != operation_id:
                raise OperationError("destination_busy", "This destination already has a guided transaction. Review that transaction before starting another.", status=409)
            operation = {
                "operation_id": operation_id,
                "plan": plan_copy,
                "plan_digest": fingerprint,
                "root": str(root),
                "root_key": root_key,
                "phase": "acquiring",
                "message": "Acquiring and verifying the pinned sources.",
                "receipt_path": None,
                "transaction_id": None,
                "preview": None,
                "preview_digest": None,
                "error_code": None,
                "install_requested_digest": None,
                "install_started": False,
            }
            self._operations[operation_id] = operation
            self._root_owners[root_key] = operation_id
            thread = threading.Thread(
                target=self._acquire_worker,
                args=(operation_id,),
                name="vestigia-manager-acquire",
                daemon=True,
            )
            operation["thread"] = thread
            thread.start()
            return self._snapshot_locked(operation)

    def start_install(self, operation_id: str, preview_digest: str) -> dict[str, Any]:
        self._validate_operation_id(operation_id)
        if not isinstance(preview_digest, str) or not re.fullmatch(r"[0-9a-f]{64}", preview_digest):
            raise OperationError("invalid_preview", "Review the current install preview and confirm it again.")
        with self._lock:
            operation = self._operations.get(operation_id)
            if operation is None:
                raise OperationError("operation_not_found", "This operation is no longer available in this Manager session.", status=404)
            if operation["install_started"]:
                if operation["install_requested_digest"] != preview_digest:
                    raise OperationError("operation_conflict", "This operation already has a different install confirmation.", status=409)
                return self._snapshot_locked(operation)
            if operation["phase"] != "awaiting_install":
                raise OperationError("install_not_ready", "Installation is not ready for confirmation. Review the transaction status.", status=409)
            if operation["preview_digest"] != preview_digest:
                raise OperationError("preview_changed", "The install preview changed. Review the updated preview before confirming.", status=409)
            operation["install_started"] = True
            operation["install_requested_digest"] = preview_digest
            operation["phase"] = "installing"
            operation["message"] = "Checking the reviewed install preview before applying it."
            thread = threading.Thread(
                target=self._install_worker,
                args=(operation_id,),
                name="vestigia-manager-install",
                daemon=True,
            )
            operation["thread"] = thread
            thread.start()
            return self._snapshot_locked(operation)

    def discover_root(self, root: str | Path) -> dict[str, Any]:
        """Read only the selected root's bounded transaction workspace."""
        if not isinstance(root, (str, Path)) or not str(root).strip() or len(str(root)) > 4096:
            raise OperationError("invalid_root", "Enter one full destination path to check for an existing transaction.")
        selected = Path(root).expanduser()
        if not selected.is_absolute():
            raise OperationError("invalid_root", "Choose an absolute destination path.")
        selected = selected.absolute()
        try:
            info = selected.lstat()
        except FileNotFoundError:
            return {"schema_version": "vestigia.manager-recovery-discovery.v0.1", "root": str(selected), "state": "fresh", "transactions": [], "truncated": False}
        except OSError:
            return {"schema_version": "vestigia.manager-recovery-discovery.v0.1", "root": str(selected), "state": "manual_review", "transactions": [], "truncated": False}
        if stat.S_ISLNK(info.st_mode) or _is_reparse_info(info) or not stat.S_ISDIR(info.st_mode):
            return {"schema_version": "vestigia.manager-recovery-discovery.v0.1", "root": str(selected), "state": "manual_review", "transactions": [], "truncated": False}
        try:
            names = []
            with os.scandir(selected) as entries:
                for entry in entries:
                    names.append(entry.name)
                    if len(names) > 256:
                        return {"schema_version": "vestigia.manager-recovery-discovery.v0.1", "root": str(selected), "state": "too_many_root_entries", "transactions": [], "truncated": True}
        except OSError:
            return {"schema_version": "vestigia.manager-recovery-discovery.v0.1", "root": str(selected), "state": "manual_review", "transactions": [], "truncated": False}
        if not names:
            return {"schema_version": "vestigia.manager-recovery-discovery.v0.1", "root": str(selected), "state": "fresh", "transactions": [], "truncated": False}

        recovery_dir = selected / "Recovery"
        try:
            recovery_info = recovery_dir.lstat()
        except FileNotFoundError:
            return {"schema_version": "vestigia.manager-recovery-discovery.v0.1", "root": str(selected), "state": "destination_conflict", "transactions": [], "truncated": False}
        except OSError:
            return {"schema_version": "vestigia.manager-recovery-discovery.v0.1", "root": str(selected), "state": "manual_review", "transactions": [], "truncated": False}
        if stat.S_ISLNK(recovery_info.st_mode) or _is_reparse_info(recovery_info) or not stat.S_ISDIR(recovery_info.st_mode):
            return {"schema_version": "vestigia.manager-recovery-discovery.v0.1", "root": str(selected), "state": "manual_review", "transactions": [], "truncated": False}
        transactions_dir = recovery_dir / "transactions"
        try:
            transactions_info = transactions_dir.lstat()
        except FileNotFoundError:
            state = "empty_transaction_workspace" if names == ["Recovery"] else "destination_conflict"
            return {"schema_version": "vestigia.manager-recovery-discovery.v0.1", "root": str(selected), "state": state, "transactions": [], "truncated": False}
        except OSError:
            return {"schema_version": "vestigia.manager-recovery-discovery.v0.1", "root": str(selected), "state": "manual_review", "transactions": [], "truncated": False}
        if stat.S_ISLNK(transactions_info.st_mode) or _is_reparse_info(transactions_info) or not stat.S_ISDIR(transactions_info.st_mode):
            return {"schema_version": "vestigia.manager-recovery-discovery.v0.1", "root": str(selected), "state": "manual_review", "transactions": [], "truncated": False}
        try:
            names = []
            with os.scandir(transactions_dir) as entries:
                for entry in entries:
                    names.append(entry.name)
                    if len(names) > _DISCOVERY_LIMIT:
                        return {"schema_version": "vestigia.manager-recovery-discovery.v0.1", "root": str(selected), "state": "too_many_transactions", "transactions": [], "truncated": True}
        except OSError:
            return {"schema_version": "vestigia.manager-recovery-discovery.v0.1", "root": str(selected), "state": "manual_review", "transactions": [], "truncated": False}
        if not names:
            return {"schema_version": "vestigia.manager-recovery-discovery.v0.1", "root": str(selected), "state": "empty_transaction_workspace", "transactions": [], "truncated": False}

        transactions = []
        for name in sorted(names):
            if not _TRANSACTION_ID.fullmatch(name):
                transactions.append({"transaction_id": None, "status": "blocked", "actions": [], "manual_review": True, "blocker_count": 1})
                continue
            transaction_dir = transactions_dir / name
            receipt_path = transaction_dir / "acquisition.json"
            try:
                transaction_info = transaction_dir.lstat()
                receipt_info = receipt_path.lstat()
                if (stat.S_ISLNK(transaction_info.st_mode) or _is_reparse_info(transaction_info) or not stat.S_ISDIR(transaction_info.st_mode)
                    or stat.S_ISLNK(receipt_info.st_mode) or _is_reparse_info(receipt_info) or not stat.S_ISREG(receipt_info.st_mode)
                    or receipt_info.st_size > _RECEIPT_LIMIT_BYTES):
                    raise OSError("unsafe transaction receipt")
                report = inspect_recovery(receipt_path, selected)
                summary = _safe_recovery_report(report, name)
                summary["receipt_path"] = str(receipt_path)
                completion = _completion_summary(selected, receipt_path, report)
                if completion is not None:
                    summary["completion"] = completion
                transactions.append(summary)
            except (OSError, ValueError, RuntimeError, TypeError):
                transactions.append({"transaction_id": name, "receipt_path": str(receipt_path), "status": "blocked", "actions": [], "manual_review": True, "blocker_count": 1})
        active = [item for item in transactions if item.get("status") not in {"rolled_back"}]
        if len(transactions) > 1:
            state = "multiple_transactions"
        elif transactions:
            state = "transaction_found"
        elif names:
            state = "manual_review"
        else:
            state = "fresh"
        return {
            "schema_version": "vestigia.manager-recovery-discovery.v0.1",
            "root": str(selected),
            "state": state,
            "transactions": transactions,
            "truncated": False,
            "active_transaction_count": len(active),
        }

    def preview_recovery(self, root: str | Path, transaction_id: str, action: str) -> dict[str, Any]:
        selected = self._recovery_root(root)
        if not isinstance(transaction_id, str) or not _TRANSACTION_ID.fullmatch(transaction_id):
            raise OperationError("invalid_transaction", "Choose one transaction from the Manager's inspection results.")
        if not isinstance(action, str) or action not in _RECOVERY_ACTIONS:
            raise OperationError("invalid_recovery_action", "Choose a recovery action shown by the current inspection.")
        receipt_path = selected / "Recovery" / "transactions" / transaction_id / "acquisition.json"
        report = inspect_recovery(receipt_path, selected)
        summary = _safe_recovery_report(report, transaction_id)
        if action not in summary["actions"]:
            raise OperationError("recovery_action_unavailable", "That action is not available for the current transaction state. Inspect it again.", status=409)
        install_preview = None
        if action == "apply":
            try:
                install_preview = preview_install(receipt_path, selected)
            except Exception:
                raise OperationError("install_preview_unavailable", "A fresh installation preview is unavailable. The transaction was left unchanged.", status=409) from None
        effects = {
            "apply": "Install the verified staged suite using the reviewed effects, then verify and commit the software-only manifest.",
            "resume": "Resume the interrupted installation from its verified transaction receipts. The Manager will check the state again before writing.",
            "finalize": "Revalidate the completed component and environment state, then commit the verified manifest.",
            "rollback": "Remove only incomplete outputs proven to belong to this transaction; preserve unproven or changed files.",
            "unlock": "Remove this transaction's verified stale lock. No installation will be resumed automatically.",
        }
        digest = _canonical_digest({"root": str(selected), "transaction_id": transaction_id, "action": action, "report": report, "install_preview": install_preview})
        return {
            "schema_version": "vestigia.manager-recovery-preview.v0.1",
            "root": str(selected),
            "transaction_id": transaction_id,
            "action": action,
            "status": summary["status"],
            "lock_state": summary["lock_state"],
            "components": summary["components"],
            "environments": summary["environments"],
            "manifest": summary["manifest"],
            "effects": effects[action],
            "install_preview": install_preview,
            "preview_digest": digest,
        }

    def start_recovery(self, operation_id: str, root: str | Path, transaction_id: str, action: str, preview_digest: str) -> dict[str, Any]:
        self._validate_operation_id(operation_id)
        if not isinstance(preview_digest, str) or not re.fullmatch(r"[0-9a-f]{64}", preview_digest):
            raise OperationError("invalid_preview", "Review the current recovery preview and confirm it again.")
        root_path = self._recovery_root(root)
        fingerprint = _canonical_digest({"root": str(root_path), "transaction_id": transaction_id, "action": action, "preview_digest": preview_digest})
        with self._lock:
            existing = self._operations.get(operation_id)
            if existing is not None:
                if existing.get("request_digest") != fingerprint:
                    raise OperationError("operation_conflict", "This operation ID already belongs to a different confirmed action.", status=409)
                return self._snapshot_locked(existing)
        preview = self.preview_recovery(root_path, transaction_id, action)
        if preview["preview_digest"] != preview_digest:
            raise OperationError("recovery_preview_changed", "The transaction changed after preview. Refresh its status and review it again.", status=409)
        with self._lock:
            existing = self._operations.get(operation_id)
            if existing is not None:
                if existing.get("request_digest") != fingerprint:
                    raise OperationError("operation_conflict", "This operation ID already belongs to a different confirmed action.", status=409)
                return self._snapshot_locked(existing)
            root_key = _root_key(root_path)
            owner = self._root_owners.get(root_key)
            if owner is not None:
                prior = self._operations.get(owner, {})
                if prior.get("phase") in {"acquiring", "awaiting_install", "installing", "recovering", "awaiting_recovery_confirmation"}:
                    raise OperationError("destination_busy", "Another guided action is still active for this destination. Wait for its receipt-backed status before continuing.", status=409)
            operation = {
                "kind": "recovery",
                "operation_id": operation_id,
                "request_digest": fingerprint,
                "root": str(root_path),
                "root_key": root_key,
                "transaction_id": transaction_id,
                "receipt_path": root_path / "Recovery" / "transactions" / transaction_id / "acquisition.json",
                "action": action,
                "phase": "recovering",
                "message": "Rechecking the transaction before applying the confirmed action.",
                "recovery_preview": preview,
                "recovery_digest": preview_digest,
                "error_code": None,
            }
            self._operations[operation_id] = operation
            self._root_owners[root_key] = operation_id
            thread = threading.Thread(target=self._recovery_worker, args=(operation_id,), name="vestigia-manager-recovery", daemon=True)
            operation["thread"] = thread
            thread.start()
            return self._snapshot_locked(operation)

    @staticmethod
    def _recovery_root(root: str | Path) -> Path:
        if not isinstance(root, (str, Path)) or not str(root).strip() or len(str(root)) > 4096:
            raise OperationError("invalid_root", "Enter one full destination path to inspect.")
        selected = Path(root).expanduser()
        if not selected.is_absolute():
            raise OperationError("invalid_root", "Choose an absolute destination path.")
        selected = selected.absolute()
        try:
            info = selected.lstat()
        except OSError as exc:
            raise OperationError("invalid_root", "The selected destination is unavailable for recovery inspection.") from exc
        if stat.S_ISLNK(info.st_mode) or _is_reparse_info(info) or not stat.S_ISDIR(info.st_mode):
            raise OperationError("invalid_root", "Recovery actions require a real destination directory without links or reparse points.")
        return selected

    def get(self, operation_id: str) -> dict[str, Any]:
        self._validate_operation_id(operation_id)
        with self._lock:
            operation = self._operations.get(operation_id)
            if operation is None:
                raise OperationError("operation_not_found", "This operation is no longer available in this Manager session.", status=404)
            return self._snapshot_locked(operation)

    @staticmethod
    def _validate_operation_id(operation_id: str) -> None:
        if not isinstance(operation_id, str) or not _OPERATION_ID.fullmatch(operation_id):
            raise OperationError("invalid_operation_id", "Start a fresh guided operation from the reviewed plan.")

    def _acquire_worker(self, operation_id: str) -> None:
        with self._lock:
            operation = self._operations[operation_id]
            plan, root = operation["plan"], operation["root"]

        def transaction_created(receipt_path: Path) -> None:
            with self._lock:
                current = self._operations[operation_id]
                current["receipt_path"] = receipt_path
                receipt = _read_receipt(receipt_path)
                if receipt:
                    current["transaction_id"] = receipt.get("transaction_id")

        try:
            receipt = acquire_plan(plan, root, on_transaction_created=transaction_created)
        except Exception:
            with self._lock:
                receipt_path = self._operations[operation_id].get("receipt_path")
            failure_message = _acquisition_failure_message(receipt_path if isinstance(receipt_path, Path) else None)
            with self._lock:
                operation = self._operations[operation_id]
                operation["phase"] = "acquisition_failed"
                operation["error_code"] = "acquisition_failed"
                operation["message"] = failure_message
            return

        transaction_path = receipt.get("transaction_path")
        receipt_path = Path(transaction_path) / "acquisition.json" if isinstance(transaction_path, str) else None
        with self._lock:
            operation = self._operations[operation_id]
            if receipt_path is not None:
                operation["receipt_path"] = receipt_path
            operation["transaction_id"] = receipt.get("transaction_id")
        if receipt.get("status") != "verified" or receipt_path is None:
            with self._lock:
                operation = self._operations[operation_id]
                operation["phase"] = "acquisition_failed"
                operation["error_code"] = "acquisition_failed"
                operation["message"] = "Source acquisition did not produce a verified receipt. Review the transaction before taking another action."
            return

        try:
            preview = preview_install(receipt_path, root)
        except Exception:
            with self._lock:
                operation = self._operations[operation_id]
                operation["phase"] = "install_preview_unavailable"
                operation["error_code"] = "install_preview_unavailable"
                operation["message"] = "Pinned sources are verified, but a fresh install preview could not be prepared. Review the transaction before continuing."
            return
        with self._lock:
            operation = self._operations[operation_id]
            operation["preview"] = preview
            operation["preview_digest"] = _canonical_digest(preview)
            operation["phase"] = "awaiting_install"
            operation["message"] = "Pinned sources are verified. Review the install effects and confirm separately."

    def _install_worker(self, operation_id: str) -> None:
        with self._lock:
            operation = self._operations[operation_id]
            receipt_path = operation["receipt_path"]
            root = operation["root"]
            expected_digest = operation["install_requested_digest"]
        if not isinstance(receipt_path, Path):
            self._set_failure(operation_id, "install_preview_unavailable", "The verified acquisition receipt is unavailable. Review the transaction before continuing.")
            return
        try:
            current_preview = preview_install(receipt_path, root)
            current_digest = _canonical_digest(current_preview)
            if current_digest != expected_digest:
                with self._lock:
                    operation = self._operations[operation_id]
                    operation["preview"] = current_preview
                    operation["preview_digest"] = current_digest
                    operation["install_started"] = False
                    operation["install_requested_digest"] = None
                    operation["phase"] = "awaiting_install"
                    operation["message"] = "The install preview changed. Review the updated effects and confirm again."
                return
            apply_acquisition(receipt_path, root)
            report = inspect_recovery(receipt_path, root)
            completion = _completion_summary(Path(root), receipt_path, report)
            with self._lock:
                operation = self._operations[operation_id]
                operation["phase"] = "complete"
                operation["message"] = "The software-only installation manifest was verified and committed."
                operation["completion"] = completion
        except Exception:
            self._set_failure(operation_id, "installation_failed", "Installation stopped. Review the transaction receipt before recovery.")

    def _recovery_worker(self, operation_id: str) -> None:
        with self._lock:
            operation = self._operations[operation_id]
            root = operation["root"]
            transaction_id = operation["transaction_id"]
            action = operation["action"]
            expected_digest = operation["recovery_digest"]
            receipt_path = operation["receipt_path"]
        try:
            current = self.preview_recovery(root, transaction_id, action)
            if current["preview_digest"] != expected_digest:
                with self._lock:
                    operation = self._operations[operation_id]
                    operation["phase"] = "awaiting_recovery_confirmation"
                    operation["message"] = "The transaction changed before the action started. Review this fresh preview and confirm again."
                    operation["recovery_preview"] = current
                    operation["recovery_digest"] = current["preview_digest"]
                return
            if action == "apply":
                apply_acquisition(receipt_path, root)
            else:
                perform_recovery(action, receipt_path, root)
            report = inspect_recovery(receipt_path, root)
            summary = _safe_recovery_report(report, transaction_id)
            completion = _completion_summary(Path(root), receipt_path, report)
            with self._lock:
                operation = self._operations[operation_id]
                operation["phase"] = "recovery_complete"
                operation["message"] = {
                    "apply": "The verified suite was installed and its software-only manifest was checked.",
                    "resume": "The explicit recovery action finished. No further action was started.",
                    "finalize": "The existing installation was revalidated and its manifest was finalized.",
                    "rollback": "The explicit rollback finished. No other destination files were removed.",
                    "unlock": "The verified stale lock was removed. Installation was not resumed.",
                }[action]
                operation["recovery_result"] = summary
                operation["completion"] = completion
        except Exception:
            with self._lock:
                operation = self._operations[operation_id]
                operation["phase"] = "recovery_failed"
                operation["error_code"] = "recovery_failed"
                operation["message"] = "The confirmed action could not finish. Transaction evidence was preserved; inspect its current state before deciding what to do next."

    def _set_failure(self, operation_id: str, code: str, message: str) -> None:
        with self._lock:
            operation = self._operations[operation_id]
            operation["phase"] = "installation_failed"
            operation["error_code"] = code
            operation["message"] = message

    def _snapshot_locked(self, operation: dict[str, Any]) -> dict[str, Any]:
        receipt_path = operation["receipt_path"]
        acquisition = _receipt_progress(_read_receipt(receipt_path) if isinstance(receipt_path, Path) else None)
        installation_path = receipt_path.parent / "installation-receipt.json" if isinstance(receipt_path, Path) else None
        installation = _receipt_progress(_read_receipt(installation_path))
        snapshot: dict[str, Any] = {
            "schema_version": "vestigia.manager-operation.v0.1",
            "operation_id": operation["operation_id"],
            "phase": operation["phase"],
            "message": operation["message"],
            "root": operation["root"],
            "transaction_id": operation["transaction_id"],
            "receipt_path": str(receipt_path) if isinstance(receipt_path, Path) else None,
            "acquisition": acquisition,
            "installation": installation,
            "error_code": operation["error_code"],
        }
        if operation.get("kind") == "recovery":
            snapshot["kind"] = "recovery"
            snapshot["action"] = operation["action"]
            snapshot["recovery_preview"] = json.loads(json.dumps(operation["recovery_preview"], ensure_ascii=False))
            snapshot["recovery_digest"] = operation["recovery_digest"]
            if operation.get("recovery_result") is not None:
                snapshot["recovery_result"] = json.loads(json.dumps(operation["recovery_result"], ensure_ascii=False))
        if operation.get("completion") is not None:
            snapshot["completion"] = json.loads(json.dumps(operation["completion"], ensure_ascii=False))
        if operation["phase"] in {"awaiting_install", "installing", "complete"} and operation["preview"] is not None:
            snapshot["preview"] = json.loads(json.dumps(operation["preview"], ensure_ascii=False))
            snapshot["preview_digest"] = operation["preview_digest"]
        return snapshot

