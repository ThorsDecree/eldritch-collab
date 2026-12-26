from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__
from .layout import LayoutError, ManagedLayout
from .manifest import ManifestValidationError, validate_manifest_file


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
        description="Inspect a managed VESTIGIA layout and validate its local installation manifest.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    commands = parser.add_subparsers(dest="command", required=True)

    layout = commands.add_parser("layout", help="show the standard managed layout without creating it")
    layout.add_argument("--root", type=Path, required=True, help="operator-selected installation root")
    layout.set_defaults(handler=_layout)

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
