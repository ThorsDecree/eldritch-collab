# 2A.5c.3a/3d — Reusable clean Windows rehearsal kit and front-door compatibility

This kit prepares the first clean-machine dress rehearsal. It verifies the exact CI-built bootstrap artifact and creates a blank, path-free field receipt. It does not install or configure a resident Home, provider, credential, deployment, or service.

## What is in the kit

The same-run CI bootstrap artifact includes:

- **VESTIGIA-Manager-Bootstrap.zip**, the exact bootstrap package.
- **VESTIGIA-Manager-Bootstrap.zip.sha256**, the SHA-256 sidecar for that ZIP.
- **windows-rehearsal-provenance.json**, tying the sidecar hash and package metadata to the workflow run.
- **Initialize-VESTIGIA-Rehearsal.ps1** and its double-click wrapper.
- **Prepare-VESTIGIA.ps1** and its double-click wrapper.
- **VESTIGIA-Manager-Rehearsal.wsb**, a Windows Sandbox configuration.
- **WINDOWS-REHEARSAL-QUICKSTART.txt**.
- **windows-rehearsal-receipt.v0.1.schema.json**.

The initializer derives the expected source commit from same-run provenance, then checks that value against the embedded manifest. For field runs it also queries the GitHub API to confirm that the recorded Runtime CI workflow completed successfully on main for that exact commit. It checks the bootstrap ZIP against its sidecar, the wheel against the manifest digest, and the wheel's Name and Version metadata. Field verification therefore needs network access to GitHub. It writes a pending receipt only after those checks pass. It refuses to write inside the read-only input folder. If the requested evidence filename already exists, it preserves that receipt and chooses the next available numbered filename; the printed JSON includes the actual `receipt_path`.

## Select the artifact

After this change is merged, open the successful **Runtime CI** workflow run triggered by a push to **main**. Confirm the **Manager tests (windows-latest, Python 3.11)** job passed. Download its **vestigia-manager-bootstrap-<commit>** artifact and extract the outer GitHub artifact ZIP.

Do not use a PR merge-ref run for the field rehearsal. The artifact itself records its run ID, run number, event, ref, source commit, package version, wheel hash, and bootstrap ZIP hash. The initializer checks that the recorded run completed successfully and displays the verified source commit; no manual copying is needed. A source checkout alone does not include the generated CI bootstrap ZIP, its sidecar, or provenance. Keep the downloaded generated files beside the initializer scripts. If the bundle is missing, the script reports the required artifact and extraction steps without modifying evidence. Stop if the event/ref is not the intended push to main, if the run is still pending or failed, if provenance and manifest disagree, or if any checksum validation fails.

The SHA-256 sidecar detects accidental changes to the bootstrap ZIP. It is not a digital signature and does not independently establish publisher identity. GitHub's workflow/artifact provenance and the operator's selected run remain part of the trust decision.

## Windows Sandbox path

1. On the host, create a dedicated C:\VESTIGIA-Rehearsal\Input folder and a separate C:\VESTIGIA-Rehearsal\Evidence folder. Start Evidence empty for the first run; on reruns, keep prior receipts in place because the initializer preserves them and chooses a numbered filename.
2. Extract the downloaded outer artifact ZIP into Input.
3. Open **VESTIGIA-Manager-Rehearsal.wsb** from Input. It maps only Input read-only and Evidence writable, disables clipboard/audio/video/printer redirection and vGPU, and enables networking for real pinned-source acquisition.
4. In the Sandbox, double-click **Initialize-VESTIGIA-Rehearsal.cmd**. It verifies the same-run provenance and artifact metadata without asking you to paste a commit. Proceed only when it returns JSON with verified set to true.
5. The mapped Input folder is read-only. In Sandbox File Explorer, extract **VESTIGIA-Manager-Bootstrap.zip** into a guest-local folder under %TEMP%, such as %TEMP%\VESTIGIA-Rehearsal\Bootstrap. Double-click **Prepare-VESTIGIA.cmd** from that guest-local extraction. Review the listed changes and confirm only if you want them. It installs the Python Install Manager from python.org when needed, then installs only missing Python 3.11/3.14 runtimes. With WinGet it can install Git for Windows for the current user. Sandbox does not include WinGet, so the helper opens Git's official download page and leaves that installer step to you. Rerun Prepare to verify, then double-click **Start-VESTIGIA-Manager.cmd**.
6. Review the Manager package version, source commit, wheel SHA-256, detected Python/Git, destination, and write boundary. Type SET UP MANAGER only when ready. Complete the guided install using real pinned sources and actual environment preparation.
7. Update the nine checklist statuses and bounded friction counts/tags in the field receipt under Evidence. Do not write prose, paths, usernames, account identifiers, credential values, provider settings, Home names, or message content into that receipt.
8. Mark a failing or blocked step as such and stop. Keep the raw bootstrap/Manager receipts and logs inside the disposable environment; they can contain local paths.
9. Before closing Sandbox, verify that no resident Home, provider, credential, deployment, or service was configured. The mapped Evidence folder persists on the host; Sandbox's internal state is discarded when it closes. Review the exported receipt before sharing it.

