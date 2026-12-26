from __future__ import annotations

import os
import platform
import shutil
import stat
import sys
from pathlib import Path
from typing import Any

from .layout import MANAGED_DIRECTORIES, MANAGED_FILES, MANIFEST_RELATIVE_PATH, LayoutError, ManagedLayout
from .manifest import ManifestValidationError, validate_manifest_file


MINIMUM_PYTHON = (3, 11)


def _entry_kind(path: Path) -> str:
    try:
        mode = path.lstat().st_mode
    except FileNotFoundError:
        return "missing"
    except OSError:
        return "inaccessible"
    if stat.S_ISLNK(mode):
        return "symlink"
    if stat.S_ISDIR(mode):
        return "directory"
    if stat.S_ISREG(mode):
        return "file"
    return "other"


def _nearest_existing_directory(path: Path) -> Path | None:
    current = path
    while True:
        if _entry_kind(current) == "directory":
            return current
        if current.parent == current:
            return None
        current = current.parent


def _check(check_id: str, status: str, summary: str, **details: Any) -> dict[str, Any]:
    return {"id": check_id, "status": status, "summary": summary, "details": details}


def _inspect_root(layout: ManagedLayout, requested: Path) -> dict[str, Any]:
    root = layout.root
    kind = _entry_kind(requested)
    alias_is_symlink = kind == "symlink"
    if kind == "symlink":
        kind = _entry_kind(root)
    if kind == "missing":
        return {
            "requested_path": str(requested),
            "resolved_path": str(root),
            "status": "missing",
            "entries": [],
            "unknown_entries": [],
            "conflicts": [],
            "manifest": None,
            "root_alias_is_symlink": alias_is_symlink,
        }
    if kind != "directory":
        return {
            "requested_path": str(requested),
            "resolved_path": str(root),
            "status": "conflicting",
            "entries": [],
            "unknown_entries": [],
            "conflicts": [f"selected root is {kind}, not a directory"],
            "manifest": None,
            "root_alias_is_symlink": alias_is_symlink,
        }

    entries: list[dict[str, str]] = []
    conflicts: list[str] = []
    unknown: list[str] = []
    expected: dict[str, str] = {}
    for relative in MANAGED_DIRECTORIES:
        expected.setdefault(relative.split("/", 1)[0], "directory")
    for relative in MANAGED_FILES:
        expected.setdefault(relative.split("/", 1)[0], "file")

    try:
        with os.scandir(root) as children:
            for child in children:
                if child.is_symlink():
                    child_kind = "symlink"
                elif child.is_dir(follow_symlinks=False):
                    child_kind = "directory"
                elif child.is_file(follow_symlinks=False):
                    child_kind = "file"
                else:
                    child_kind = "other"
                entries.append({"name": child.name, "kind": child_kind})
    except OSError as exc:
        conflicts.append(f"selected root cannot be listed: {exc.__class__.__name__}")

    entries.sort(key=lambda item: (item["name"].casefold(), item["name"]))
    expected_folded = {name.casefold(): (name, expected_kind) for name, expected_kind in expected.items()}
    for item in entries:
        name = item["name"]
        match = expected_folded.get(name.casefold())
        if match is None:
            unknown.append(name)
            continue
        expected_name, expected_kind = match
        if name != expected_name:
            conflicts.append(f"existing entry {name!r} differs in case from managed path {expected_name!r}")
        if item["kind"] != expected_kind:
            conflicts.append(f"managed path {name!r} is a {item['kind']}; expected a {expected_kind}")

    manifest_summary = None
    try:
        manifest_path = layout.resolve_managed(MANIFEST_RELATIVE_PATH)
        manifest_kind = _entry_kind(manifest_path)
        if manifest_kind != "missing":
            if manifest_kind != "file":
                conflicts.append(f"installation manifest path is a {manifest_kind}, not a regular file")
            else:
                manifest_summary = validate_manifest_file(manifest_path, root)
    except (LayoutError, ManifestValidationError, OSError) as exc:
        conflicts.append(f"installation manifest cannot be validated: {exc}")

    for kind_name, relative, _absolute in layout.planned_paths():
        if kind_name != "directory":
            continue
        lexical_path = root.joinpath(*relative.split("/"))
        if lexical_path.is_symlink():
            conflicts.append(f"managed directory {relative!r} is a symbolic link; review it before installation")
            continue
        try:
            layout.resolve_managed(relative)
        except LayoutError as exc:
            conflicts.append(f"managed directory {relative!r} is unsafe: {exc}")

    if conflicts:
        status = "conflicting"
    elif manifest_summary is not None:
        status = "managed"
    elif entries:
        status = "partial"
    else:
        status = "empty"
    return {
        "requested_path": str(requested),
        "resolved_path": str(root),
        "status": status,
        "entries": entries,
        "unknown_entries": unknown,
        "conflicts": conflicts,
        "manifest": manifest_summary,
        "root_alias_is_symlink": alias_is_symlink,
    }


