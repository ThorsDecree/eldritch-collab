# VESTIGIA Manager

The Manager is the shared local management core for the eventual guided installer and graphical interface. This first foundation slice defines the package, standard managed layout, and read-only manifest checks.

## Current scope

- Python 3.11 or newer; the installed Manager has no third-party runtime dependencies.
- `vestigia-manager layout --root PATH` prints the standard layout without creating directories.
- `vestigia-manager manifest validate PATH [--root PATH]` checks a v0.1 installation manifest and its managed-path boundary without changing files.
- `python -m vestigia_manager` works after installing the package. For local development, run `python -m pip install -e .` from this directory.

This is not yet an installer. It does not fetch component sources, create directories or environments, create or adopt Homes, write configuration, enroll accounts, start processes, or repair/update installations. A software-only manifest can describe installed Runtime and MCP software before any Home or deployment has been created.

## Managed layout

The operator chooses the root. The Manager owns these locations beneath it:

```text
<chosen-install-root>/
  Manager/
  Runtime/
  MCP_Server/
  Modules/
  Config/
    installation.json
    deployments/
    modules/
  Data/
    Homes/
    MCP/
  Recovery/
    transactions/
    backups/
  Logs/
  Start VESTIGIA.cmd
```

The layout command is descriptive and read-only. No entry is created by this slice.

## Ownership boundary

The manifest records component versions and sources, managed environment paths, Home path references, deployment references, Runtime instances, and module selections. A manifest does not grant authority.

- Managed software may be replaced only by a future operation that identifies the managed paths and previews changes.
- Virtual environments are rebuildable; they are not the sole copy of durable state.
- Configuration is operator-owned and may contain sensitive settings. Preserve edits and keep secrets out of the manifest.
- Homes, Archives, databases, transcripts, and other resident data stay at their selected paths and remain outside software replacement.
- Credentials stay in the operating-system credential store or another separately approved store; the manifest records no secret values.
- Unknown or modified files must be preserved and surfaced for review by a future plan.

## Manifest validation

The v0.1 contract and JSON Schema live in [the Welcome Home contract](../docs/OPERATION_WELCOME_HOME_CONTRACT.md). A redacted software-only example is at [installation-manifest.software-only.example.json](../docs/operation-welcome-home/installation-manifest.software-only.example.json).

```powershell
vestigia-manager layout --root "C:\VESTIGIA"
vestigia-manager manifest validate "C:\VESTIGIA\Config\installation.json"
```

Validation rejects unknown fields and unsupported schema versions, checks IDs and cross-references, and rejects managed paths that are absolute, noncanonical, or resolve outside the selected root. External references must be explicitly tagged and absolute. When a manifest is outside the standard `<root>/Config/installation.json` location, pass `--root` explicitly.

The CLI prints a non-sensitive summary. It never prints environment variables, credentials, provider settings, or message content.

## Next slices

- 2A.2 discovers prerequisites and presents an installation plan.
- 2A.3 applies a reviewed plan and records recovery state.
- 2A.4 builds a friendly interface over the same management functions.
- 2A.5 performs clean-machine and operator acceptance, including Windows.
