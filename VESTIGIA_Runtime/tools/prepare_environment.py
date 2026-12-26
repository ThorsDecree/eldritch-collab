from __future__ import annotations

import argparse
import hashlib
import os
import subprocess
import sys
import venv
from pathlib import Path


def environment_python(environment: Path) -> Path:
    scripts = "Scripts" if os.name == "nt" else "bin"
    executable = "python.exe" if os.name == "nt" else "python"
    return environment / scripts / executable


def runtime_install_command(
    python: Path,
    runtime_root: Path,
    mcp_root: Path | None,
    *,
    discord: bool,
) -> tuple[list[str], Path]:
    extras = ["web-ui"]
    if discord:
        extras.append("discord")
    if mcp_root is not None:
        extras.append("mcp-context")
    command = [
        str(python),
        "-I",
        "-m",
        "pip",
        "install",
        "--disable-pip-version-check",
        "-e",
        f".[{','.join(extras)}]",
    ]
    if mcp_root is not None:
        command.extend(("-e", str(mcp_root)))
    return command, runtime_root


def standalone_mcp_install_command(
    python: Path, runtime_root: Path, mcp_root: Path
) -> tuple[list[str], Path]:
    return (
        [
            str(python),
            "-I",
            "-m",
            "pip",
            "install",
            "--disable-pip-version-check",
            "-e",
            str(mcp_root),
            "-e",
            str(runtime_root),
        ],
        mcp_root,
    )


def _ensure_environment(environment: Path) -> Path:
    python = environment_python(environment)
    if python.is_file():
        return python
    if environment.exists():
        raise RuntimeError(f"Environment path exists but has no Python interpreter: {environment}")
    print(f"[VESTIGIA] Creating Python environment: {environment}")
    venv.EnvBuilder(with_pip=True).create(environment)
    if not python.is_file():
        raise RuntimeError(f"Python environment was not created successfully: {environment}")
    return python


def _dependency_fingerprint(roots: tuple[Path, ...], extras: tuple[str, ...]) -> str:
    digest = hashlib.sha256()
    digest.update("\0".join(extras).encode("utf-8"))
    for root in roots:
        project = root / "pyproject.toml"
        if not project.is_file():
            raise RuntimeError(f"Project metadata was not found: {project}")
        digest.update(str(project.resolve()).encode("utf-8"))
        digest.update(project.read_bytes())
    return digest.hexdigest()


def _runtime_probe(runtime_root: Path, mcp_root: Path | None, *, discord: bool) -> str:
    return "\n".join(
        (
            "import importlib.util, sys",
            "from pathlib import Path",
            "runtime_root = Path(sys.argv[1]).resolve()",
            "import vestigia, fastapi, uvicorn",
            "assert Path(vestigia.__file__).resolve().is_relative_to(runtime_root / 'src')",
            "assert importlib.util.find_spec('python_multipart') or importlib.util.find_spec('multipart')",
            *(
                ("import discord",)
                if discord
                else ()
            ),
            *(
                (
                    "mcp_root = Path(sys.argv[2]).resolve()",
                    "from mcp import Client, StdioServerParameters",
                    "import keyring, vestigia_mcp.cli",
                    "assert Path(vestigia_mcp.cli.__file__).resolve().is_relative_to(mcp_root / 'src')",
            "script = Path(sys.executable).parent / ('vestigia-mcp.exe' if sys.platform == 'win32' else 'vestigia-mcp')",
            "assert script.is_file()",
                )
                if mcp_root is not None
                else ()
            ),
        )
    )


def _mcp_probe(runtime_root: Path, mcp_root: Path) -> str:
    return "\n".join(
        (
            "import sys",
            "from pathlib import Path",
            "runtime_root = Path(sys.argv[1]).resolve()",
            "mcp_root = Path(sys.argv[2]).resolve()",
            "import keyring, vestigia, vestigia_mcp.cli",
            "assert Path(vestigia.__file__).resolve().is_relative_to(runtime_root / 'src')",
            "assert Path(vestigia_mcp.cli.__file__).resolve().is_relative_to(mcp_root / 'src')",
            "script = Path(sys.executable).parent / ('vestigia-mcp.exe' if sys.platform == 'win32' else 'vestigia-mcp')",
            "assert script.is_file()",
        )
    )


