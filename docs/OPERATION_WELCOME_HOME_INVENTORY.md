# Operation Welcome Home — Phase 0.1 inventory

**Status:** source and documentation inventory; ready for review  
**Repository revision reviewed:** `main` at `67c5ef4c14163fa5e25c259515886e47560d1902` (tree contained 548 entries)  
**Scope:** first-run setup, Runtime/MCP integration, modules, updater, launch, diagnostics and docs  
**Evidence labels:** **Source-confirmed** means present in the reviewed repository; **Operator-reported** means relayed from the Windows pilot; **Not verified here** means this session did not run that host/setup.

## Summary

The repository already has a useful beginner Runtime doorway, a separate Windows suite launcher, a generic Windows updater, and opt-in Mailroom, Porchlight and Lanternslide capabilities. These are real foundations for a guided suite, but they form separate journeys today.

The clearest current gap is **adoption and orchestration**: the suite script expects the operator to supply an existing home, Runtime environment file, and tunnel profile; the checked-in updater knows component roots and launcher paths but does not create homes, provision modules, configure profiles or prove a service became ready. There is no single packaged flow that discovers an existing installation, previews a preservation-safe plan, configures selected modules, and brings a private first turn online.

## Current user journey map

| Journey | Current entry point | What the source says |
|---|---|---|
| Start a local Runtime | [Runtime ELI5 setup](../VESTIGIA_Runtime/ELI5_SETUP.md), [Start VESTIGIA.cmd](../VESTIGIA_Runtime/Start%20VESTIGIA.cmd) | The batch file checks/creates the Runtime venv, validates imports, installs editable Runtime extras, and installs the sibling MCP source into that same interpreter when present. With no explicit command it starts the local web interface, using a remembered home when available. The guide says first-run web onboarding helps create a home and configure a provider. |
| Prepare/start a Runtime + MCP pilot | [Start-VESTIGIA-Suite.ps1](../Start-VESTIGIA-Suite.ps1), [root README](../README.md) | `-PrepareOnly` prepares environments. Starting requires an existing tunnel profile, Runtime home and Runtime env file. It prepares a distinct MCP venv, installs Runtime and MCP editable into it, checks source import origins, opens the tunnel launcher, and starts the selected Runtime interface. |
| Start the standalone MCP tunnel | [MCP tunnel batch file](../VESTIGIA_MCP_Server/Start%20VESTIGIA%20MCP%20Tunnel.bat), [MCP README](../VESTIGIA_MCP_Server/README.md) | Loads an optional ignored local sidecar and starts a named tunnel profile after checking Archive/state/profile settings. It contains operator-friendly defaults for a house deployment. Local secrets and tunnel profiles still need prior setup. |
| Update a set of installations | [Updater guide](../VESTIGIA_Updater/README.md), [instances.json](../VESTIGIA_Updater/instances.json) | Preview and apply launchers use configured component roots and launcher groups. Normal updates use a detected managed-file baseline; force mode replaces upstream-managed files after typed confirmation and backs up replaced files. Homes, env files, credentials, state, profiles, launchers and venvs are outside the update set. The sample config has one generic Runtime instance. |
| Enable Mailroom | [Mailroom guide](../VESTIGIA_MCP_Server/docs/MAILROOM.md) | Mailroom is opt-in per MCP deployment. A one-shot CLI enrolls Gmail or IMAP/SMTP; account enrollment and resident grants are separate. The default is an OS keyring, and the MCP deployment's account config plus grants control access. The Runtime must have its dedicated MCP deployment profile configured to discover/call mail tools. |
| Pair Porchlight | [Porchlight guide](../VESTIGIA_MCP_Server/docs/PORCHLIGHT.md) | An unpacked Chrome extension pairs with a loopback Python bridge. The operator configures the actual extension origin, loads the extension in Chrome Developer mode, and verifies the token/URL/origin in its settings. The MCP tunnel batch file does not start this bridge by default. |
| Use Lanternslide | [Lanternslide guide](../VESTIGIA_MCP_Server/docs/LANTERNSLIDE.md) | The feature is included in MCP and operates on explicit invocation. It reads bounded image metadata from configured Archive prefixes, stores its catalog/state under MCP state, and does not automatically retrieve images. Catalog export additionally requires Archive write grants and staged promotion. |
| Diagnose a Runtime home | [Runtime diagnostics guide](../VESTIGIA_Runtime/docs/DIAGNOSTICS_AND_RECOVERY.md) | `vestigia doctor` checks Runtime, Python, SQLite, schema, dependency and selected operation health. It can create a privacy-redacted local support bundle, which the operator is asked to review before sharing. |

## Component and interpreter map

