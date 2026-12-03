"""Host-local, deliberately scoped evidence for a scheduled Discord bell."""
from __future__ import annotations

import hashlib
import json
import os
import stat
from pathlib import Path

from .utils import atomic_write_json, utc_now_iso


def _snapshot(home: Path) -> dict[str, str]:
    """Hash workspace files; refuse links and non-regular files rather than omit them."""
    root = home / "workspace"
    if (not root.is_dir() or root.is_symlink()
            or getattr(root.lstat(), "st_file_attributes", 0) & 0x400):
        raise OSError("workspace is absent or is a link")
    found: dict[str, str] = {}
    def walk_error(error: OSError) -> None:
        raise error
    for directory, dirs, files in os.walk(root, followlinks=False, onerror=walk_error):
        for name in dirs + files:
            path = Path(directory) / name
            info = path.lstat()
            if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
                raise OSError("workspace contains a link or reparse point")
            if name in files:
                if not stat.S_ISREG(info.st_mode):
                    raise OSError("workspace contains a non-regular file")
                digest = hashlib.sha256()
                with path.open("rb") as stream:
                    for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                        digest.update(chunk)
                after = path.stat()
                if (info.st_size, info.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
                    raise OSError("workspace file changed during snapshot")
                found[path.relative_to(home).as_posix()] = digest.hexdigest()
    return found


class BellRunRecord:
    def __init__(self, home: Path, *, bell_id: str, firing_event_id: str, intended: str):
        self.home = Path(home)
        self.path = self.home / "traces" / "bell-records" / f"{firing_event_id}.json"
        self.data = {
            "schema_version": "vestigia.bell-run.v1",
            "bell_id": bell_id, "firing_event_id": firing_event_id,
            "started_at": utc_now_iso(), "status": "incomplete",
            "intended": intended, "inference_ran": None,
            "outcome": "Firing claimed; final outcome not yet recorded.",
            "files_changed": None,
            "files_changed_scope": "Before/after SHA-256 comparison of regular files under this Home's workspace/ only. Other Home files and external paths are excluded; concurrent changes cannot be attributed to an actor. Transient changes between snapshots may be missed.",
        }
        self.before = None
        self._write()
        try:
            self.before = _snapshot(self.home)
        except OSError as exc:
            self.data["snapshot_error"] = type(exc).__name__
            self._write()

    def _write(self) -> None:
        atomic_write_json(self.path, self.data)

    def inference_started(self) -> None:
        self.data["outcome"] = "Runtime turn entered; provider outcome not yet known."
        self._write()

    def finish(self, *, outcome: str, turn_id: str | None = None,
               pre_inference_failure: bool = False) -> None:
        self.data.update(outcome=outcome, turn_id=turn_id, ended_at=utc_now_iso())
        if pre_inference_failure:
            self.data.update(inference_ran=False, inference_reason="The runtime turn was not entered.")
        elif turn_id:
            calls = []
            for path in (self.home / "traces" / "provider-calls").glob("pcall_*.json"):
                if path.name.endswith(".request.json"):
                    continue
                try:
                    call = json.loads(path.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    # An unreadable receipt makes a negative assertion unsafe.
                    calls.append({"status": "unreadable"})
                    continue
                if call.get("turn_id") == turn_id:
                    calls.append(call)
            self.data["provider_calls"] = [{key: c.get(key) for key in ("call_id", "invocation", "status")} for c in calls]
            if any(c.get("status") == "completed" for c in calls):
                self.data["inference_ran"] = True
            elif calls:
                self.data["inference_ran"] = None
            else:
                self.data.update(inference_ran=False, inference_reason="No provider-call receipt was recorded for this completed runtime turn.")
        if self.before is not None:
            try:
                after = _snapshot(self.home)
                self.data["files_changed"] = sorted(k for k in self.before.keys() | after.keys() if self.before.get(k) != after.get(k))
                self.data["deleted_paths"] = sorted(self.before.keys() - after.keys())
                self.data["changed_file_sha256"] = {k: after[k] for k in self.data["files_changed"] if k in after}
            except OSError as exc:
                self.data["snapshot_error"] = type(exc).__name__
        if self.data["inference_ran"] is not None and self.data["files_changed"] is not None:
            self.data["status"] = "complete"
        self._write()