def _run(command: list[str], *, cwd: Path, capture: bool = False) -> bool:
    try:
        result = subprocess.run(
            command,
            cwd=cwd,
            check=False,
            capture_output=capture,
            text=True,
        )
    except OSError as exc:
        print(f"[VESTIGIA] Could not start environment check: {exc}", file=sys.stderr)
        return False
    if result.returncode:
        output = result.stdout if capture else ""
        if output:
            print(output.strip(), file=sys.stderr)
        return False
    return True


def _environment_ready(
    python: Path, root: Path, probe: str, probe_args: tuple[str, ...]
) -> bool:
    pip_ok = _run([str(python), "-I", "-m", "pip", "check"], cwd=root, capture=True)
    probe_ok = _run([str(python), "-I", "-c", probe, *probe_args], cwd=root)
    return pip_ok and probe_ok


def _prepare_one(
    python: Path,
    root: Path,
    probe: str,
    probe_args: tuple[str, ...],
    install: tuple[list[str], Path],
    *,
    label: str,
    stamp_path: Path,
    fingerprint: str,
) -> None:
    try:
        stamp_matches = (
            stamp_path.is_file()
            and stamp_path.read_text(encoding="ascii").strip() == fingerprint
        )
    except (OSError, UnicodeError):
        stamp_matches = False
    if stamp_matches and _environment_ready(python, root, probe, probe_args):
        print(f"[VESTIGIA] {label} environment is ready.")
        return
    print(f"[VESTIGIA] Preparing {label} dependencies.")
    command, cwd = install
    if not _run(command, cwd=cwd):
        raise RuntimeError(f"{label} environment preparation failed.")
    if not _environment_ready(python, root, probe, probe_args):
        raise RuntimeError(f"{label} imports or dependencies are still unavailable after setup.")
    stamp_path.write_text(fingerprint + "\n", encoding="ascii")
    print(f"[VESTIGIA] {label} environment is ready.")


def prepare(
    runtime_root: Path,
    mcp_root: Path | None,
    *,
    discord: bool,
    standalone_mcp: bool,
) -> None:
    if sys.version_info < (3, 11):
        raise RuntimeError("VESTIGIA environment preparation requires Python 3.11 or newer.")
    runtime_root = runtime_root.resolve(strict=True)
    if mcp_root is not None:
        mcp_root = mcp_root.resolve()
        if not (mcp_root / "pyproject.toml").is_file():
            mcp_root = None
    if standalone_mcp and mcp_root is None:
        raise RuntimeError("Standalone MCP preparation requires an MCP source directory with pyproject.toml.")

    runtime_python = _ensure_environment(runtime_root / ".venv")
    runtime_probe = _runtime_probe(runtime_root, mcp_root, discord=discord)
    runtime_args = (str(runtime_root),) + ((str(mcp_root),) if mcp_root is not None else ())
    _prepare_one(
        runtime_python,
        runtime_root,
        runtime_probe,
        runtime_args,
        runtime_install_command(runtime_python, runtime_root, mcp_root, discord=discord),
        label="Runtime",
        stamp_path=runtime_root / ".venv" / ".vestigia-prepare.sha256",
        fingerprint=_dependency_fingerprint(
            (runtime_root, *((mcp_root,) if mcp_root is not None else ())),
            ("runtime-environment",),
        ),
    )

    if standalone_mcp:
        assert mcp_root is not None
        mcp_python = _ensure_environment(mcp_root / ".venv")
        _prepare_one(
            mcp_python,
            mcp_root,
            _mcp_probe(runtime_root, mcp_root),
            (str(runtime_root), str(mcp_root)),
            standalone_mcp_install_command(mcp_python, runtime_root, mcp_root),
            label="standalone MCP",
            stamp_path=mcp_root / ".venv" / ".vestigia-prepare.sha256",
            fingerprint=_dependency_fingerprint((mcp_root, runtime_root), ("standalone-mcp",)),
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Prepare the selected VESTIGIA Python environments")
    parser.add_argument("--runtime-root", type=Path, required=True)
    parser.add_argument("--mcp-root", type=Path)
    parser.add_argument("--discord", action="store_true", help="Include Discord dependencies in Runtime's environment")
    parser.add_argument("--standalone-mcp", action="store_true", help="Prepare MCP_Server/.venv as well as Runtime/.venv")
    args = parser.parse_args(argv)
    try:
        prepare(args.runtime_root, args.mcp_root, discord=args.discord, standalone_mcp=args.standalone_mcp)
    except (OSError, RuntimeError) as exc:
        print(f"[VESTIGIA] {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