def discover_host(root: str | Path, *, minimum_free_bytes: int | None = None) -> dict[str, Any]:
    """Return read-only host and installation-root evidence."""
    if minimum_free_bytes is not None and minimum_free_bytes < 0:
        raise ValueError("minimum_free_bytes must be zero or greater")

    requested = Path(root).expanduser().absolute()
    layout = ManagedLayout(requested)
    root_report = _inspect_root(layout, requested)
    target = layout.root if root_report["status"] in {"managed", "partial", "empty"} else requested
    disk_path = _nearest_existing_directory(target) or _nearest_existing_directory(requested.parent)
    disk = None
    if disk_path is not None:
        try:
            usage = shutil.disk_usage(disk_path)
            disk = {
                "path": str(disk_path),
                "free_bytes": usage.free,
                "total_bytes": usage.total,
                "minimum_free_bytes": minimum_free_bytes,
                "meets_minimum": (
                    usage.free >= minimum_free_bytes if minimum_free_bytes is not None else None
                ),
            }
        except OSError as exc:
            disk = {
                "path": str(disk_path),
                "free_bytes": None,
                "total_bytes": None,
                "minimum_free_bytes": minimum_free_bytes,
                "meets_minimum": None,
                "error": exc.__class__.__name__,
            }
    else:
        disk = {
            "path": None,
            "free_bytes": None,
            "total_bytes": None,
            "minimum_free_bytes": minimum_free_bytes,
            "meets_minimum": None,
            "error": "no accessible existing directory could be found",
        }

    python_version = tuple(sys.version_info[:2])
    python_supported = python_version >= MINIMUM_PYTHON
    git_path = shutil.which("git")
    if root_report["status"] == "missing":
        permission_path = _nearest_existing_directory(layout.root.parent)
    else:
        permission_path = layout.root
    can_read = bool(permission_path and os.access(permission_path, os.R_OK | os.X_OK))
    can_write = bool(permission_path and os.access(permission_path, os.W_OK | os.X_OK))

    checks = [
        _check(
            "python",
            "passed" if python_supported else "blocked",
            (
                f"Python {sys.version_info.major}.{sys.version_info.minor} meets the Manager minimum."
                if python_supported
                else f"Python {sys.version_info.major}.{sys.version_info.minor} is below the Manager minimum of 3.11."
            ),
            executable=sys.executable,
            version=platform.python_version(),
            minimum="3.11",
        ),
        _check(
            "git",
            "available" if git_path else "not_assessed",
            "Git is available on PATH." if git_path else "Git availability will matter only for a Git-pinned source.",
            executable=git_path,
        ),
        _check(
            "installation-root",
            "passed" if root_report["status"] in {"missing", "empty"} else "blocked",
            {
                "missing": "The selected root does not exist yet.",
                "empty": "The selected root exists and is empty.",
                "managed": "The selected root already contains a valid managed installation.",
                "partial": "The selected root contains files but no valid installation manifest.",
                "conflicting": "The selected root contains a path or manifest conflict that needs review.",
            }[root_report["status"]],
            state=root_report["status"],
            conflicts=root_report["conflicts"],
            unknown_entries=root_report["unknown_entries"],
        ),
        _check(
            "root-permissions",
            "passed" if can_read and can_write else "blocked",
            (
                "The selected root or its nearest existing parent appears readable and writable."
                if can_read and can_write
                else "The selected root or its nearest existing parent does not appear readable and writable."
            ),
            checked_path=str(permission_path) if permission_path else None,
            readable=can_read,
            writable=can_write,
        ),
        _check(
            "disk-space",
            (
                "blocked"
                if disk["meets_minimum"] is False
                else "passed"
                if disk["meets_minimum"] is True
                else "not_assessed"
            ),
            (
                "Available disk space meets the operator-supplied minimum."
                if disk["meets_minimum"] is True
                else "Available disk space is below the operator-supplied minimum."
                if disk["meets_minimum"] is False
                else "Free space was measured, but no reviewed artifact-size estimate is available."
            ),
            **disk,
        ),
    ]
    findings: list[dict[str, str]] = []
    if root_report["root_alias_is_symlink"]:
        findings.append({
            "id": "root-symlink",
            "severity": "warning",
            "summary": "The selected root path is a symbolic link; reports use its resolved target.",
        })
    if root_report["unknown_entries"]:
        findings.append({
            "id": "unknown-existing-paths",
            "severity": "warning",
            "summary": "Unrecognized top-level entries will be preserved and need review.",
        })
    for index, conflict in enumerate(root_report["conflicts"], 1):
        findings.append({
            "id": f"root-conflict-{index}",
            "severity": "blocked",
            "summary": conflict,
        })
    if disk.get("free_bytes") is None:
        findings.append({
            "id": "disk-space-unavailable",
            "severity": "warning",
            "summary": "Free disk space could not be measured from an existing parent directory.",
        })
    elif minimum_free_bytes is None:
        findings.append({
            "id": "disk-estimate-unavailable",
            "severity": "warning",
            "summary": "Free space is reported, but component artifact sizes are not catalogued yet.",
        })

    return {
        "schema_version": "vestigia.discovery.v0.1",
        "writes_files": False,
        "host": {
            "system": platform.system(),
            "release": platform.release(),
            "machine": platform.machine(),
            "python": {
                "executable": sys.executable,
                "version": platform.python_version(),
                "minimum": "3.11",
                "supported": python_supported,
            },
            "git": {"available": git_path is not None, "executable": git_path},
        },
        "root": root_report,
        "disk": disk,
        "checks": checks,
        "findings": findings,
    }


def format_discovery(report: dict[str, Any]) -> str:
    root = report["root"]
    python = report["host"]["python"]
    disk = report["disk"]
    lines = [
        "VESTIGIA Manager discovery",
        f"Platform: {report['host']['system']} {report['host']['release']} ({report['host']['machine']})",
        f"Python: {python['version']} ({'supported' if python['supported'] else 'unsupported'})",
        f"Git: {'available' if report['host']['git']['available'] else 'not found; only needed for Git-pinned sources'}",
        f"Installation root: {root['resolved_path']} ({root['status']})",
    ]
    if disk.get("free_bytes") is not None:
        lines.append(f"Free disk space: {disk['free_bytes']} bytes at {disk['path']}")
    for check in report["checks"]:
        lines.append(f"[{check['status']}] {check['summary']}")
    for finding in report["findings"]:
        lines.append(f"[{finding['severity']}] {finding['summary']}")
    lines.append("Read-only discovery: no files or directories were changed.")
    return "\n".join(lines)