| Component | Declared baseline in current `main` | Environment / dependency relationship |
|---|---|---|
| Runtime | `vestigia-runtime 0.8.0.dev0`, Python `>=3.11`; classifiers list 3.11–3.14 | Core plus `web-ui`, `discord`, `providers-anthropic`, `providers-gemini`, `tokens`, and `mcp-context` extras. The checked-in Windows Runtime launcher installs web UI and Discord extras together. |
| MCP Server | `vestigia-mcp-server 0.10.0.dev0`, Python `>=3.11`; classifiers list 3.11–3.14 | Core dependencies include MCP SDK, Pillow, and `keyring`. CLI entry points include `vestigia-mcp`, `pair-porchlight`, and `run-porchlight-bridge`. |
| Runtime MCP projection | Runtime `mcp-context` extra supplies MCP client SDK; MCP source is also installed into the Runtime interpreter by the Runtime batch launcher when a sibling checkout exists | Runtime's stdio client launches the MCP module with `sys.executable`. The dedicated Suite launcher also creates an MCP venv and installs both projects there. Therefore capability availability and credential backend availability must be checked in the *interpreter actually launching the MCP child*, not inferred from another venv or a global `pip`. |
| Updater | Standalone `VESTIGIA_Updater` scripts and Python module | Batch files call `py -3`; updater uses Python standard library (including `tomllib`), Git, and network access. The updater folder has no independent package/environment manifest. Its README does not state a precise Python minimum. |
| House Mechanic | Separate `VESTIGIA_House_Mechanic` package and host service | MCP integration is an optional loopback supervisor behind `VESTIGIA_MCP_HOUSE_MECHANIC_ENABLED`; deployment policy filters available mutations. It is not part of a basic local Runtime doorway. |

**Version/distribution note:** root README identifies Runtime and MCP on development versions `0.8.0.dev0` and `0.10.0.dev0`. It describes Runtime v0.7.0 as the last formally validated release milestone. The updater template currently targets a branch in its example config; no single stable suite installer/release artifact was identified in this inventory.

## Configuration and identity boundaries

1. A Runtime Home is selected by its configuration. Its stable resident ID is a separate value from the folder label; the Runtime passes the resident ID it reads from the Home as `--expected-mail-principal-id`.
2. For private stdio Runtime access, the MCP deployment profile needs its exact mail principal plus an absolute Mailroom account-config path. The Runtime's config points to that profile through its deployment-env setting. MCP validates required absolute live Archive and state paths and a deployment ID before loading the profile.
3. The MCP `.env.example` documents core MCP paths and optional features, but does **not** include the two Mailroom enable/principal settings. Mailroom documentation covers them in the dedicated profile instructions. This creates a discoverability gap during setup.
4. Shared Streamable HTTP has a distinct OAuth subject-to-resident mapping and capability ceiling. The HTTP config, deployment policy, capability grant and Mailroom mailbox resident grant are separate gates.
5. Credential entries are namespaced by deployment/account/generation/field in the OS keyring. The Mailroom documentation states that a shared OS user/keyring does not isolate mutually untrusted processes; separate deployment IDs alone are not an OS security boundary.
6. Porchlight pairing tokens, Lanternslide state, Mailroom bookmarks/drafts and other MCP state live under configured MCP state. Backups and migrations must treat these separately from Runtime homes and Archive content.

## Module status from source

- **Mailroom:** implemented and documented as experimental/opt-in. Gmail OAuth uses a temporary loopback flow and documented Google scopes; generic IMAP/SMTP uses TLS from connection start. The source includes account grant and send authorization surfaces. No production correspondence canary was performed here.
- **Porchlight:** implemented bridge + extension; pairing and extension loading are separate operator steps. Explicit resident sharing is the consent gate. Not part of the standard tunnel launch.
- **Lanternslide:** implemented as MCP tools with local catalog/annotation state. Explicit scan/search/deal/contact-sheet calls; scan completion and write grants are operator-controlled.
- **Voice transport:** repository contains a Runtime `experiments/voice_transport/` tree and test files. This inventory did not establish a supported installable module contract or a general public setup journey; classify as experimental pending a focused audit.
- **House Mechanic:** separate package/service with optional MCP connection and its own lifecycle/configuration docs. Setup is more than a package install and should be an advanced, deliberate module choice.

## Multi-instance reference topology

This is a **redacted conceptual map**, not a verified host topology:

```text
Operator-selected suite checkout / source
├── Runtime source + Runtime interpreter(s)
│   ├── Home A (stable resident ID A; env/config A)
│   └── Home B (stable resident ID B; env/config B)
├── Dedicated MCP Server source + MCP interpreter
│   ├── MCP deployment profile (Archive, state, deployment ID, enabled modules)
│   ├── Mailroom account registry + OS keyring references
│   ├── optional Porchlight bridge/token + extension
│   └── optional Lanternslide catalog/state
├── Tunnel client/profile (only when remote connection is explicitly selected)
└── VESTIGIA_Updater
    └── instances.json maps managed component roots to launch groups
```

**Current mismatch to resolve:** Runtime stdio projection executes under the Runtime interpreter; the standalone house MCP tunnel executes under the MCP interpreter. Mail credential setup, `doctor`, and runtime calls must use a consistent deployment ID and account config and must verify keyring accessibility from the consumer interpreter. The conceptual topology does not claim processes sharing one OS account are mutually isolated.

## Gaps by evidence and priority

### High — blocks the “click once, hand-holding” goal

