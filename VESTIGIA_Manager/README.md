# VESTIGIA Manager

The Manager is the shared local management core for the eventual guided installer and graphical interface. Slice 2A.1 established the package, standard managed layout, and read-only manifest validation. Slice 2A.2 added host discovery and structured plans. Slice 2A.3a adds an offline, versioned suite catalog for deterministic source and compatibility resolution.

## Current scope

- Python 3.11 or newer; the installed Manager has no third-party runtime dependencies.
- \`vestigia-manager layout --root PATH\` prints the standard layout without creating directories.
- \`vestigia-manager discover --root PATH [--format text|json]\` reports platform, the active Python interpreter, Git availability, free disk space, root contents, and path conflicts without changing files.
- \`vestigia-manager catalog list [--format text|json]\` lists the bundled suite catalog. \`catalog validate PATH\` validates an operator-selected local catalog.
- \`vestigia-manager install plan --root PATH --suite SUITE_ID [--format text|json]\` resolves an explicitly selected suite from the bundled catalog. The operator may use \`--catalog PATH\` to select a different local catalog.
- \`vestigia-manager install plan --root PATH --candidate-manifest PATH\` remains available for an explicit manifest override; compatibility is left unverified unless a catalog suite is selected.
- \`vestigia-manager manifest validate PATH [--root PATH]\` checks a v0.1 installation manifest and its managed-path boundary without changing files.
- \`python -m vestigia_manager\` works after installing the package. For local development, run \`python -m pip install -e .\` from this directory.

This is not yet an installer. It does not fetch component sources, create directories or environments, create or adopt Homes, write configuration, enroll accounts, start processes, or repair/update installations. The bundled catalog contains one development snapshot, not a stable release. Its exact commit and Runtime/MCP versions come from the reviewed source tree; its compatibility evidence covers only Windows with Python 3.11 and 3.14. Other platform/Python combinations remain blocked until the catalog records tested evidence. Free space is measured, but no artifact-size estimate is claimed.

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

The layout, discovery, catalog, and plan commands are descriptive and read-only. No entry is created by these slices. Discovery lists only top-level entry names and types; it does not read unknown file contents.

## Ownership boundary

The manifest records component versions and sources, managed environment paths, Home path references, deployment references, Runtime instances, and module selections. A manifest does not grant authority.

- Managed software may be replaced only by a future operation that identifies the managed paths and previews changes.
- Virtual environments are rebuildable; they are not the sole copy of durable state.
- Configuration is operator-owned and may contain sensitive settings. Preserve edits and keep secrets out of the manifest.
- Homes, Archives, databases, transcripts, and other resident data stay at their selected paths and remain outside software replacement.
- Credentials stay in the operating-system credential store or another separately approved store; the manifest records no secret values.
- Unknown or modified files must be preserved and surfaced for review by a future plan.

## Offline catalog and planning

\`\`\`powershell
vestigia-manager catalog list
vestigia-manager catalog list --format json
vestigia-manager install plan --root "C:\VESTIGIA" --suite "development-a4ab618" --format json
vestigia-manager catalog validate ".\suite-catalog.json"
\`\`\`

The bundled catalog is package data, so it remains available from an installed wheel with no network connection. Its contract is documented in [suite-catalog schema v0.1](../docs/operation-welcome-home/suite-catalog.v0.1.schema.json). Each suite records exact component versions, full immutable source pins, monorepo project paths, managed install paths, environment profiles, safe package-install method and extras, tested platform/Python pairs, and evidence. The v0.1 install method is a closed enum; the catalog cannot supply arbitrary shell commands. The current development suite is pinned to source commit \`a4ab6181202b2eafd97681674883da66ddced858\` and lists Runtime \`0.8.0.dev0\` with MCP Server \`0.10.0.dev0\`. It is not a stable channel recommendation.

Catalog validation rejects unknown fields, unsafe relative paths, credential-bearing or non-HTTPS URLs, non-full Git commits, invalid versions, duplicate IDs, mismatched environment references, and compatibility evidence that does not match the pinned source. A custom catalog is read from the path explicitly supplied by the operator; catalog validation and planning never contact the network.

Planning checks the host against catalogued test evidence. It reports the selected pins but does not verify network availability or acquire sources. The catalog currently leaves installation size unknown. Until a catalog estimate or operator threshold is supplied, planning reports that disk-size review is still required. A manifest override does not inherit catalog compatibility claims.

These commands do not create directories, install packages, fetch sources, enroll credentials, start processes, or write a manifest. Populated roots are preserved and directed to future adoption/repair work.

## Manifest validation

The v0.1 contract and JSON Schema live in [the Welcome Home contract](../docs/OPERATION_WELCOME_HOME_CONTRACT.md). A redacted software-only example is at [installation-manifest.software-only.example.json](../docs/operation-welcome-home/installation-manifest.software-only.example.json).

\`\`\`powershell
vestigia-manager layout --root "C:\VESTIGIA"
vestigia-manager manifest validate "C:\VESTIGIA\Config\installation.json"
\`\`\`

Validation rejects unknown fields and unsupported schema versions, checks IDs and cross-references, and rejects managed paths that are absolute, noncanonical, or resolve outside the selected root. External references must be explicitly tagged and absolute. When a manifest is outside the standard \`<root>/Config/installation.json\` location, pass \`--root\` explicitly.

The CLI never prints environment variables, credentials, provider settings, or message content.

## Next slices

- 2A.3b builds the transaction engine and safe staging.
- 2A.3c prepares environments, installs, and verifies components.
- 2A.3d handles recovery and acceptance tests.
- 2A.4 builds a friendly interface over the same management functions.
- 2A.5 performs clean-machine and operator acceptance, including Windows.
