# Operation Welcome Home — Slice 0.2 contract

**Status:** accepted architectural baseline for implementation; each implementation slice must preserve these ownership and safety boundaries  
**Tracking:** [Slice 0.2 issue #186](https://github.com/ThorsDecree/eldritch-collab/issues/186)  
**Parent:** [Operation Welcome Home](WELCOME_HOME_ROADMAP.md)

## Decisions carried into this draft

1. **The operator chooses the installation root.** The manager owns the standard relative software layout beneath it.
2. **The manager does not need to support arbitrary piecemeal Runtime/MCP software locations.** A legacy checkout can be backed up and imported into a clean managed installation.
3. **Durable data can stay elsewhere.** A home or Archive may remain at its existing operator-selected path; using a default under the managed root is optional.
4. **Software and authority stay separate.** A manifest can describe deployments and configuration references, but cannot become the source of resident identity, mailbox grants, HTTP principals, Runtime capabilities or Archive permissions.
5. **This is an implementation baseline, not an installer.** Slice 2A.1 adds a read-only consumer of manifest v0.1; install, configure, and recovery operations remain later work.

## Standard managed layout

The operator selects a writable root. The manager creates and maintains these relative locations:

```text
<chosen-install-root>/
  Manager/                  manager app, updater, diagnostic tools
  Runtime/                  Runtime application and its managed environment
  MCP_Server/               MCP Server application and its standalone environment
  Modules/                  only separately packaged add-ons
  Config/
    installation.json       machine-local manifest
    deployments/            deployment profiles and references
    modules/                module configuration references/settings
  Data/
    Homes/                  optional default location for resident homes
    MCP/                    optional default MCP state
  Recovery/
    transactions/           interrupted-operation records and rollback material
    backups/                operator-selected backups
  Logs/                     bounded, privacy-filtered operational logs
  Start VESTIGIA.cmd        optional manager-owned entry point
```

These names form the v0.1 managed layout. The root itself may be on any supported local volume the operator can write. Internal paths are relative to the root, use forward slashes in the manifest, and may not escape it through `..`, junctions, symlinks or Windows reparse points. A manager operation that encounters an unsafe path stops and explains which item needs review.

Homes, Archives and other resident-owned files can use `Data/` defaults or an explicit external absolute path. Their external location does not make the Runtime or MCP software layout arbitrary. A future separately distributed module may live beneath `Modules/<module-id>/`; current Mailroom, Porchlight and Lanternslide code is supplied by MCP and must not be copied into that folder as if it were a separate package.

`Config/` and `Data/` are private machine-local material. Deployment profiles can contain sensitive environment settings, so the manager must apply user-only access controls where the platform supports them. The manifest contains no credential values. A generated root launcher is manager-owned only while it matches the version/hash the manager wrote; modified or unrecognized launchers are preserved and shown in the plan.

## Installation manifest

The manifest is a machine-local description of the installation the operator intends to manage. Its schema is explicitly versioned. The v0.1 contract is:

- [Manifest schema v0.1](operation-welcome-home/installation-manifest.v0.1.schema.json)
- [Illustrative configured example](operation-welcome-home/installation-manifest.example.json)
- [Software-only example](operation-welcome-home/installation-manifest.software-only.example.json)

The examples pin development source to an immutable commit. They are illustrative; they are not a claim that development builds are the right install for a general user. A software-only state includes the Runtime and MCP Server components and at least one environment containing both, while `homes`, `deployments`, `runtime_instances`, and `module_selections` may be empty. Installing software does not create a Home or configure a deployment.

### Manifest owns

- Installation ID and selected release channel.
- Managed component IDs, component kinds, exact selected versions, immutable release digest or full Git commit, and managed relative installation paths.
- Environment paths and the packages/components each environment must be able to import.
- Home IDs and path references, keeping a home ID distinct from any resident ID.
- Runtime instance links among environment, home, interface and optional MCP deployment.
- MCP deployment profile/state references and chosen module setup.
- Whether a Runtime is configured to start at sign-in, defaulting to false.

### Manifest does not own

- Secret material, OAuth tokens, API keys or passwords.
- Mail account grants, OAuth subject mappings, Runtime capability policy, Archive write policy, or resident consent.
- The contents or authority of a Home, Archive, or mailbox.
- Observed process health. The manager measures actual package/import/runtime state and reports it separately.

An optional `expected_resident_id` is a preflight assertion read against the selected Home. It is never used to create a resident, select one by folder name, or grant access. Home IDs are manager-local handles, not resident identities.

Path references have two forms:

- `managed`: a root-relative location subject to the managed layout and traversal checks.
- `external`: an absolute operator-selected path, permitted for Homes, Archives and explicitly external state/config. It is never silently rewritten or moved.

The manager validates cross-references (component IDs, environment IDs, home IDs and deployment IDs) before any mutation. Unknown fields or unsupported major schema versions fail closed for writes and leave the manifest untouched. A future schema migration must preview changes and preserve the original file.

## Component and environment compatibility

Runtime and MCP versions are independently versioned. Matching version numbers are not a compatibility rule. A manager release catalog must list tested compatible component tuples and platform/Python combinations; the local manifest records exact chosen component versions.

- A stable/preview release source must identify an immutable artifact and its SHA-256 digest.
- A development source must identify a full commit SHA. A floating branch name such as `main` is not a reproducible install target.
- The manager resolves the component tuple against its compatibility catalog before installation/update. If no compatible tuple is listed, it explains the mismatch and stops.
- Rollback selects a previously recorded compatible tuple. It cannot assume a data migration is reversible.
- Current package metadata declares Python `>=3.11` and lists classifiers through Python 3.14. That is not, by itself, proof that every component tuple works on each version. The managed installer must publish a tested matrix before presenting versions as supported.
- Windows is the first managed-installer target. Existing component manual paths on macOS/Linux remain separate claims until the manager has acceptance evidence for those platforms.

### Two MCP environments are intentional

The current integration has two distinct Python consumers:

1. A private Runtime stdio MCP child starts through Runtime's `sys.executable`. Its environment must contain the MCP SDK, MCP package and any credential backend that its configured features require.
2. A standalone/house MCP process uses its own MCP environment.

The example manifest represents both environments: the Runtime environment contains the Runtime and MCP packages for the private stdio child; the standalone MCP environment contains the MCP package for its own service. Setup checks the actual interpreter and import origin for each path. A successful global `pip`, a different venv's `mail doctor`, or `--help` alone is not proof that the consumer can resolve a credential or launch its intended package.

## Data ownership and preservation

| Class | Examples | Contract |
|---|---|---|
| Managed software | Manager, Runtime, MCP Server, separately packaged modules | Update only paths explicitly owned by the selected release/manifest. Verify source/artifact and component compatibility before apply. |
| Rebuildable environment | Python virtual environments, package caches | May be recreated by install/repair. Never use it as the only backup of durable state. |
| Operator configuration | Manifest, deployment profile, module settings, launcher preferences | Preview edits; protect files; keep secret values out of the manifest. Preserve unrecognized or operator-edited files for review. |
| Resident-owned data | Homes, SQLite databases, private journals/transcripts, artifacts | Preserve by default. Software update does not write, move or delete it. Migration is a separate explicit operation. |
| Archive | Live Archive or snapshot | Preserve and address by reference. Never treat as replaceable software or infer consent to rewrite it. |
| Secrets | OS credential store items, provider keys, OAuth client material | Never include values in manifest, logs or ordinary support bundle. Check references locally; relink/re-enroll when the original store/user is unavailable. |
| Unknown/unmanaged files | Local additions, custom scripts, unknown directories | Do not overwrite or delete. Report exact paths and ask for a reviewed disposition in a future UI. |

Backups are a separate operation with a previewed scope. Before copying resident data, the manager lists selected Homes, Archives, state databases, config files, sizes and destinations. Credential values are excluded. A backup must say what was omitted and must not claim encryption unless it can verify the encryption mechanism. Portable backup encryption and key recovery remain an implementation decision; until settled, the manager should keep backup local and require explicit review before externalizing it.

An interrupted update must leave either the previous managed component usable or a durable recovery record and a clear repair path. Unknown data is not a rollback target. Before a data/schema migration, create the separately scoped backup required for that migration. Reinstalling older software alone is not represented as undoing a forward data migration.

## Migration from a legacy installation

The supported manager migration shape is **export, install clean, import, validate, cut over**:

1. Inventory the source installation read-only. Identify homes, Archive roots, MCP state, profiles, module state, secret references, launchers and software sources without assuming their current relative layout is canonical.
2. Show an export plan with included/excluded items and destination. Back up selected durable state and preserve the existing installation until validation succeeds.
3. Install software under the chosen root using the standard layout and a manager-approved component tuple.
4. Import or attach Homes, Archives and selected state. The operator may keep them at existing paths; copying/moving a Home is never required to standardize software.
5. Recreate deployment profiles from reviewed nonsecret settings. Resolve credentials from the same OS user/store when still available; otherwise ask for re-enrollment or reconnection. Never export or guess credential values.
6. Verify Home integrity, actual resident IDs, MCP imports/dependencies, permissions, module configuration and real service readiness. Show differences and test results before cutover.
7. Keep the old install as a reversible fallback until the operator accepts the new one. Only then may a separately confirmed cleanup remove old software; data and secrets require their own disposition.

No automatic discovery or in-place management of arbitrary legacy Runtime/MCP locations is required. A migration tool may read a known legacy format only when it has an explicit versioned importer and an operator-approved source. Unknown layouts are left untouched and documented.

## Lifecycle operations and health

The same manager service layer should back a click-friendly UI and the supported CLI. The front door may hide flags; it must not provide a second route around validation or policy.

| Operation | Expected behavior |
|---|---|
| Install | Preview root, components, environments, downloads and writes; verify the chosen compatible release; create managed directories; report completion or a resumable failure. |
| Configure | Validate referenced paths and required values; route secrets through an approved OS store; preview changes to profile files. |
| Start / stop / restart | Start only manifest-selected instances, track child ownership, check actual readiness, and stop gracefully. Never kill unrelated processes by name. |
| Update preview / apply | Preview exact current and target source/version, changed paths, dependency/environment impacts, preserved paths, backup/rollback plan. Apply is a separate explicit operator action. Launching a Runtime never performs an update. |
| Repair | Reconcile managed software/environment with manifest and compatibility catalog. Leave user data and unknown paths alone. |
| Recover | Read the durable transaction record, offer the recorded resume/rollback action, and report any step that needs operator intervention. |
| Uninstall | Default removes managed software only. Config, Homes, Archives, MCP state and OS credentials remain. Removing data or revoking external credentials is a separate reviewed action. |

Use these user-facing states:

- `not-installed`: required software is absent.
- `stopped`: installed and configured, not currently running.
- `disabled`: operator deliberately disabled this component/feature.
- `needs-setup`: prerequisites or required configuration are missing.
- `starting`: start was requested; readiness is not established yet.
- `ready`: the actual process responded to its local readiness check.
- `degraded`: the main service works with a specific optional feature unavailable.
- `failed`: an operation failed and has a typed error plus next safe action.
- `recovering`: an interrupted transaction is being resumed or rolled back.
- `unknown`: insufficient evidence to assert another state.

A process existing or a console opening is not `ready`. Offline checks (paths, schema, interpreter, package/import origin and dependencies) are separate from explicitly requested live checks (provider, mailbox, tunnel, browser extension). Live checks must name their external effect before they run. Optional module failure should identify that module without masking base Runtime readiness.

## Acceptance gates for the next implementation slices

- A clean install root has one deterministic relative software layout regardless of the external location of Homes/Archives.
- A manifest validator rejects path traversal, duplicate IDs, unresolved references, unsupported schema major versions, floating release refs and incompatible component tuples before writes.
- A simulated update cannot modify data paths or unrecognized files.
- An interrupted install/update leaves a previous version or a clear durable recovery record.
- A same-user OS keyring reference is treated as a reference to verify, never as a portable credential backup.
- Runtime stdio and standalone MCP checks prove the package import origin and dependency availability in both actual interpreters.
- Health reports distinguish process running from application ready.
- Uninstall preview makes retained data/config/secrets visible and defaults to software-only removal.

## Open decisions to settle before implementation

1. Exact root folder spelling and whether a root launcher is required in the first Windows package.
2. Windows installer/bootstrap mechanism and where its own temporary/cache files live.
3. Final tested Python/component compatibility catalog and the initial release tuple.
4. Which backup scopes are included by default, how portable backup encryption and key recovery work, and how large Archives are handled.
5. How providers/secrets are entered in a click-only flow and which credential stores are supported on the first platform.
6. Exact Windows process/readiness probes for Runtime, MCP tunnel client, Porchlight bridge and optional module services.
7. Whether development-channel installs are available to ordinary users or only through an advanced switch.

These decisions do not change the accepted structural boundary: the manager controls software layout under the selected root, while resident data can remain independently located and preserved.
