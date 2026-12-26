from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from . import __version__
from .discovery import discover_host, format_discovery
from .layout import LayoutError, ManagedLayout
from .manifest import ManifestValidationError, validate_manifest_file
from .planning import build_install_plan, format_install_plan


def _layout(args: argparse.Namespace) -> int:
    layout = ManagedLayout(args.root)
    document = {
        "root": str(layout.root),
        "writes_files": False,
        "directories": [
            {"path": relative, "absolute_path": str(path)}
            for kind, relative, path in layout.planned_paths()
            if kind == "directory"
        ],
        "files": [
            {"path": relative, "absolute_path": str(path)}
            for kind, relative, path in layout.planned_paths()
            if kind == "file"
        ],
    }
    print(json.dumps(document, indent=2))
    return 0


def _manifest_validate(args: argparse.Namespace) -> int:
    manifest_path = args.path.expanduser()
    root = args.root.expanduser() if args.root else _infer_root(manifest_path)
    summary = validate_manifest_file(manifest_path, root)
    summary["manifest"] = str(manifest_path.resolve())
    summary["root"] = str(ManagedLayout(root).root)
    print(json.dumps(summary, indent=2))
    print("Read-only validation: no files or directories were changed.")
    return 0


def _discover(args: argparse.Namespace) -> int:
    report = discover_host(args.root, minimum_free_bytes=args.minimum_free_bytes)
    _print_document(report, args.format, format_discovery(report))
    return 0


def _install_plan(args: argparse.Namespace) -> int:
    plan = build_install_plan(
        args.root,
        candidate_manifest=args.candidate_manifest,
        minimum_free_bytes=args.minimum_free_bytes,
    )
    _print_document(plan, args.format, format_install_plan(plan))
    return 0


def _print_document(document: dict[str, Any], output_format: str, human: str) -> None:
    if output_format == "json":
        print(json.dumps(document, indent=2))
    else:
        print(human)


def _infer_root(manifest_path: Path) -> Path:
    path = manifest_path.resolve()
    if path.parent.name.lower() != "config":
        raise ManifestValidationError([
            "provide --root unless the manifest is at <installation-root>/Config/installation.json"
        ])
    return path.parent.parent


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="vestigia-manager",
        description="Discover a VESTIGIA host, inspect its managed layout, and validate installation plans.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    commands = parser.add_subparsers(dest="command", required=True)

    layout = commands.add_parser("layout", help="show the standard managed layout without creating it")
    layout.add_argument("--root", type=Path, required=True, help="operator-selected installation root")
    layout.set_defaults(handler=_layout)

    discover = commands.add_parser("discover", help="inspect host prerequisites and an installation root")
    discover.add_argument("--root", type=Path, required=True, help="operator-selected installation root")
    discover.add_argument(
        "--minimum-free-bytes",
        type=int,
        help="optional operator-supplied free-space threshold; no artifact size is assumed",
    )
    discover.add_argument("--format", choices=("text", "json"), default="text")
    discover.set_defaults(handler=_discover)

    install = commands.add_parser("install", help="plan a fresh managed installation")
    install_commands = install.add_subparsers(dest="install_command", required=True)
    plan = install_commands.add_parser("plan", help="build a read-only installation plan")
    plan.add_argument("--root", type=Path, required=True, help="operator-selected installation root")
    plan.add_argument(
        "--candidate-manifest",
        type=Path,
        help="explicit v0.1 manifest containing chosen component versions and immutable source pins",
    )
    plan.add_argument(
        "--minimum-free-bytes",
        type=int,
        help="optional operator-supplied free-space threshold; no artifact size is assumed",
    )
    plan.add_argument("--format", choices=("text", "json"), default="text")
    plan.set_defaults(handler=_install_plan)

    manifest = commands.add_parser("manifest", help="inspect the installation manifest")
    manifest_commands = manifest.add_subparsers(dest="manifest_command", required=True)
    validate = manifest_commands.add_parser("validate", help="validate a manifest without changing it")
    validate.add_argument("path", type=Path, help="path to Config/installation.json")
    validate.add_argument("--root", type=Path, help="installation root (inferred for the standard manifest location)")
    validate.set_defaults(handler=_manifest_validate)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.handler(args)
    except (LayoutError, ManifestValidationError, OSError, ValueError) as exc:
        print(f"vestigia-manager: {exc}", file=sys.stderr)
        return 2
