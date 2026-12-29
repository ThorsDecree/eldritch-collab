# Operation Welcome Home — suite installation and ergonomics roadmap

**Status:** Phase 0 and Phase 1 through 1C.3, 2A.1–2A.4d, 2A.5a, 2A.5b.1–2A.5b.2, 2A.5b.3a–3c, and 2A.5c.1–2A.5c.2b are merged to `main`; the reusable 2A.5c.3a rehearsal kit is merged. The operator reports a successful software-only Windows Sandbox installation. Slice 2A.5c.3c is active under [issue #229](https://github.com/ThorsDecree/eldritch-collab/issues/229); formal path-free receipt reconciliation and independent operator acceptance remain open.  
**Scope:** Runtime, MCP Server, optional modules, and operator lifecycle tooling.  
**Relationship to [repository roadmap](ROADMAP.md):** cross-component operational confidence and distribution track, not a change to component release numbering or the resident capability contract.

## North star

> Click this. It will hold your hand from there.

Someone with an ordinary computer and no experience with Git, Python, environments, or MCP should be able to install VESTIGIA, create or adopt a resident home, choose a provider, and have a private first conversation without a maintainer present. They should be able to add a module later, understand what permissions it needs, update and recover their installation, and leave with their home intact.

Ease of use is not increased authority. A resident home, its Archive, identity records, history, private files and permissions belong to the people operating and inhabiting it; the software is replaceable.

## Starting evidence and constraints

- [Runtime beginner guide](VESTIGIA_Runtime/ELI5_SETUP.md) and its `Start VESTIGIA.cmd` already provide a local-web-first path. [Suite pilot launcher](Start-VESTIGIA-Suite.ps1) already prepares two environments and accepts an existing home, environment and tunnel profile. Reuse these routes rather than create a second independent setup system.
- [Mailroom PR #182](https://github.com/ThorsDecree/eldritch-collab/pull/182) and [updater template PR #183](https://github.com/ThorsDecree/eldritch-collab/pull/183) are merged as of this planning checkpoint. Their scope and the current source, rather than their PR numbers, determine implementation compatibility.
- December operator field reports: older editable source/install paths and a launcher pointing at the wrong repository context complicated upgrades; managed-tree baseline detection halted where installed sources varied; standalone MCP profiles were missing required paths/IDs; a resident slug differed from the home folder name; MCP stdio startup failures were surfaced as opaque task-group/connection-closed errors; the Runtime interpreter needed its own credential backend dependency. Gmail OAuth enrollment initially returned a 403 until the provider data-access configuration was corrected. The operator subsequently reported a successful private inbox read. These are field observations to reproduce, not proof of universal failure or complete acceptance.
- [Mailroom](VESTIGIA_MCP_Server/docs/MAILROOM.md) is opt-in; provider scopes, account grants, invocation identity, send policy and Runtime/HTTP capability policy remain independent. OS credential references and separate deployment IDs alone do not create an OS security boundary. Do not claim isolation between mutually untrusted processes under the same user account.
- Windows is the first distribution and adoption target, reflecting the existing scripts and pilot deployments. Preserve documented macOS/Linux manual paths and keep the underlying lifecycle logic portable where practical.
- No changes to live installations, identities, permissions or external accounts are authorized by this planning document. No dates or release version are promised.

## Operator experience

1. Open a release package, choose **Set up new home** or **Adopt existing installation**.
2. Choose a location, resident/home identity (or select existing), provider (hosted or local), and preferred doorway. Explain external credentials, API costs and local-provider tradeoffs before connecting anything.
3. Review a plain-language installation plan: what gets installed, paths, services and optional connections. Install prerequisites only with explicit approval; validate the actual interpreters and package versions.
4. Open a private localhost conversation after an actionable health check. Discord and remote access are optional, not prerequisites. Provider setup that is not ready may be saved and resumed.
5. Add modules via a guided setup/repair flow; choose accounts and scopes separately. One optional failure should not prevent ordinary local conversation.
6. Return to one familiar launcher: start, stop, restart, check status, update, diagnose, manage modules and export a backup. Advanced CLI/config access remains available.

## Architectural working agreement

- One versioned, machine-local installation manifest records intended component sources/releases, interpreters, homes, deployment profiles, module selections and launcher instances. It references secrets rather than containing them. Validate schema and paths; do not infer a resident ID from a directory/display name.
- Distinguish managed code from durable homes, Archive, state, databases, secrets, provider credentials, operator scripts and intentional overrides. No destructive defaults or silent path relocation.
- Keep install, configure, repair, update and launch distinct operations, even if a single front door exposes all of them. A routine launcher must not fetch or reinstall source behind the operator's back.
- Use explicit component compatibility/release metadata. Detect the effective interpreter, import origin, source revision, dependency health and transport rather than trusting a label or a successful --help.
- Keep private Runtime stdio and shared tunnel/HTTP deployment profiles distinct. Remote access, Archive writes, mailbox sending, voice, bells and host development powers remain off until deliberately configured and authorized.
- Keep one authoritative validation and permission path for GUI, CLI and automated setup. Module metadata describes prerequisites, effects, configuration, health check and lifecycle; it cannot mint or bypass permissions.
- **The Walk Away and Make a Sandwich Doctrine:** interruptions and restarts preserve enough evidence for the operator to return later; continuity is not consent. Never retry, resume, finalize, roll back, clean up, or start services automatically. Every effect needs a current preview and separate explicit confirmation. Preserve ambiguous ownership for manual review.
- Redact support output by default: no tokens, API keys, OAuth refresh tokens, raw message content, private transcripts or database dumps. Offer local review before sharing. Preserve existing audit and receipt contracts.

## Phased execution

Every phase is planned. Open and discuss a focused issue before its implementation per the repository roadmap; split into reviewable PRs with explicit acceptance evidence. Do not mark a phase complete merely because a unit test passes.

### Phase 0 — Inventory and contracts

- **0.1 Inventory:** map existing entry points, install/update scripts, launchers, docs, package extras, dependencies, service topology and supported configuration. Record source vs. installed evidence separately; map actual field-reported failures to reproductions and existing tests. Produce a redacted sample multi-instance topology.
- **0.2 Contract:** propose the versioned manifest/schema, standard managed software layout beneath an operator-chosen root, managed vs. preserved data rules, component compatibility, interpreter environments, adoption/rollback invariants and lifecycle/health vocabulary. The current draft and illustrative artifacts are in [the Slice 0.2 contract](docs/OPERATION_WELCOME_HOME_CONTRACT.md), [manifest schema v0.1](docs/operation-welcome-home/installation-manifest.v0.1.schema.json) and [example manifest](docs/operation-welcome-home/installation-manifest.example.json), tracked by [issue #186](https://github.com/ThorsDecree/eldritch-collab/issues/186). This is a proposal for review, not an implementation contract yet.
- **Exit:** reviewed inventory and contract, agreed first-install path, documented boundaries/non-goals, actionable issue backlog. No live mutations necessary.

### Phase 1 — Housekeeping and diagnostics foundation

- **1A Packaging/config:** make examples complete and current, identify correct config context, reconcile optional extras and interpreter-specific MCP/keyring dependencies. Preserve existing CLI compatibility. Document profile precedence and required absolute paths.
- **1B Preflight:** validate selected home's exact resident ID, bound principal, deployment ID, state location, transport, package imports/dependencies and module settings before launch. Distinguish missing/invalid profile from permission denial, missing dependency, provider failure and connection loss. Capture bounded, sanitized child-process diagnostics, including useful leaf causes of exception groups.
- **1C Docs:** unify beginner/setup/doctor routes; provide short repair recipes and copyable safe diagnostic commands, including OAuth scopes and why enrollment and grant are separate.
- **Exit:** synthetic versions of field failures produce actionable next steps; no secret-bearing stderr, no identity/grant fallback, no unrelated capability disablement.

### Phase 2 — Guided installer and adoption

- **2A Fresh install:** Windows-first click-to-open bootstrap with one management core beneath CLI and future local graphical UI.
  - Manager implementation entry point: [VESTIGIA Manager foundation](VESTIGIA_Manager/README.md).
  - **2A.1 Manager foundation:** package, CLI entry point, standard managed layout, versioned manifest validation, explicit software/data/authority ownership, and a valid software-only state before Homes exist.
  - **2A.2 Discovery and plan:** read-only host/platform, Python, Git, disk, path-permission, existing-root and conflict discovery; render human-readable and JSON installation plans from one shared model. Require explicit immutable candidate sources, report compatibility and artifact-size uncertainty, and do not fetch or invent pins. Tracked by [issue #199](https://github.com/ThorsDecree/eldritch-collab/issues/199).
  - **2A.3a Catalog and source resolution:** validate a local, versioned suite catalog with exact component pins, declarative environment recipes, tested compatibility evidence, and honest disk-size reporting. Keep development and stable channels distinct; do not fetch anything. Tracked by [issue #200](https://github.com/ThorsDecree/eldritch-collab/issues/200).
  - **2A.3b Source acquisition and staging:** revalidate a saved suite plan, acquire exact Git commits or digest-pinned HTTPS artifacts, reject unsafe archive content and platform collisions, verify package metadata, and leave durable transaction receipts. Tracked by [issue #201](https://github.com/ThorsDecree/eldritch-collab/issues/201).
  - **2A.3c Installation execution:** prepare environments at their final paths, install selected components, verify imports, and commit the manifest only after success. Tracked by [issue #202](https://github.com/ThorsDecree/eldritch-collab/issues/202).
  - **2A.3d Recovery and acceptance:** inspect and safely resume/finalize/roll back interrupted transactions; classify stale locks conservatively; test interruptions, repeat runs, conflicts, venv symlinks, and Windows reparse-point boundaries. Tracked by [issue #204](https://github.com/ThorsDecree/eldritch-collab/issues/204).
  - **2A.4 Guided installer interface:** build the friendly wizard over the same management core.
    - **2A.4a Read-only local UI shell:** package a loopback-only, foreground browser interface for catalog and standard layout preview, with an ephemeral session token, no external assets, and no write actions. Tracked by [issue #206](https://github.com/ThorsDecree/eldritch-collab/issues/206).
    - **2A.4b Guided read-only planning:** connect destination and bundled-suite selection, truthful preflight guidance, and browser plan export to the shared discovery and planner. A blocked plan cannot be exported for acquisition. Tracked by [issue #208](https://github.com/ThorsDecree/eldritch-collab/issues/208).
    - **2A.4c Guided execution:** add explicit source-acquisition confirmation after plan review, then receipt-backed progress and a fresh install-effects preview with a separate installation confirmation. Keep operation IDs idempotent across browser refresh, use the existing transaction functions, and preserve safe receipts on failure. Do not configure resident Homes, providers, credentials, or background services. Tracked by [issue #210](https://github.com/ThorsDecree/eldritch-collab/issues/210).
    - **2A.4d Completion and recovery UX:** discover durable transactions from a bounded read-only scan after Manager restart; reattach to verified, staged, interrupted, failed, or ambiguous states without browser state; show completion facts from the validated software manifest and receipts; offer only recovery actions authorized by the existing inspector; preview and revalidate each action before explicit confirmation; leave blocked/unsafe states untouched and explain next steps. No automatic retry, resume, rollback, cleanup, or service start. Tracked by [issue #211](https://github.com/ThorsDecree/eldritch-collab/issues/211).
  - **2A.5 Fresh-install acceptance:**
    - **2A.5a Offline acceptance harness:** exercise the shared fresh-install flow through CLI and guided UI API using disposable synthetic Runtime/MCP sources; compare normalized evidence; preserve external Home and credential fixtures; emit a redacted versioned report. No real network, credentials, resident data, or service starts. Tracked by [issue #212](https://github.com/ThorsDecree/eldritch-collab/issues/212), merged.
    - **2A.5b Failure matrix:**
      - **2A.5b.1 Controlled catastrophe:** inject deterministic source/network loss, partial download interruption, insufficient-space preflight, and environment-preparation interruption. Check durable transaction evidence, safe preflight blocking, partial archive cleanup, and preserved external Home/credential fixtures. All effects stay synthetic. Tracked by [issue #213](https://github.com/ThorsDecree/eldritch-collab/issues/213), merged.
      - **2A.5b.2 Transaction integrity and recovery:** exercise fresh-process receipt rediscovery and resume, duplicate guided confirmation, stale-preview rejection, unrelated-file preservation, ambiguous environment ownership, and safe recovery boundaries. Emit path-redacted reports using `docs/operation-welcome-home/transaction-acceptance-report.v0.1.schema.json`. Tracked by [issue #215](https://github.com/ThorsDecree/eldritch-collab/issues/215), merged.
      - **2A.5b.3 Actual browser acceptance:** exercise rendered controls and visible failure/recovery behavior through browser interactions.
        - **2A.5b.3a Rendered browser harness:** run the guided happy path in Chromium against the packaged Manager UI and real loopback server, with only source acquisition and environment preparation replaced by deterministic synthetic effects. Preserve external Home and credential fixtures and emit a path-redacted browser acceptance receipt. Tracked by [issue #217](https://github.com/ThorsDecree/eldritch-collab/issues/217), merged.
        - **2A.5b.3b Browser failure presentation:** carry disk-space blocking, network loss, interrupted pinned-source download, and environment-preparation interruption through rendered controls and visible guidance. Keep durable failure evidence, prohibit unconfirmed continuation, preserve Home and credential fixtures, and emit a path-redacted browser failure receipt. Tracked by [issue #219](https://github.com/ThorsDecree/eldritch-collab/issues/219), merged.
        - **2A.5b.3c Browser recovery and rediscovery:** exercise explicit safe recovery previews, confirmation, stale-state handling, Manager restart, and receipt rediscovery in the rendered browser. Keep ambiguous ownership in manual review, preserve external fixtures, and emit a path-redacted browser recovery receipt. No recovery action starts automatically. Tracked by [issue #221](https://github.com/ThorsDecree/eldritch-collab/issues/221).
    - **2A.5c Windows bootstrap and clean-machine acceptance:**
      - **2A.5c.1 The front door:** package the exact Manager wheel, source commit, SHA-256, and double-click entry point as a retained CI artifact. Discover supported Python and Git, ask before installing the Manager into an isolated location, and hand off to the foreground local UI. Preserve interruption evidence and unrelated destinations. Tracked by [issue #222](https://github.com/ThorsDecree/eldritch-collab/issues/222).
      - **2A.5c.2 Packaged bootstrap acceptance:**
        - **2A.5c.2a Connect the front door:** consume the exact Windows bootstrap artifact from the same CI run, install its wheel into a temporary isolated Manager, drive the real packaged UI in Chromium through synthetic plan/acquire/install, then restart the Manager and rediscover receipt-backed completion. Keep source and environment test seams inside the test child process; preserve Home and credential fixtures; emit a path-redacted receipt tied to source commit, package version, and wheel digest. Tracked by [issue #223](https://github.com/ThorsDecree/eldritch-collab/issues/223). This proves the packaged distribution-to-browser connection, not clean-machine or novice acceptance.
        - **2A.5c.2b Bootstrap resilience:** run the actual PowerShell entry point with missing Python and Git, a changed wheel checksum, an incomplete bundle, controlled virtual-environment interruption, verified repeated launch, ambiguous existing files, and declined confirmation. Check actionable durable receipts and preserve Home, credential, partial-environment, and unknown-file fixtures. Retain a path-redacted report tied to the exact artifact under [bootstrap-resilience-report v0.1](docs/operation-welcome-home/bootstrap-resilience-report.v0.1.schema.json). Tracked by [issue #225](https://github.com/ThorsDecree/eldritch-collab/issues/225).
      - **2A.5c.3 Clean Windows dress rehearsal:**
  - **2A.5c.3a Reusable rehearsal kit:** retain the exact bootstrap artifact with a whole-ZIP SHA-256 sidecar and same-run provenance; provide a no-Python PowerShell verifier/receipt initializer, Windows Sandbox configuration, disposable-VM route, prerequisite guidance, and path-free field receipt schema for the nine acceptance steps. Preserve only a dedicated read-only artifact input and separate evidence output folder. Tracked by [issue #227](https://github.com/ThorsDecree/eldritch-collab/issues/227). This prepares the field run but does not claim it passed.
  - **2A.5c.3b Clean-machine field run:** the operator reports a successful software-only installation in Windows Sandbox using the 2A.5c.3a artifact. The supplied screenshot shows the Manager installation summary and receipt references, and the operator reports that no resident Home, provider, credentials, deployment, or service was configured. The operator identified two friction points: manually copying the source commit into the verifier and installing Python versions from the CLI. The path-free nine-step receipt has not yet been reconciled, so this is an operator report rather than a completed formal acceptance record.
  - **2A.5c.3c Evidence reconciliation and front-door vNext:** remove the manual commit prompt while retaining provenance and digest checks; add a consent-gated prerequisite helper for Python 3.11/3.14 and Git where the host provides a safe install route; document the Sandbox fallback; update the field record and acceptance limits. Tracked by [issue #229](https://github.com/ThorsDecree/eldritch-collab/issues/229).
    - **2A.5d Ergonomics and acceptance closure:** apply dress-rehearsal findings to wording, clicks, accessibility, status, and recovery. Invite an independent volunteer to complete a software-only installation without maintainer narration where available.
- **2B Onboarding:** guide home creation/import, hosted/local provider selection, private browser test; explain provider costs and data boundaries. Discord setup optional, guided and testable.
- **2C Adopt:** discover legacy checkout, ZIP-style and component-only installations without guessing desired source; preview/confirm adoption, protect existing paths and data, back up before any migration, keep unknown files for review. Do not require moving a working home or Archive.
- **Exit:** clean Windows VM and legacy fixture can reach first private turn from a guided flow; repeated installer run is idempotent; cancellation leaves a recoverable state.

### Phase 3 — Module provisioning and ergonomics

- **3A Module catalog:** describe availability, dependencies, compatible release, explicit configuration, data/effects, health and install/disable/repair behavior. Suggested initial choices: baseline Runtime, dedicated MCP, Mailroom, Porchlight, Lanternslide; add Discord voice, GameTable and House Mechanic only as supported/selected. Do not implicitly expose a development door or tunnel.
- **3B Mailroom:** guide Gmail desktop OAuth or IMAP/SMTP enrollment, explain provider settings and scope ceilings, use OS credential store, verify in the actual consuming interpreter, derive/display trusted resident ID, show account grants and ask for separate approval. Handle 403 with bounded actionable diagnosis rather than blame or generic failure. Read-only smoke first, explicit separate send/flags/draft policy and optional bells. Separate per-deployment credential enrollment where chosen; explicit sharing only, no accidental cross-resident access. No plaintext fallback without informed opt-in. Address credential resolution/isolation via threat-model review, not namespace renaming alone. Improve discoverability of available mail actions, paging, bookmarks and continuations; surface size ceilings and useful alternatives instead of silently truncating.
- **3C Porchlight / Lanternslide:** guided pairing, loopback port/origin/token validation and extension instructions for Porchlight; model/provider configuration, capability and health check for Lanternslide. Preserve consent to share and existing Archive write scopes. Optional-module faults are visible and recoverable.
- **Exit:** opt-in setup succeeds with explicit least privilege, negative tests deny unrelated principals and disabled modules, provider failure does not break base Runtime. Test outbound effects only with dedicated test accounts and separate approval.

### Phase 4 — Updater and recovery

- **4A Baselines:** build on merged updater template, inventory tracked vs. unmanaged files and revisions; explicit version/channel/source, dry-run diffs and collision explanations.
- **4B Transactions:** avoid running processes, path/alias collisions, reparse-point escapes and concurrent updates; stage, verify, snapshot managed files and relevant migration data, switch safely, validate dependencies and imports, retain rollback metadata. Handle power loss/interrupted writes, unavailable network and mismatched dependencies.
- **4C Force and adoption:** retain force preview + typed confirmation; narrow replacement of upstream-managed paths, no inferred deletion of unknown/local-only files, no bypass of running-process, safety or dependency/recovery checks. Never use a force option to silently overwrite a home, state or credentials. Provide recover/rollback path; incompatible data migrations require backup/restore rather than pretending code downgrade is sufficient.
- **Exit:** dry-run and rollback tested on clean, drifted, mixed-version, locked-file and interrupted Windows fixtures; prior homes/state/config/unmanaged files preserved. Confirm source did not revert on next launch.

### Phase 5 — One-click launcher and multi-instance care

- **5A Lifecycle:** manifest-driven start/stop/restart/health with explicit dependency order, actual readiness, bounded delays, port conflict detection, managed process ownership and graceful stop. Do not kill unrelated services by process name.
- **5B Operator front door:** shortcut with start selected/all, status, update preview/apply, repair, module selections and recovery, no surprise network installs. Distinguish disabled, unconfigured, degraded, and healthy; let one unavailable optional module or instance fail independently.
- **5C Recovery:** explicit opt-in start on sign-in and restart/backoff policy for outage recovery; confirm actual readiness after interruption, avoid duplicate instances. Support standalone house MCP and many private Runtime/MCP profiles without changing existing paths.
- **Exit:** repeat start is safe; six-plus representative instances can be independently started/stopped, updated and restored in a fixture; simulated power interruption does not corrupt preserved data or start duplicates.

### Phase 6 — Diagnostics, support and everyday usability

- **6A Suite doctor:** readable summary plus machine-readable report for version/import source, config/identity, privilege, dependency, transport, module health, state and services. Separate cheap/offline checks from explicit live tests. Include next safe action.
- **6B Guided repair:** link doctor findings to precise fixes and preview changes; allow local redacted bundle export. No automatic support upload or credential scraping.
- **6C Accessibility and docs:** keyboard-accessible guided flow, legible status, plain-language errors, gentle onboarding, concise screenshots/quickstart, advanced route for power users; test with paths containing spaces/non-ASCII and limited-permission accounts.
- **Exit:** a new operator can repair representative failures without source edits or maintainer intervention.

### Phase 7 — Distribution and independent acceptance

- **7A Release:** reproducible, versioned Windows bundle or installer with published integrity metadata; verify exact release artifacts, compatibility and upgrade paths. Provide verified download instructions, provenance and recovery/uninstall docs. No unsigned auto-execution of arbitrary updates.
- **7B Acceptance:** clean Windows environment, no-dev-tools novice walkthrough, existing installation adoption, optional module on/off, version upgrade, interrupted update and restore. Test missing internet/provider and unsupported environment. Use synthetic homes/mail, then separately consented live canaries.
- **7C Pilot:** invite an independent volunteer operator to set up a home using only the public quickstart and installer; record confusion, repair success and accessibility friction. Preserve opt-out and clear separation of pilot from production.
- **Exit:** publish only after documented acceptance and maintainer review; the independent operator can install, converse, add optional modules, update, diagnose, recover and uninstall while retaining their home.

## Release gates and measures

- Zero silent privilege expansion or credential exposure; no cross-principal grants by default.
- Zero observed loss of unmanaged data in migration, cancellation, interrupted-update and rollback fixtures.
- First successful private conversation from a clean supported Windows machine without terminal commands or source edits (except explicitly choosing to install prerequisites/obtain provider credentials); record elapsed time and intervention count rather than invent targets.
- Representative module failures diagnosed and recoverable without a maintainer; no need to configure a remote tunnel for local use.
- Installation/adoption/update/rollback and exact distribution smoke tests on Windows; retain component CI and supported-platform smoke tests. Guard destructive/outward-action tests with synthetic fixtures or explicit canary authorization.
- Public documentation matches the actual release, not just development main; record limitations and manual provider steps that cannot be automated.

## Explicit non-goals

No forced cloud account, centralized hosting, always-on admin service, wholesale installer rewrite before inventory, automatic mail sending/read-state mutation, default public exposure, unreviewed provider enrollment, hardcoded resident/machine paths, or weakening resident-level authority. This track does not promise hardened inter-process isolation under a shared OS account, solve global identity questions, or supersede the Workbench/Plurality roadmaps.

**Next action:** Build and review 2A.5c.3c under issue #229: remove the copied-commit step, add the consent-gated prerequisite helper, preserve artifact checks, and reconcile the first software-only Sandbox report. The operator reports that the live install completed; the formal path-free receipt and independent novice walkthrough remain open. Use the [symptom-led troubleshooting guide](docs/OPERATION_WELCOME_HOME_1C.3_TROUBLESHOOTING.md) for safe local checks.
