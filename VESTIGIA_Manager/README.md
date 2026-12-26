# VESTIGIA Manager

The Manager is the shared local management core for the eventual guided installer and graphical interface. Slice 2A.1 established the package, standard managed layout, and read-only manifest validation. Slice 2A.2 adds host discovery and a shared read-only installation-plan model.

## Current scope

- Python 3.11 or newer; the installed Manager has no third-party runtime dependencies.
- \`vestigia-manager layout --root PATH\` prints the standard layout without creating directories.
- \`vestigia-manager discover --root PATH [--format text|json]\` reports platform, the active Python interpreter, Git availability, free disk space, root contents, and path conflicts without changing files.
- \`vestigia-manager install plan --root PATH [--candidate-manifest PATH] [--format text|json]\` reports a structured, read-only plan. An explicit candidate manifest is required to identify exact component versions and immutable source pins.
- \`vestigia-manager manifest validate PATH [--root PATH]\` checks a v0.1 installation manifest and its managed-path boundary without changing files.
- \`python -m vestigia_manager\` works after installing the package. For local development, run \`python -m pip install -e .\` from this directory.

This is not yet an installer. It does not fetch component sources, create directories or environments, create or adopt Homes, write configuration, enroll accounts, start processes, or repair/update installations. Planning does not assume an upstream release pin or a compatible Runtime/MCP pair: without a reviewed compatibility catalog, the output marks compatibility review as required. Free space is reported; the Manager does not invent an artifact-size estimate.

## Managed layout

The operator chooses the root. The Manager owns these locations beneath it:

\`\`\`text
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
\`\`\`

The layout, discovery, and plan commands are descriptive and read-only. No entry is created by these slices. Discovery lists only top-level entry names and types; it does not read unknown file contents.

## Ownership boundary

The manifest records component versions and sources, managed environment paths, Home path references, deployment references, Runtime instances, and module selections. A manifest does not grant authority.

- Managed software may be replaced only by a future operation that identifies the managed paths and previews changes.
- Virtual environments are rebuildable; they are not the sole copy of durable state.
- Configuration is operator-owned and may contain sensitive settings. Preserve edits and keep secrets out of the manifest.
- Homes, Archives, databases, transcripts, and other resident data stay at their selected paths and remain outside software replacement.
- Credentials stay in the operating-system credential store or another separately approved store; the manifest records no secret values.
- Unknown or modified files must be preserved and surfaced for review by a future plan.

## Discovery and planning

\`\`\`powershell
vestigia-manager discover --root "C:\VESTIGIA"
vestigia-manager discover --root "C:\VESTIGIA" --format json
vestigia-manager install plan --root "C:\VESTIGIA" --candidate-manifest ".\candidate.json" --format json
\`\`\`

Discovery checks the current Manager interpreter against Python 3.11+, reports whether Git is on PATH, and measures free space at the selected root or nearest existing parent. A caller may supply \`--minimum-free-bytes\`; the Manager has no reviewed artifact-size catalog yet. Root inspection classifies missing, empty, managed, partial, and conflicting layouts. Unknown entries are listed by name and type and are preserved.

The plan reads a candidate manifest only when the operator supplies one. Source pins are reported as selected in that manifest; no network lookup is performed. A Git commit pin includes a repository and full commit. A release digest has no artifact locator in schema v0.1, so acquisition stays blocked until a reviewed release catalog provides one. Runtime/MCP compatibility stays review-required until the project provides reviewed compatibility metadata. The report contains a stable JSON object for a future UI to consume, along with a human-readable summary.

These commands do not create directories, install packages, fetch sources, enroll credentials, start processes, or write a manifest. They do not perform adoption or update planning for a populated root.

## Manifest validation

The v0.1 contract and JSON Schema live in [the Welcome Home contract](../docs/OPERATION_WELCOME_HOME_CONTRACT.md). A redacted software-only example is at [installation-manifest.software-only.example.json](../docs/operation-welcome-home/installation-manifest.software-only.example.json).

\`\`\`powershell
vestigia-manager layout --root "C:\VESTIGIA"
vestigia-manager manifest validate "C:\VESTIGIA\Config\installation.json"
\`\`\`

Validation rejects unknown fields and unsupported schema versions, checks IDs and cross-references, and rejects managed paths that are absolute, noncanonical, or resolve outside the selected root. External references must be explicitly tagged and absolute. When a manifest is outside the standard \`<root>/Config/installation.json\` location, pass \`--root\` explicitly.

The CLI never prints environment variables, credentials, provider settings, or message content.

## Next slices

- 2A.3 applies a reviewed plan and records recovery state.
- 2A.4 builds a friendly interface over the same management functions.
- 2A.5 performs clean-machine and operator acceptance, including Windows.
