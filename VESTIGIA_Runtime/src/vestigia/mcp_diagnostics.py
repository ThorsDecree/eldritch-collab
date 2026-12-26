from __future__ import annotations

import re
from dataclasses import dataclass
from threading import Lock
from typing import Any


MAX_EXCEPTION_DEPTH = 8
MAX_EXCEPTION_LEAVES = 8
MAX_EXCEPTION_NODES = 64
DEFAULT_STDERR_LIMIT = 8192
_MODULE_NAME = re.compile(r"No module named ['\"]([A-Za-z_][A-Za-z0-9_.]{0,127})['\"]")


class BoundedTextCapture:
    """Small stderr sink that retains only a bounded prefix for safe classification."""

    def __init__(self, limit: int = DEFAULT_STDERR_LIMIT) -> None:
        self.limit = max(0, int(limit))
        self._parts: list[str] = []
        self._stored = 0
        self._seen = 0
        self._lock = Lock()

    def write(self, value: str) -> int:
        text = value if isinstance(value, str) else str(value)
        with self._lock:
            self._seen += len(text)
            remaining = max(0, self.limit - self._stored)
            if remaining:
                fragment = text[:remaining]
                self._parts.append(fragment)
                self._stored += len(fragment)
        return len(text)

    def flush(self) -> None:
        return None

    @property
    def text(self) -> str:
        with self._lock:
            return "".join(self._parts)

    @property
    def characters_captured(self) -> int:
        with self._lock:
            return self._stored

    @property
    def truncated(self) -> bool:
        with self._lock:
            return self._seen > self._stored


@dataclass(frozen=True)
class McpFailureDiagnostic:
    code: str
    stage: str
    summary: str
    next_step: str
    exception_types: tuple[str, ...]
    exception_list_truncated: bool
    child_stderr_present: bool
    child_stderr_characters: int
    child_stderr_truncated: bool
    dependency_module: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "stage": self.stage,
            "summary": self.summary,
            "next_step": self.next_step,
            "exception_types": list(self.exception_types),
            "exception_list_truncated": self.exception_list_truncated,
            "child_stderr": {
                "present": self.child_stderr_present,
                "characters_captured": self.child_stderr_characters,
                "truncated": self.child_stderr_truncated,
            },
            "dependency_module": self.dependency_module,
        }

    def resident_message(self) -> str:
        return (
            f"VESTIGIA MCP {self.stage} failed [{self.code}]: "
            f"{self.summary} Next step: {self.next_step}"
        )


def _leaf_exceptions(error: BaseException) -> tuple[list[BaseException], bool]:
    pending: list[tuple[BaseException, int]] = [(error, 0)]
    leaves: list[BaseException] = []
    visited = 0
    truncated = False
    while pending:
        current, depth = pending.pop()
        visited += 1
        if visited > MAX_EXCEPTION_NODES:
            truncated = True
            break
        if isinstance(current, BaseExceptionGroup):
            if depth >= MAX_EXCEPTION_DEPTH:
                truncated = True
                continue
            children = current.exceptions
            if len(children) > MAX_EXCEPTION_LEAVES:
                truncated = True
            for child in reversed(children[:MAX_EXCEPTION_LEAVES]):
                pending.append((child, depth + 1))
            continue
        if len(leaves) >= MAX_EXCEPTION_LEAVES:
            truncated = True
            break
        leaves.append(current)
    return leaves, truncated


def _bounded_exception_text(error: BaseException) -> str:
    name = type(error).__name__
    if name == "MCPError":
        message = getattr(error, "message", None)
        return message[:512] if isinstance(message, str) else ""
    if name in {"ModuleNotFoundError", "ImportError"}:
        arguments = getattr(error, "args", ())
        if arguments and isinstance(arguments[0], str):
            return arguments[0][:512]
    return ""


