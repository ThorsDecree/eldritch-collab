"""Process-local aggregates from MCP middleware. No request bodies are retained."""
from __future__ import annotations

import json
import threading
import time
from collections import Counter, deque
from datetime import UTC, datetime
from pathlib import PurePosixPath
from typing import Any

from .policy import DEFAULT_CAPABILITIES

_TOOLS = frozenset(capability.name for capability in DEFAULT_CAPABILITIES)
_FILE_READS = frozenset({
    "archive.read_text", "archive.read_bytes", "archive.read_media",
    "mount.read_text", "mount.read_media",
})
_SEARCHES = frozenset({"archive.search_text", "mount.search_text"})
_MAX_FOLDERS = 512
_WINDOW_MINUTES = 60


def _json_size(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def _retrieval_folders(tool: str, result: dict[str, Any]) -> tuple[set[tuple[str, str]], int, int]:
    """Attribute a page to each distinct parent folder represented in its results."""
    payload = result.get("structuredContent")
    if not isinstance(payload, dict) and tool.endswith(".read_media"):
        content = result.get("content") or []
        if content and content[0].get("type") == "text":
            metadata = content[0].get("text", "")
            if len(metadata) <= 4096:
                payload = json.loads(metadata)
    if not isinstance(payload, dict):
        return set(), 0, 0
    if tool.startswith("archive."):
        scope = payload.get("source")
        if scope not in ("live", "snapshot"):
            return set(), 0, 0
        source = f"Archive · {scope}"
    else:
        scope = payload.get("mount_id")
        if not isinstance(scope, str) or len(scope) > 128:
            return set(), 0, 0
        source = f"Mount · {scope}"
    hits = payload.get("hits", []) if tool in _SEARCHES else []
    paths = [hit.get("path") for hit in hits] if tool in _SEARCHES else [payload.get("path")]
    folders = {
        (source, str(PurePosixPath(path).parent))
        for path in paths
        if isinstance(path, str) and path
    }
    return folders, len(hits), int(payload.get("scanned_files", 0))


class DashboardMetrics:
    def __init__(self, deployment_id: str) -> None:
        self.deployment_id = deployment_id
        self.started_at = datetime.now(UTC).isoformat()
        self._lock = threading.Lock()
        self._totals: Counter[str] = Counter()
        self._tools: dict[str, Counter[str]] = {}
        self._folders: Counter[tuple[str, str]] = Counter()
        self._minutes: deque[tuple[int, Counter[str]]] = deque(maxlen=_WINDOW_MINUTES)

    async def observe(self, context: Any, call_next: Any) -> Any:
        """Observe handled MCP messages and preserve the original result or error."""
        result = None
        failed = True
        start = time.monotonic()
        try:
            result = await call_next(context)
            failed = False
            return result
        finally:
            try:
                self._record(context, result, failed, time.monotonic() - start)
            except Exception:
                # Measurements must not affect the MCP response. Avoid logging payloads.
                with self._lock:
                    self._totals["measurement_errors"] += 1

    def _record(self, context: Any, result: Any, failed: bool, elapsed: float) -> None:
        params = dict(context.params or {})
        inbound = {"jsonrpc": "2.0", "method": context.method, "params": params}
        request_id = context.request_id
        if request_id is not None:
            inbound["id"] = request_id
        received = _json_size(inbound)
        if hasattr(result, "model_dump"):
            result = result.model_dump(mode="json", by_alias=True, exclude_none=True)
        reply = result if isinstance(result, dict) else {}
        sent = (
            _json_size({"jsonrpc": "2.0", "id": request_id, "result": reply})
            if request_id is not None and not failed else 0
        )
        is_tool = context.method == "tools/call"
        raw_name = params.get("name")
        tool = raw_name if isinstance(raw_name, str) and raw_name in _TOOLS else "Other"
        tool_failed = failed or reply.get("isError") is True
        read = is_tool and not tool_failed and tool in _FILE_READS
        search = is_tool and not tool_failed and tool in _SEARCHES
        folders, hits, scanned = _retrieval_folders(tool, reply) if read or search else (set(), 0, 0)
        with self._lock:
            update = {
                "messages": 1,
                "received_bytes": received,
                "sent_bytes": sent,
                "tool_calls": int(is_tool),
                "tool_errors": int(is_tool and tool_failed),
                "file_reads": int(read),
                "searches": int(search),
                "search_hits": hits,
                "search_files_scanned": scanned,
            }
            self._totals.update(update)
            minute = int(time.monotonic() // 60)
            if not self._minutes or self._minutes[-1][0] != minute:
                self._minutes.append((minute, Counter()))
            self._minutes[-1][1].update(update)
            if is_tool:
                counters = self._tools.setdefault(tool, Counter())
                counters.update(calls=1, errors=int(tool_failed), elapsed_ms=round(elapsed * 1000))
            for folder in sorted(folders):
                if len(folder[1]) > 512 or (folder not in self._folders and len(self._folders) >= _MAX_FOLDERS):
                    self._totals["untracked_folder_hits"] += 1
                else:
                    self._folders[folder] += 1

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            current = int(time.monotonic() // 60)
            buckets = dict(self._minutes)
            return {
                "deployment_id": self.deployment_id,
                "started_at": self.started_at,
                "totals": dict(self._totals),
                "minutes": [
                    {"minutes_ago": age, **buckets.get(current - age, {})}
                    for age in reversed(range(_WINDOW_MINUTES))
                ],
                "tools": [
                    {"name": name, "calls": counts["calls"], "errors": counts["errors"],
                     "mean_ms": round(counts["elapsed_ms"] / counts["calls"], 1)}
                    for name, counts in sorted(self._tools.items(), key=lambda item: (-item[1]["calls"], item[0]))
                ],
                "folders": [
                    {"source": source, "folder": folder, "hits": hits}
                    for (source, folder), hits in self._folders.most_common(30)
                ],
            }
