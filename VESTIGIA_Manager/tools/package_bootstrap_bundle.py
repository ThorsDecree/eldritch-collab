from __future__ import annotations

import argparse
import hashlib
import json
import re
import zipfile
from pathlib import Path


_WHEEL_NAME = re.compile(r"^vestigia_manager-(?P<version>[0-9A-Za-z.+!-]+)-py3-none-any\.whl$")
_SOURCE_COMMIT = re.compile(r"^[0-9a-f]{40}$")
_BOOTSTRAP_FILES = (
    "Start-VESTIGIA-Manager.cmd",
    "Bootstrap-VESTIGIA-Manager.ps1",
    "Prepare-VESTIGIA.cmd",
    "Prepare-VESTIGIA.ps1",
)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _wheel_metadata(wheel_path: Path, expected_version: str) -> None:
    try:
        with zipfile.ZipFile(wheel_path) as wheel:
            names = wheel.namelist()
            metadata_paths = [name for name in names if name.endswith(".dist-info/METADATA")]
            record_paths = [name for name in names if name.endswith(".dist-info/RECORD")]
            if len(metadata_paths) != 1 or len(record_paths) != 1:
                raise ValueError("Manager wheel must contain one dist-info METADATA and RECORD")
            metadata = wheel.read(metadata_paths[0]).decode("utf-8")
    except (OSError, UnicodeError, zipfile.BadZipFile) as exc:
        raise ValueError("Manager package is not a readable wheel") from exc
    fields: dict[str, str] = {}
    for line in metadata.splitlines():
        if ": " in line:
            key, value = line.split(": ", 1)
            if key in {"Name", "Version"}:
                fields[key] = value
    normalized_name = fields.get("Name", "").replace("_", "-").lower()
    if normalized_name != "vestigia-manager" or fields.get("Version") != expected_version:
        raise ValueError("Manager wheel metadata does not match its package name and wheel filename")


def build_bundle(wheel_path: Path, source_commit: str, output_dir: Path, bootstrap_dir: Path) -> Path:
    if not _SOURCE_COMMIT.fullmatch(source_commit):
        raise ValueError("source commit must be one full lowercase 40-character Git commit")
    if not wheel_path.is_file():
        raise ValueError("Manager wheel does not exist")
    match = _WHEEL_NAME.fullmatch(wheel_path.name)
    if not match:
        raise ValueError("Manager wheel filename is not a supported pure-Python wheel")
    _wheel_metadata(wheel_path, match.group("version"))

    bootstrap_files = {name: bootstrap_dir / name for name in _BOOTSTRAP_FILES}
    if any(not path.is_file() for path in bootstrap_files.values()):
        raise ValueError("bootstrap entry point files are incomplete")

    manifest = {
        "schema_version": "vestigia.manager-bootstrap-bundle.v0.1",
        "package_name": "vestigia-manager",
        "package_version": match.group("version"),
        "source_commit": source_commit,
        "wheel_filename": wheel_path.name,
        "wheel_sha256": _sha256(wheel_path),
        "platform": "windows",
        "tested_python_versions": ["3.11", "3.14"],
    }
    manifest_bytes = (json.dumps(manifest, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    output_dir.mkdir(parents=True, exist_ok=True)
    bundle_path = output_dir / "VESTIGIA-Manager-Bootstrap.zip"

    files: dict[str, bytes] = {
        name: path.read_bytes() for name, path in bootstrap_files.items()
    }
    files["manager-bootstrap.json"] = manifest_bytes
    files[wheel_path.name] = wheel_path.read_bytes()
    with zipfile.ZipFile(bundle_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as bundle:
        for name, content in sorted(files.items()):
            info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o100644 << 16
            bundle.writestr(info, content)
    return bundle_path


def main() -> int:
    parser = argparse.ArgumentParser(description="Package the Windows VESTIGIA Manager bootstrap bundle.")
    parser.add_argument("--wheel", required=True, type=Path)
    parser.add_argument("--source-commit", required=True)
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--bootstrap-dir", type=Path, default=Path(__file__).resolve().parents[1] / "bootstrap")
    args = parser.parse_args()
    bundle = build_bundle(args.wheel, args.source_commit, args.output_dir, args.bootstrap_dir)
    print(f"Bootstrap bundle: {bundle}")
    print(f"Bundle SHA-256: {_sha256(bundle)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