def _failure_details(
    error: BaseException,
    stderr_text: str,
) -> tuple[str, str, str, str | None]:
    leaves, _ = _leaf_exceptions(error)
    names = {type(item).__name__ for item in leaves}
    safe_text = "\n".join(
        [_bounded_exception_text(item) for item in leaves] + [stderr_text[:DEFAULT_STDERR_LIMIT]]
    )
    folded = safe_text.casefold()
    module_match = _MODULE_NAME.search(safe_text)
    dependency_module = module_match.group(1) if module_match else None

    if dependency_module or names.intersection({"ModuleNotFoundError", "ImportError"}):
        summary = "A required MCP package could not be imported in the Runtime or child environment."
        if dependency_module:
            summary = f"A required MCP module could not be imported: {dependency_module}."
        return (
            "mcp_dependency_missing",
            summary,
            "Install or repair MCP support in the Runtime environment, then repeat the preflight.",
            dependency_module,
        )
    if "FileNotFoundError" in names:
        return (
            "mcp_process_missing",
            "The configured MCP executable or module could not be found.",
            "Check the MCP package installation in this Runtime interpreter and the configured deployment profile.",
            None,
        )
    if "PermissionError" in names:
        return (
            "mcp_permission_denied",
            "The operating system denied access while starting or communicating with the MCP process.",
            "Review local file and process permissions; this diagnostic did not change any resident or mailbox grants.",
            None,
        )
    if names.intersection({"TimeoutError", "CancelledError"}) or "timed out" in folded:
        return (
            "mcp_timeout",
            "The MCP process did not complete the requested startup or exchange before the configured timeout.",
            "Check the deployment profile and child startup health, then retry deliberately.",
            None,
        )
    if names.intersection({
        "ConnectionError", "BrokenPipeError", "ConnectionResetError", "ConnectionAbortedError"
    }) or "connection closed" in folded or "connection lost" in folded:
        return (
            "mcp_connection_lost",
            "The MCP process closed its connection before completing the exchange.",
            "Check the child startup diagnostics and component compatibility, then retry in a private turn.",
            None,
        )
    if "unsupported protocol" in folded or "protocol version" in folded:
        return (
            "mcp_protocol_mismatch",
            "The Runtime and MCP process could not agree on a supported protocol version.",
            "Check that the Runtime and MCP Server releases are compatible.",
            None,
        )
    if any(word in folded for word in ("permission denied", "not authorized", "unauthorized", "forbidden")):
        return (
            "mcp_permission_denied",
            "The MCP server denied this request under its existing policy.",
            "Review the configured resident binding and existing grants; no authority was expanded.",
            None,
        )
    if "MCPError" in names:
        return (
            "mcp_protocol_error",
            "The MCP exchange failed during protocol negotiation or request handling.",
            "Check Runtime/MCP release compatibility and the deployment profile, then inspect the local doctor report.",
            None,
        )
    return (
        "mcp_unknown_failure",
        "The MCP exchange failed for an unrecognized reason.",
        "Run the read-only Runtime/MCP preflight and inspect the sanitized local diagnostic fields.",
        None,
    )


def normalize_mcp_failure(
    error: BaseException,
    *,
    stage: str,
    child_stderr: BoundedTextCapture | None = None,
) -> McpFailureDiagnostic:
    """Reduce an exception tree and bounded stderr to safe, actionable fields."""
    leaves, truncated = _leaf_exceptions(error)
    exception_types = tuple(dict.fromkeys(type(item).__name__ for item in leaves))
    stderr_text = child_stderr.text if child_stderr is not None else ""
    code, summary, next_step, dependency_module = _failure_details(error, stderr_text)
    return McpFailureDiagnostic(
        code=code,
        stage=stage,
        summary=summary,
        next_step=next_step,
        exception_types=exception_types,
        exception_list_truncated=truncated,
        child_stderr_present=bool(stderr_text),
        child_stderr_characters=(
            child_stderr.characters_captured if child_stderr is not None else 0
        ),
        child_stderr_truncated=(
            child_stderr.truncated if child_stderr is not None else False
        ),
        dependency_module=dependency_module,
    )
