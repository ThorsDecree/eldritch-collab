from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from . import __version__
from .acquisition import acquire_plan
from .catalog import catalog_report, load_catalog
from .discovery import discover_host, format_discovery
from .installation import apply_acquisition, preview_install
from .recovery import inspect_recovery, perform_recovery
from .layout import LayoutError, ManagedLayout
from .manifest import ManifestValidationError, validate_manifest_file
from .planning import build_install_plan, format_install_plan
from .ui import run_ui


def _ui(args: argparse.Namespace) -> int:
    return run_ui(port=args.port, open_browser=not args.no_browser)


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
        suite_id=args.suite,
        catalog_path=args.catalog,
        minimum_free_bytes=args.minimum_free_bytes,
    )
    _print_document(plan, args.format, format_install_plan(plan))
    return 0


def _acquire(args: argparse.Namespace) -> int:
    try:
        plan = json.loads(args.plan.expanduser().read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError("cannot read the selected install plan as JSON") from exc
    if not isinstance(plan, dict):
        raise ValueError("the selected file is not an install plan")
    selected = plan.get("candidate_sources", {})
    if not isinstance(selected, dict):
        selected = {}
    print("VESTIGIA Manager source acquisition")
    print(f"Target root: {args.root.expanduser().resolve(strict=False)}")
    print(f"Suite: {selected.get('suite_id', 'unverified')}")
    print("Pinned components:")
    for component in selected.get("components", []):
        if not isinstance(component, dict):
            continue
        source_kind = component.get("source_kind")
        if source_kind == "git-commit":
            source_label = f"{component.get('repository')} at {component.get('commit')}"
        elif source_kind == "release":
            source_label = f"{component.get('url')} (SHA-256 {component.get('artifact_sha256')})"
        else:
            source_label = "unsupported source"
        print(f"  {component.get('id')} {component.get('version')}: {source_label}")
    print("Network: fetch the listed pinned Git commits or HTTPS release artifacts.")
    print("Writes: a new transaction under Recovery/transactions with source snapshots, staged packages, plan, and receipt.")
    print("Does not install packages, create environments, write installation configuration, or start services.")
    if not args.yes:
        try:
            response = input("Type ACQUIRE to continue: ")
        except EOFError:
            response = ""
        if response != "ACQUIRE":
            print("Acquisition cancelled.")
            return 1

    receipt = acquire_plan(args.plan, args.root)
    print(f"Acquisition status: {receipt['status']}")
    print(f"Transaction: {receipt['transaction_id']}")
    print(f"Receipt: {Path(receipt['transaction_path']) / 'acquisition.json'}")
    for component in receipt["components"]:
        print(f"  staged {component['id']} {component['version']} -> {component['staged_path']}")
    print("No installation environments or running services were changed.")
    return 0


def _install_apply(args: argparse.Namespace) -> int:
    preview = preview_install(args.receipt, args.root)
    print("VESTIGIA Manager verified installation")
    print(f"Target root: {preview['root']}")
    print(f"Suite: {preview['suite_id']} ({preview['catalog_id']})")
    print(f"Python: {preview['python_version']} ({preview['python_executable']})")
    print("Components:")
    for component in preview["components"]:
        extras = f" extras={','.join(component['extras'])}" if component["extras"] else ""
        print(f"  {component['id']} {component['version']} -> {component['install_path']}{extras}")
        print(f"    source: {component['source']}")
    print("Environments:")
    for environment in preview["environments"]:
        print(f"  {environment['id']}: {environment['path']} ({', '.join(environment['component_ids'])})")
    print("Network: run the pinned Runtime environment-preparation script and install declared Python dependencies.")
    print("Review the exact source pins above; installation executes code from those selected sources.")
    print(f"Writes: managed software, two virtual environments, and {preview['manifest_path']}.")
    print("Does not create Homes, deployment profiles, credentials, or start resident services.")
    if not args.yes:
        try:
            response = input("Type INSTALL to continue: ")
        except EOFError:
            response = ""
        if response != "INSTALL":
            print("Installation cancelled.")
            return 1

    receipt = apply_acquisition(args.receipt, args.root)
    print(f"Installation status: {receipt['status']}")
    print(f"Manifest: {receipt['manifest_path']}")
    print(f"Installation receipt: {Path(receipt['transaction_path']) / 'installation-receipt.json'}")
    print("The software-only installation is verified; no resident Home was created.")
    return 0



def _install_recover(args: argparse.Namespace) -> int:
    report = inspect_recovery(args.receipt, args.root)
    if args.action == "inspect":
        if args.format == "json":
            print(json.dumps(report, indent=2))
        else:
            print(f"Recovery status: {report['status']}")
            print(f"Transaction: {report.get('transaction_id') or 'unresolved'}")
            print(f"Lock: {report['lock']['state']}")
            print(f"Manifest: {report['manifest']}")
            for item in report["components"]:
                print(f"Component {item['id']}: {item['state']} ({item['path']})")
            for item in report["environments"]:
                print(f"Environment {item['id']}: {item['state']} ({item['path']})")
            print("Available actions: " + (", ".join(report["actions"]) or "none"))
            for blocker in report["blockers"]:
                print(f"Review: {blocker}")
        return 0

    if args.action not in report["actions"]:
        raise ValueError(f"recovery action {args.action!r} is unavailable: {report['status']}")
    effects = {
        "resume": "Resume the verified transaction; package installation may use the network.",
        "finalize": "Validate the saved manifest candidate and finish the local receipt.",
        "rollback": "Remove only transaction-owned managed software and its matching manifest, if present.",
        "unlock": "Remove a same-host lock only after confirming its recorded process is gone.",
    }
    confirmations = {"resume": "RESUME", "finalize": "FINALIZE", "rollback": "ROLLBACK", "unlock": "UNLOCK"}
    print(f"Recovery action: {args.action}")
    print(f"Transaction: {report.get('transaction_id')}")
    print(effects[args.action])
    if not args.yes:
        try:
            response = input(f"Type {confirmations[args.action]} to continue: ")
        except EOFError:
            response = ""
        if response != confirmations[args.action]:
            print("Recovery cancelled.")
            return 1

    result = perform_recovery(args.action, args.receipt, args.root)
    if args.format == "json":
        print(json.dumps(result, indent=2))
    else:
        print(f"Recovery result: {result.get('status', 'completed')}")
        if result.get("manifest_path"):
            print(f"Manifest: {result['manifest_path']}")
        if result.get("transaction_path"):
            print(f"Transaction: {result['transaction_path']}")
        if result.get("status") == "verified":
            print("The software-only manifest and environments are verified.")
        if result.get("status") == "rolled_back":
            print("Managed software was rolled back; the Recovery transaction was preserved.")
    return 0


def _catalog_list(args: argparse.Namespace) -> int:
    catalog, origin = load_catalog(args.catalog)
    report = catalog_report(catalog, origin)
    if args.format == "json":
        print(json.dumps(report, indent=2))
        return 0
    print(f"Catalog: {report['catalog_id']} ({report['origin']})")
    for suite in report["suites"]:
        print(f"- {suite['id']} [{suite['channel']}] {suite['label']}")
        for component in suite["components"]:
            print(f"    {component['id']} {component['version']}")
        matrix = ", ".join(
            f"{item['platform']} / Python {item['python']}"
            for item in suite["tested_matrix"]
        )
        print(f"    tested: {matrix}")
        size = suite["estimated_install_bytes"]
        print(f"    estimated install size: {size if size is not None else 'not catalogued'}")
    print("Read-only catalog listing: no files or directories were changed.")
    return 0


def _catalog_validate(args: argparse.Namespace) -> int:
    catalog, origin = load_catalog(args.path)
    report = catalog_report(catalog, origin)
    print(json.dumps(report, indent=2))
    print("Read-only catalog validation: no files or directories were changed.")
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
        description="Discover a VESTIGIA host, inspect local suite catalogs, and validate installation plans.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    commands = parser.add_subparsers(dest="command", required=True)

    ui = commands.add_parser("ui", help="open the local read-only Manager interface")
    ui.add_argument("--port", type=int, default=0, help="loopback port; 0 selects an available port")
    ui.add_argument("--no-browser", action="store_true", help="print the local launch link instead of opening a browser")
    ui.set_defaults(handler=_ui)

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

    catalog = commands.add_parser("catalog", help="inspect an offline suite catalog")
    catalog_commands = catalog.add_subparsers(dest="catalog_command", required=True)
    catalog_list = catalog_commands.add_parser("list", help="list suites in the bundled or selected local catalog")
    catalog_list.add_argument("--catalog", type=Path, help="local catalog JSON; defaults to the bundled catalog")
    catalog_list.add_argument("--format", choices=("text", "json"), default="text")
    catalog_list.set_defaults(handler=_catalog_list)
    catalog_validate = catalog_commands.add_parser("validate", help="validate a local catalog without changing it")
    catalog_validate.add_argument("path", type=Path, help="local suite catalog JSON")
    catalog_validate.set_defaults(handler=_catalog_validate)

    install = commands.add_parser("install", help="plan, acquire, apply, or recover a managed installation")
    install_commands = install.add_subparsers(dest="install_command", required=True)
    plan = install_commands.add_parser("plan", help="build a read-only installation plan")
    plan.add_argument("--root", type=Path, required=True, help="operator-selected installation root")
    source = plan.add_mutually_exclusive_group()
    source.add_argument(
        "--suite",
        help="explicit suite ID from the bundled or selected local catalog",
    )
    source.add_argument(
        "--candidate-manifest",
        type=Path,
        help="explicit v0.1 manifest containing chosen component versions and immutable source pins",
    )
    plan.add_argument("--catalog", type=Path, help="local catalog JSON; used with --suite")
    plan.add_argument(
        "--minimum-free-bytes",
        type=int,
        help="optional operator-supplied free-space threshold; no artifact size is assumed",
    )
    plan.add_argument("--format", choices=("text", "json"), default="text")
    plan.set_defaults(handler=_install_plan)

    acquire = install_commands.add_parser(
        "acquire",
        help="fetch and verify a selected suite into a new transaction staging area",
    )
    acquire.add_argument("--root", type=Path, required=True, help="operator-selected installation root")
    acquire.add_argument("--plan", type=Path, required=True, help="saved JSON output from install plan --format json")
    acquire.add_argument("--yes", action="store_true", help="confirm the displayed network and staging operation")
    acquire.set_defaults(handler=_acquire)

    apply = install_commands.add_parser(
        "apply",
        help="install a verified acquisition and commit the software-only manifest",
    )
    apply.add_argument("--root", type=Path, required=True, help="operator-selected installation root")
    apply.add_argument("--receipt", type=Path, required=True, help="verified acquisition.json from install acquire")
    apply.add_argument("--yes", action="store_true", help="confirm the displayed package installation and manifest write")
    apply.set_defaults(handler=_install_apply)

    recover = install_commands.add_parser(
        "recover",
        help="inspect and safely resume, finalize, roll back, or unlock one installation transaction",
    )
    recover.add_argument("--root", type=Path, required=True, help="operator-selected installation root")
    recover.add_argument("--receipt", type=Path, required=True, help="acquisition.json from this transaction")
    recover.add_argument(
        "--action",
        choices=("inspect", "resume", "finalize", "rollback", "unlock"),
        default="inspect",
    )
    recover.add_argument("--format", choices=("text", "json"), default="text")
    recover.add_argument("--yes", action="store_true", help="confirm the displayed recovery action")
    recover.set_defaults(handler=_install_recover)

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
        if args.command == "install" and args.install_command == "plan":
            if args.catalog is not None and args.suite is None:
                parser.error("--catalog requires --suite")
        return args.handler(args)
    except (LayoutError, ManifestValidationError, OSError, ValueError) as exc:
        print(f"vestigia-manager: {exc}", file=sys.stderr)
        return 2