The writable Evidence mapping persists changes on the host. Keep it dedicated and empty before the run; do not map a personal or existing VESTIGIA folder. The input mapping is read-only so the bootstrap artifact cannot be overwritten by Sandbox processes.

Microsoft documents that Windows Sandbox networking can reach host-network resources. This rehearsal needs networking to acquire the pinned suite, but enabling networking can expose software in the Sandbox to internal network resources. Use only a trusted test network, or use a disposable VM with an isolated egress policy that permits the source and package hosts. Do not attach an everyday profile, password store, Runtime Home, Archive, or credential files. Windows Sandbox configuration is documented by [Microsoft Learn](https://learn.microsoft.com/en-us/windows/security/threat-protection/windows-sandbox/windows-sandbox-configure-using-wsb-file).

## Disposable VM path

If Windows Sandbox is unavailable, use a fresh disposable Windows VM or a clean snapshot. Give it a temporary local account, no mounted host profile or data folders, and an isolated network policy suitable for the pinned source/package downloads. Copy only the extracted outer rehearsal artifact into the VM. Run the verifier/receipt initializer, then extract the inner bootstrap ZIP into a guest-local temporary folder before launching it. Use EnvironmentKind set to disposable_vm, then restore the VM snapshot after exporting and reviewing the field receipt.

The kit does not require a specific hypervisor. Record only the broad disposable_vm kind and Windows version; omit machine names, account names, addresses, and absolute paths.

## Field receipt

The [receipt schema](windows-rehearsal-receipt.v0.1.schema.json) contains the exact nine steps already listed in the Welcome Home roadmap. It records artifact provenance, broad environment type/version, prerequisite versions, source-network availability, pass/fail/blocked/not-run statuses, time, and bounded friction categories/counts.

The initializer creates every step as pending. Update the receipt after the rehearsal. Set overall status and completion time honestly; a missing prerequisite or network failure is blocked when the flow cannot proceed, not a pass. Keep friction tags and affected-step IDs in the schema's closed enums. The receipt deliberately has no free-text or path fields.

For additional diagnostic work, inspect raw receipts/logs locally and share only separately reviewed, scrubbed observations. Never attach raw logs, screenshots of account state, configuration files, Homes, Archive data, or provider/credential screens to the field receipt.

## Scope and cleanup

This is a software-only dress rehearsal. It does not invite a resident, import/create a Home, enroll a provider, connect credentials, create a deployment, or start a service. Stop if a step attempts any of those actions.

For Sandbox, confirm the Evidence receipt is present on the host, then close the Sandbox and accept deletion of its internal contents. For a VM, export the receipt, review the evidence folder, and restore the clean snapshot. Remove or retain the dedicated host input/evidence folders according to the project's evidence-retention decision.

The operator reports that the software-only Sandbox installation completed. The screenshot and report show the Manager and receipt flow plus the privacy boundary; they do not replace the path-free nine-step receipt. The typed commit and manual Python CLI setup were the first-run friction addressed by 2A.5c.3c. Follow-up evidence exposed Windows build 19041 below the Python Install Manager minimum and an artifact/evidence handoff that needed clearer recovery; 2A.5c.3d addresses those cases. Formal receipt reconciliation and independent novice acceptance remain open for 2A.5d.
