from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath


class LayoutError(ValueError):
    """A managed path is malformed or escapes the selected installation root."""


# These paths are the Phase 0.2 layout contract. Listing them never creates them.
MANAGED_DIRECTORIES = (
    "Manager",
    "Runtime",
    "MCP_Server",
    "Modules",
    "Config",
    "Config/deployments",
    "Config/modules",
    "Data",
    "Data/Homes",
    "Data/MCP",
    "Recovery",
    "Recovery/transactions",
    "Recovery/backups",
    "Logs",
)
MANAGED_FILES = (
    "Config/installation.json",
    "Start VESTIGIA.cmd",
)
MANIFEST_RELATIVE_PATH = "Config/installation.json"


@dataclass(frozen=True, slots=True)
class ManagedLayout:
    """A read-only description of the manager-owned paths beneath one root."""

    root: Path

    def __post_init__(self) -> None:
        root = Path(self.root).expanduser().resolve()
        object.__setattr__(self, "root", root)

    def resolve_managed(self, relative_path: str) -> Path:
        """Resolve a canonical root-relative path without permitting escapes."""
        if not isinstance(relative_path, str) or not relative_path:
            raise LayoutError("managed path must be a non-empty string")
        if "\x00" in relative_path:
            raise LayoutError("managed path contains a NUL character")
        if "\\" in relative_path:
            raise LayoutError("managed paths use forward slashes in the manifest")
        if relative_path.startswith("/") or PurePosixPath(relative_path).is_absolute():
            raise LayoutError("managed path must be relative to the selected installation root")
        if PureWindowsPath(relative_path).drive or PureWindowsPath(relative_path).root:
            raise LayoutError("managed path must not contain a Windows drive or root")
        if ":" in relative_path:
            raise LayoutError("managed path must not contain a drive or stream separator")
        parts = relative_path.split("/")
        if any(part in {"", ".", ".."} for part in parts):
            raise LayoutError("managed path must be normalized and must not contain '.' or '..' segments")

        try:
            candidate = self.root.joinpath(*parts).resolve()
        except (OSError, RuntimeError) as exc:
            raise LayoutError("managed path cannot be resolved safely") from exc
        try:
            candidate.relative_to(self.root)
        except ValueError as exc:
            raise LayoutError("managed path resolves outside the selected installation root") from exc
        return candidate

    def planned_paths(self) -> tuple[tuple[str, str, Path], ...]:
        """Return the standard layout as path/kind/absolute-path triples."""
        entries = (
            *(("directory", item) for item in MANAGED_DIRECTORIES),
            *(("file", item) for item in MANAGED_FILES),
        )
        return tuple((kind, relative, self.resolve_managed(relative)) for kind, relative in entries)
