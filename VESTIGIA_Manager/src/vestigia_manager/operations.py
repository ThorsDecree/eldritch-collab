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
from .installation import apply_acquisition, preview_install
from .planning import build_install_plan


_OPERATION_ID = re.compile(r"^[A-Za-z0-9_-]{16,128}$")
_RECEIPT_LIMIT_BYTES = 4 * 1024 * 1024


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


def _safe_status(value: Any) -> str:
    allowed = {"acquiring", "installing", "verified", "failed", "running", "passed", "unknown"}
    return value if isinstance(value, str) and value in allowed else "unknown"


def _safe_id(value: Any, fallback: str) -> str:
    return value if isinstance(value, str) and re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,62}", value) else fallback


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
                operation = self._operations[operation_id]
                operation["phase"] = "acquisition_failed"
                operation["error_code"] = "acquisition_failed"
                operation["message"] = "Source acquisition stopped. Review the transaction receipt before taking another action."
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
            with self._lock:
                operation = self._operations[operation_id]
                operation["phase"] = "complete"
                operation["message"] = "The software-only installation manifest was verified and committed."
        except Exception:
            self._set_failure(operation_id, "installation_failed", "Installation stopped. Review the transaction receipt before recovery.")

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
        if operation["phase"] in {"awaiting_install", "installing", "complete"} and operation["preview"] is not None:
            snapshot["preview"] = json.loads(json.dumps(operation["preview"], ensure_ascii=False))
            snapshot["preview_digest"] = operation["preview_digest"]
        return snapshot

