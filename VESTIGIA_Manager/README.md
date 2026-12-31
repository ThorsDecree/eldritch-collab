# VESTIGIA Manager

New to VESTIGIA? Start with the [guest-facing Start Here guide](../docs/START_HERE.md#guided-windows-setup-preview). This page is the Manager operator and developer reference.

## Quick start: guided Windows preview

The current Windows setup is a time-limited development preview from GitHub Actions. It is not yet a stable, versioned public installer.

1. Follow the [download steps in Start Here](../docs/START_HERE.md#guided-windows-setup-preview) to choose the latest successful Runtime CI run on main and download its vestigia-manager-bootstrap artifact.
2. Extract the downloaded ZIP in File Explorer. Then extract the VESTIGIA-Manager-Bootstrap.zip inside it into its own folder.
3. Open that inner folder, double-click Prepare-VESTIGIA.cmd, and review/confirm any prerequisite installation.
4. Double-click Start-VESTIGIA-Manager.cmd in the same folder. Type SET UP MANAGER at the explicit approval prompt, then review and separately confirm source acquisition and installation in the browser.

You do not need to open PowerShell. The launcher uses it for you. The Manager installs software only; it does not create a resident Home or configure a provider, credentials, or services. See Start Here for the current onboarding boundary.

The Manager is the shared local management core behind its command-line tools and current local browser guided software installer. Slice 2A.1 established the package, standard managed layout, and read-only manifest validation. Slice 2A.2 added host discovery and structured plans. Slice 2A.3a added an offline, versioned suite catalog; Slice 2A.3b added pinned source acquisition and staging; Slice 2A.3c adds verified fresh installation and software-only manifest commit; Slice 2A.3d adds transaction recovery and interruption checks. Slices 2A.4c and 2A.4d connect guided execution to those transaction functions, discover receipts after restart, and provide confirmed recovery and completion views.

## Current scope

- Python 3.11 or newer; the installed Manager has no third-party runtime dependencies.
- \`vestigia-manager layout --root PATH\` prints the standard layout without creating directories.
- \`vestigia-manager discover --root PATH [--format text|json]\` reports platform, the active Python interpreter, Git availability, free disk space, root contents, and path conflicts without changing files.
- \`vestigia-manager catalog list [--format text|json]\` lists the bundled suite catalog. \`catalog validate PATH\` validates an operator-selected local catalog.
- \`vestigia-manager install plan --root PATH --suite SUITE_ID [--format text|json]\` resolves an explicitly selected suite from the bundled catalog. The operator may use \`--catalog PATH\` to select a different local catalog.
- \`vestigia-manager install plan --root PATH --candidate-manifest PATH\` remains available for an explicit manifest override; compatibility is left unverified unless a catalog suite is selected.
- **vestigia-manager install acquire --root PATH --plan install-plan.json** revalidates a ready suite plan, fetches pinned sources, and stages verified Python projects inside a new recovery transaction. It displays the network/filesystem effects and asks the operator to type ACQUIRE; **--yes** is available for an explicitly confirmed automation path.
- **vestigia-manager install apply --root PATH --receipt acquisition.json** revalidates a staged transaction, installs the pinned Runtime + MCP pair, checks both environments, and writes the software-only manifest last. It displays the exact source pins and asks the operator to type INSTALL; **--yes** is available for an explicitly confirmed automation path.
- **vestigia-manager install recover --root PATH --receipt acquisition.json** inspects a transaction by default, or explicitly resumes, finalizes, rolls back, or unlocks a verified stale same-host lock.
- **vestigia-manager ui [--port PORT] [--no-browser]** opens the local loopback interface. The guided plan walks through destination, a suite from the bundled catalog, preflight, and review. After a separate source-acquisition confirmation, the UI runs the existing pinned acquisition path and shows status from its transaction receipt. It then shows a fresh exact install-effects preview and requires a second confirmation before using the existing installer. At the destination step, **Check this destination** performs a bounded, read-only scan of the durable transaction workspace, so a restarted Manager can find staged, interrupted, completed, or ambiguous work without browser state. Each authorized recovery action gets a fresh preview, another explicit confirmation, and an immediate recheck before writes. Closing the UI does not roll back or resume anything. The completion view reports versions, managed locations, environments, and receipt paths proven by the manifest; it also explains that resident Homes, providers, credentials, and services remain unconfigured. Press Ctrl+C to stop the foreground Manager.
- \`python -m vestigia_manager\` works after installing the package. For local development, run \`python -m pip install -e .\` from this directory.

The Manager provides a guided software installer, but not yet a complete resident-onboarding path. The bundled catalog contains one development snapshot, not a stable release. Its exact commit and Runtime/MCP versions come from the reviewed source tree; its compatibility evidence covers only Windows with Python 3.11 and 3.14. Other platform/Python combinations remain blocked until the catalog records tested evidence. Free space is measured, but no artifact-size estimate is claimed.

## Windows bootstrap and current preview

The Windows bootstrap bundle contains the exact Manager wheel built by CI, its SHA-256 and source commit, plus double-click entry points. The separate Prepare helper checks Python 3.11/3.14 and Git, asks before installing missing prerequisites, and explains the Windows build requirement. The Manager bootstrap then asks the operator to type `SET UP MANAGER` before writing its isolated environment.

The default Manager lives under `%LOCALAPPDATA%\VESTIGIA\Manager`; bootstrap progress is recorded under `%LOCALAPPDATA%\VESTIGIA\ManagerBootstrap`. A matching, receipt-backed Manager is reused. An incomplete or unknown destination remains intact for manual review. The UI runs in the foreground and opens on loopback. The initial bootstrap installs the Manager only. The guided installer can add Runtime and MCP software; neither step creates a Home, configures credentials, or starts a resident service.

The retained CI ZIP is a 30-day development/acceptance artifact, not a signed public release or the stable one-click download. Follow the [Start Here download steps](../docs/START_HERE.md#guided-windows-setup-preview). Wheel checksum verification detects a changed wheel relative to its adjacent manifest; it does not authenticate the ZIP publisher. CI checks the Windows bootstrap path, while clean-machine Windows acceptance remains 2A.5c.3.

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

The layout, discovery, catalog, plan, and Manager UI views are descriptive and read-only. The guided plan calls the same discovery and install-planning functions as the CLI; it never creates the selected root or starts acquisition. Source acquisition creates only its transaction workspace beneath Recovery/transactions. Discovery lists only top-level entry names and types; it does not read unknown file contents.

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

## Source acquisition and staging

Create a JSON plan, then use that saved plan to acquire sources:

~~~powershell
vestigia-manager install plan --root "C:\VESTIGIA" --suite "development-a4ab618" --minimum-free-bytes 4294967296 --format json | Set-Content -Encoding utf8 ".\install-plan.json"
vestigia-manager install acquire --root "C:\VESTIGIA" --plan ".\install-plan.json"
~~~

The free-space threshold is an operator decision, not an artifact-size claim. The current catalog does not estimate installation size, so acquisition refuses a plan without a threshold. Before network or staging work, the CLI states what it will fetch and write and asks for the exact word ACQUIRE; --yes records explicit confirmation for automation.

Git sources are fetched at the exact full commit and exported without checking out a worktree. Release archives are downloaded over HTTPS, bounded to 1 GiB, and SHA-256 checked before extraction. Extraction accepts regular files and directories only, checks normalized paths against traversal, symlinks, special files, Windows device names and case/Unicode collisions, and caps expanded content at 2 GiB. Each Python project must contain a static PEP 621 name and a version matching the selected suite.

Sources shared by several components are fetched and extracted once. The transaction stores the saved plan, source archives, source snapshots, verified component copies and acquisition.json under Recovery/transactions/<transaction-id>/. The receipt schema is at ../docs/operation-welcome-home/acquisition-receipt.v0.1.schema.json. A failed run keeps its transaction and failure receipt for inspection; rerunning creates a new transaction.

Staging is deliberately not installation. It does not prepare environments, run pip, write Config/installation.json, change Homes or data, or launch processes. Git archives containing links or special files are refused, and repository submodules or Git LFS payloads are not materialized by this slice.

## Verified fresh installation

Apply only the acquisition receipt shown by the previous command:

~~~powershell
vestigia-manager install apply --root "C:\VESTIGIA" --receipt "C:\VESTIGIA\Recovery\transactions\txn-...\acquisition.json"
~~~

Before applying, the Manager rechecks the selected catalog, immutable source pins, source archive digests, staged project metadata and staged/source tree digests. The target must still contain only its Recovery workspace; newly appeared paths are preserved and cause a stop. The preview names every component source and the operation asks for INSTALL before network access or package installation. Applying executes the pinned Runtime environment-preparation helper with the selected Manager Python, which creates the declared Runtime and house-MCP environments and installs the packages and dependencies. The Manager then runs dependency, import-origin and CLI checks in both environments.

Only after all checks pass does the Manager validate and atomically publish Config/installation.json. The manifest records source pins, selected package extras, managed paths and environments; Homes, deployments, credentials and Runtime instances remain empty. A transaction-local installation-receipt.json records steps and bounded diagnostics. Failed work is retained for review; use the receipt and Recovery workspace to inspect or resume it.

## Interrupted-install recovery

Inspect the acquisition's transaction receipt first:

~~~powershell
vestigia-manager install recover --root "C:\VESTIGIA" --receipt "C:\VESTIGIA\Recovery\transactions\txn-...\acquisition.json"
~~~

The report distinguishes ready-to-apply, resumable, finalizable, verified, rolled-back, and blocked states. Recovery revalidates the acquisition pins and staged files before acting. **Resume** repeats idempotent steps, accepts a component copy only when its source tree still matches, and reruns environment preparation when the existing virtual environment remains usable. A partial or changed component is preserved and blocks resume.

**Finalize** is available only when the installed manifest exactly matches the candidate digest saved before commit. This handles an interruption after the atomic manifest write without reinstalling packages. **Rollback** is limited to incomplete transactions; it removes only a staged-source-matching component tree, an environment path recorded absent before preparation, and a manifest whose bytes match the saved candidate. The Recovery transaction and acquisition files stay in place. Any changed or unsafe path blocks that removal.

Each write action asks for a typed confirmation: RESUME, FINALIZE, ROLLBACK, or UNLOCK. **Unlock** is offered only for a valid same-host lock whose recorded process no longer exists. A visible, inaccessible, remote-host, legacy, or malformed lock stays indeterminate and is never cleared automatically. A reused PID is treated as active, which can leave an operator to inspect a lock manually. Lock fields follow [install-lock schema v0.1](../docs/operation-welcome-home/install-lock.v0.1.schema.json); the installation receipt contract is [here](../docs/operation-welcome-home/installation-receipt.v0.1.schema.json).

On POSIX, a virtual environment's Python symlink is allowed only when it resolves to a regular executable and the interpreter reports the expected `sys.prefix`; Windows reparse points are rejected in managed source and recovery paths. These checks protect the managed software boundary, not against a local administrator deliberately editing receipts or files.

## Manifest validation

The v0.1 contract and JSON Schema live in [the Welcome Home contract](../docs/OPERATION_WELCOME_HOME_CONTRACT.md). A redacted software-only example is at [installation-manifest.software-only.example.json](../docs/operation-welcome-home/installation-manifest.software-only.example.json).

\`\`\`powershell
vestigia-manager layout --root "C:\VESTIGIA"
vestigia-manager manifest validate "C:\VESTIGIA\Config\installation.json"
\`\`\`

Validation rejects unknown fields and unsupported schema versions, checks IDs and cross-references, and rejects managed paths that are absolute, noncanonical, or resolve outside the selected root. External references must be explicitly tagged and absolute. When a manifest is outside the standard \`<root>/Config/installation.json\` location, pass \`--root\` explicitly.

The CLI never prints environment variables, credentials, provider settings, or message content.

## Next slices

- 2A.4a adds the local graphical shell, loopback API, and packaged assets.
- 2A.4b adds guided destination and suite selection, actionable preflight, and ready-plan export. Blocked plans remain non-executable and cannot be exported for acquisition.
- 2A.4c adds explicit source-acquisition and installation confirmations, receipt-backed progress, operation idempotency, refresh reconnect, and fresh install preview validation.
- 2A.4d adds read-only restart discovery, receipt-backed completion, fresh recovery previews, explicit confirmations, and safe next-step guidance.
- 2A.5a adds an offline acceptance harness that runs the fresh-install flow through the CLI and guided UI API against disposable synthetic sources, checks equivalent receipt-backed results, and verifies external Home and credential fixtures stay untouched. Run it with `python -m pytest tests/acceptance -q`. Its redacted report contract is [acceptance-report v0.1](../docs/operation-welcome-home/acceptance-report.v0.1.schema.json). This is synthetic CI evidence; it does not replace a clean Windows install or an independent operator walkthrough.
- 2A.5b.1 extends the offline acceptance harness with deterministic source/network failure, partial-download interruption, insufficient-space preflight, and environment-preparation interruption cases. It verifies durable transaction evidence, removal of a partial archive, preflight blocking before writes, and preservation of external Home/credential fixtures. Run with `python -m pytest tests/acceptance -q`; all external effects are synthetic.
- 2A.5b.2 extends the offline acceptance harness with fresh-process receipt rediscovery and resume, repeated guided confirmations, stale-preview rejection, preservation of unrelated files, and refusal of rollback when environment ownership is ambiguous. Each scenario emits a path-redacted transaction report using [transaction-acceptance-report v0.1](../docs/operation-welcome-home/transaction-acceptance-report.v0.1.schema.json). Run with `python -m pytest tests/acceptance -q`; all effects remain synthetic.
- 2A.5b.3a adds a real Chromium happy-path harness for the packaged local UI. The test uses the rendered controls and actual loopback server while source acquisition and environment preparation stay deterministic and synthetic. It preserves external Home and credential fixtures and writes a path-redacted browser receipt using [browser-acceptance-report v0.1](../docs/operation-welcome-home/browser-acceptance-report.v0.1.schema.json). Run it with `pip install -e ".[dev,browser]"`, `python -m playwright install --with-deps chromium`, then `VESTIGIA_MANAGER_BROWSER_ACCEPTANCE=1 python -m pytest tests/acceptance/browser -q`. Ordinary test jobs skip this marker-gated browser run.
- 2A.5b.3b exercises four failure states in Chromium through the packaged UI and loopback server: disk-space blocking, unavailable source network, interrupted pinned download, and interrupted environment preparation. It checks visible next-step guidance, disabled or absent continuation, durable receipts, and preserved Home/credential fixtures. The path-redacted matrix receipt follows [browser-failure-acceptance-report v0.1](../docs/operation-welcome-home/browser-failure-acceptance-report.v0.1.schema.json). Run with the same browser setup and command as 2A.5b.3a; the dedicated Chromium job runs all three browser acceptance modules and retains their receipts.
- 2A.5b.3c exercises durable recovery through rendered Chromium controls across a fresh Manager session: inspect after restart, review resume effects, reject a stale preview after transaction state changes, require renewed review and confirmation, rediscover verified completion, and keep malformed ownership in manual review. Resident Home, credential, unrelated-file, and ambiguous-receipt fixtures are checked for preservation. The path-redacted receipt follows [browser-recovery-acceptance-report v0.1](../docs/operation-welcome-home/browser-recovery-acceptance-report.v0.1.schema.json). The dedicated Chromium job runs this with the happy-path and failure-presentation browser acceptance and retains all three receipts.
- 2A.5c.1 packages a double-click Windows entry point with the exact Manager wheel, source commit, and SHA-256, then discovers Python and Git, installs only the isolated Manager after a separate confirmation, and opens the foreground local UI. See [Windows bootstrap notes](bootstrap/README.md).
- 2A.5c.2a drives the same-run CI bootstrap bundle through the installed wheel's real loopback UI in Windows Chromium, completes a synthetic install with test-process-only source and environment seams, then restarts the packaged Manager and rediscovers receipt-backed completion. It preserves external Home and credential fixtures and writes a path-redacted receipt using [packaged-browser-acceptance-report v0.1](../docs/operation-welcome-home/packaged-browser-acceptance-report.v0.1.schema.json). The dedicated job does not use the user's Manager or claim clean-machine or novice acceptance.
- 2A.5c.2b runs the real Windows PowerShell bootstrap through missing-Python/Git, changed-wheel, incomplete-bundle, interrupted-venv, repeated-launch, ambiguous-destination, and declined-confirmation cases. It checks actionable receipts and preserves synthetic Home, credential, and unknown-file fixtures. Windows CI retains a path-redacted receipt tied to the exact wheel and source commit using [bootstrap-resilience-report v0.1](../docs/operation-welcome-home/bootstrap-resilience-report.v0.1.schema.json). Run with `python -m pytest -q tests/acceptance/test_windows_bootstrap.py tests/acceptance/test_bootstrap_resilience.py` on Windows with `VESTIGIA_MANAGER_BOOTSTRAP_BUNDLE` set to a packaged bootstrap ZIP.
- 2A.5c.3a prepares a reusable clean Windows rehearsal kit: same-run bootstrap ZIP SHA-256 sidecar and provenance, a PowerShell integrity verifier/receipt initializer, Windows Sandbox template, and a path-free nine-step field receipt. The [rehearsal guide](../docs/operation-welcome-home/windows-clean-install-rehearsal-kit.md) covers a disposable VM fallback, prerequisite preparation, evidence handling, network boundaries, and cleanup. CI tests verifier success, source-commit mismatch refusal, tamper refusal, and Sandbox mappings against the exact bootstrap bundle.
- 2A.5c.3b performs the real pinned-source clean Windows dress rehearsal in Windows Sandbox or a disposable VM. A passing CI bootstrap test is not clean-machine acceptance.
- 2A.5c.3c reconciles field evidence, repairs blockers, and repeats affected steps. Keep independent novice usability for 2A.5d.
- 2A.5d applies the rehearsal findings and completes an independent operator walkthrough.

## Recovery after closing or restarting the Manager

The browser session is not the transaction record. Choose the destination again and select **Check this destination**; the Manager reads only the bounded `Recovery/transactions` workspace and reattaches to its durable receipts. A missing or empty destination is reported as fresh. A verified manifest is shown as complete, and malformed receipts, links/reparse points, excess transaction counts, and conflicting contents are left for manual review.

**The Walk Away and Make a Sandwich Doctrine:** interruption or restart preserves the evidence needed to return later; continuity is not consent. Inspection never resumes or repairs an installation. If the existing recovery engine offers an action, the UI describes it and shows its current transaction state first. The operator must check the confirmation; the Manager re-inspects the transaction immediately before performing the action and stops if the preview changed. Rollback remains limited to outputs the recovery engine can prove belong to that transaction. A stale lock removal does not start installation. Closing the browser or Manager does not imply cancellation cleanup, rollback, retry, or resume.

The completed software manifest and receipts identify the installed Runtime + MCP versions, paths, and environments. The manifest is software-only: Home creation/import, provider setup, credentials, deployments, and service startup are separate onboarding choices.
