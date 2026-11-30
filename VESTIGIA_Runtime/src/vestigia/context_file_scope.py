"""Opt-in checks for local files read by the context assembler.

This is an application boundary, not an operating-system sandbox. Startup,
database, external source, and later tool reads remain outside its scope.
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
import hashlib
import os
from pathlib import Path, PurePosixPath
import stat
from typing import Any, Iterator

from .utils import atomic_write_json, new_id, stable_json, utc_now_iso


class ContextFileScopeRefused(PermissionError):
    def __init__(self, reason: str, receipt_path: Path | None, receipt_data: dict[str, Any] | None = None) -> None:
        self.reason = reason
        self.receipt_path = receipt_path
        self.receipt_data = receipt_data or {}
        super().__init__("Local context file read refused; inspect the local context-read receipt")


class ContextFileScope:
    def __init__(self, home: Path, allowed: object) -> None:
        self.home = home.resolve()
        self.enabled = allowed is not None
        self.allowed: frozenset[str] = frozenset()
        if self.enabled:
            if not isinstance(allowed, list):
                raise ValueError("context.local_file_allowlist must be a list or null")
            for value in allowed:
                if (not isinstance(value, str) or not value or value in {".", ".."}
                        or "\\" in value or ":" in value
                        or any(ord(char) < 32 or ord(char) == 127 for char in value)
                        or PurePosixPath(value).is_absolute()
                        or PurePosixPath(value).as_posix() != value
                        or any(part in {".", ".."} or part.rstrip(" .") != part
                               for part in value.split("/"))):
                    raise ValueError("Local file approvals must be normalized relative file paths")
            self.allowed = frozenset(allowed)
        self.policy_sha256 = hashlib.sha256(stable_json(sorted(self.allowed)).encode()).hexdigest()
        self._active: ContextVar[Any] = ContextVar("context_file_scope", default=None)

    def _save(self) -> None:
        active = self._active.get()
        if active is None:
            raise ContextFileScopeRefused("no_active_scope", None)
        atomic_write_json(active[0], active[1])

    @contextmanager
    def session(self, turn_id: str) -> Iterator[Any]:
        if not self.enabled:
            yield
            return
        path = self.home / "traces" / "context-reads" / f"{new_id('reads')}.json"
        data = {"schema_version": 1, "turn_id": turn_id, "started_at": utc_now_iso(),
                "status": "started", "scope": "assembler_local_file_bytes_only",
                "policy_sha256": self.policy_sha256, "events": [], "prior_reads": "unknown"}
        token = self._active.set((path, data))
        try:
            self._save()
            try:
                yield path, data
            except BaseException as exc:
                data.update(status="refused" if isinstance(exc, ContextFileScopeRefused) else "uncertain",
                            ended_at=utc_now_iso(), error_type=type(exc).__name__)
                self._save()
                raise
            else:
                data.update(status="refused" if data.get("refusal_reason") else "completed",
                            ended_at=utc_now_iso())
                self._save()
                if data.get("refusal_reason"):
                    raise ContextFileScopeRefused(data["refusal_reason"], path, data)
        finally:
            self._active.reset(token)

    def _event(self, relative: str | None, status: str, **fields: Any) -> dict[str, Any]:
        active = self._active.get()
        if active is None:
            raise ContextFileScopeRefused("no_active_scope", None)
        event = {"sequence": len(active[1]["events"]) + 1, "path": relative,
                 "status": status, **fields}
        active[1]["events"].append(event)
        self._save()
        return event

    def _deny(self, relative: str | None, reason: str) -> None:
        active = self._active.get()
        if active is None:
            raise ContextFileScopeRefused("no_active_scope", None)
        active[1]["refusal_reason"] = reason
        self._event(relative, "refused", reason=reason)
        raise ContextFileScopeRefused(reason, active[0], active[1])

    def _inspect(self, path: Path) -> tuple[str, os.stat_result | None]:
        try:
            relative_path = path.relative_to(self.home)
            relative = relative_path.as_posix()
        except ValueError:
            self._deny(None, "outside_home")
        if any(part in {".", ".."} for part in relative_path.parts):
            self._deny(None, "outside_home")
        current = self.home
        result = None
        for part in relative_path.parts:
            current = current / part
            try:
                result = current.lstat()
            except FileNotFoundError:
                return relative, None
            except OSError:
                self._deny(relative, "metadata_unavailable")
            if stat.S_ISLNK(result.st_mode) or getattr(result, "st_file_attributes", 0) & 0x400:
                self._deny(relative, "link_or_reparse_point")
        if result is None:
            result = self.home.lstat()
        return relative, result

    def candidates(self, paths: list[Path]) -> Iterator[Path]:
        for path in paths:
            relative, info = self._inspect(path)
            if info is None:
                self._event(relative, "missing")
            elif stat.S_ISDIR(info.st_mode):
                def failed(_error: OSError) -> None:
                    self._deny(relative, "directory_unavailable")
                for root, directories, names in os.walk(path, followlinks=False, onerror=failed):
                    for name in sorted(directories):
                        self._inspect(Path(root) / name)
                    directories.sort()
                    for name in sorted(names):
                        if Path(name).match("*.md"):
                            yield Path(root) / name
            elif stat.S_ISREG(info.st_mode):
                yield path
            else:
                self._deny(relative, "not_regular_file")

    def read_bytes(self, path: Path) -> bytes:
        relative, info = self._inspect(path)
        if relative not in self.allowed:
            self._deny(relative, "path_not_approved")
        if info is None:
            self._deny(relative, "file_missing")
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            self._deny(relative, "not_single_link_regular_file")
        event = self._event(relative, "started")
        try:
            with path.open("rb") as handle:
                opened = os.fstat(handle.fileno())
                if (not stat.S_ISREG(opened.st_mode) or opened.st_nlink != 1
                        or (opened.st_dev, opened.st_ino) != (info.st_dev, info.st_ino)):
                    self._deny(relative, "file_changed_before_read")
                raw = handle.read()
        except ContextFileScopeRefused:
            raise
        except OSError:
            self._deny(relative, "read_failed")
        event.update(status="read", bytes=len(raw), read_sha256=hashlib.sha256(raw).hexdigest())
        self._save()
        return raw