- **Missing integrated first-run path (desired capability):** the Runtime local doorway exists, but suite launch still requires the operator to already know and supply a home, env file and tunnel profile. There is no reviewed source path that discovers/adopts an installation and takes a new operator through Runtime + MCP + selected modules end-to-end.
- **No guided adoption/plan preview across components (desired capability):** the updater provides a software update preview, but it does not configure profiles, provision module settings, import/adopt a home, or produce a suite-level preservation plan.
- **Module setup is spread across guides and interpreters (source-confirmed):** Mailroom CLI, Runtime profile, MCP account config/keyring, Porchlight extension pairing and Lanternslide config each have separate steps. No shared module catalog/health/repair front door exists in the reviewed paths.
- **Service readiness is not established by launcher success (source-confirmed):** updater reports that a launcher was opened while saying service readiness is unverified. First-run/repair needs a useful ready/degraded result from the actual child process.
- **External tunnel prerequisite (source-confirmed):** the MCP launcher expects a tunnel client binary at a versioned local path and a configured tunnel profile. The repository includes example sidecars, not the operator's private key/profile. How users obtain/verify the external executable is not integrated into the suite path.

### Medium — field friction and maintainability

- **Profile errors can be hard to diagnose (source + operator report):** explicit deployment-env parsing rejects missing required absolute paths and deployment ID. The operator reported receiving a nested task-group / connection-closed traceback during MCP tool discovery. Runtime `McpStdioClient.list_tools()` does not wrap that exchange in the same error conversion used by `call_tool()`. No Windows reproduction was performed here.
- **Mailroom discoverability (source-confirmed):** Mailroom env settings are absent from MCP `.env.example`; docs do explain them. Runtime and MCP deployment profiles are distinct, and user-facing setup must state which process reads each setting.
- **Dependency check is interpreter-sensitive (source-confirmed):** package metadata declares `keyring` in MCP core dependencies, and Runtime stdio launches using Runtime's Python. Setup/doctor should report package and import origin for each consumer environment. A current checkout that installs one editable tree into multiple venvs should make that relationship explicit.
- **Entry-point assumptions differ (source-confirmed):** Runtime batch launcher performs a Python >=3.11 check; suite script uses `py -3` for MCP venv creation and does not present the same friendly version check first.
- **Updater has strict preservation boundaries (source-confirmed, positive):** it updates a defined managed set, backs up changes and leaves homes, secrets, state, local launchers and venvs alone. Adoption must not mistake those intentionally excluded paths for stale code.
- **Updater has a best-effort process/readiness boundary (source-confirmed):** process inspection errors stop the run, running roots are skipped, but process detection is described as best-effort and service readiness is not tested after opening a launcher.
- **Developer checkout vs. installed source clarity (operator report + source-confirmed editable installs):** the operator reported one local launcher resolving/refreshing from an older developer checkout. Current tracked launchers install editable source in documented suite paths; this report does not establish the cause of the old local launcher's behavior. Future status output should show resolved import roots, source revision and target version.

### Lower / follow-up scope

- Root docs, Runtime ELI5, suite launcher, MCP docs and updater README describe different levels of setup; a single supported quickstart and an explicit compatibility matrix are missing.
- Runtime has documented Linux/macOS manual instructions, while the packaged cmd/updater/suite flow is Windows-specific. This is a documentation and acceptance target question, not evidence that the code cannot run elsewhere.
- Voice, optional local providers and multi-home MCP/Daemon-Bridge integrations need separate lifecycle/health classifications before appearing as beginner installer choices.
- The updater's example config shows one generic Runtime instance. Multi-instance paths are supported by configuration structure, but representative multi-home/MCP recovery acceptance was not performed in this inventory.

## Candidate follow-up issue breakdown

After this inventory is reviewed, Phase 0.2 should decide the suite manifest, compatibility rules and preserved-data contract. Candidate implementation work (separate issues after that decision):

1. **Preflight and diagnostics:** stable checks for source/import location, Python version, profile schema, home ID, deployment ID, provider/module readiness; concise MCP child failure summary with safe detailed diagnostics.
2. **Windows install/adopt preview:** a guided entry that detects prerequisites and existing roots, previews writes and preservation paths, and resumes safely after cancellation.
3. **Module provisioner:** per-module prerequisite/config/health/disable flow; start with Mailroom read-only and explicitly opted-in Porchlight/Lanternslide.
4. **Updater lifecycle:** coherent version/source targeting plus readiness and tested rollback, retaining current conservative force and preservation contract.
5. **Independent acceptance:** clean Windows VM, adopted legacy install, offline/provider failure, missing optional dependencies, multiple homes, interrupted update and recovery; add Unix checks for the documented manual path where maintainable.

## Verification limits

This was a static read of GitHub `main` and public project docs/source at the revision above. It did not access the operator's Windows disk, inspect private installation files, run CI, launch a Runtime/MCP process, test OAuth, contact a mailbox, run the updater, or verify a live Porchlight/Lanternslide setup. The reported setup failures are labeled as operator reports; reproduce only in a synthetic fixture or with an explicitly authorized canary. No personal paths, account identifiers, credentials or message content are included.
