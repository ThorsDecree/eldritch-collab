# Windows Manager bootstrap

This entry point installs the VESTIGIA Manager package and opens its local guided installer. The current bundle is a time-limited CI development preview, not a signed public release or a general Runtime installer. New visitors should follow the [Start Here guide](../../docs/START_HERE.md#guided-windows-setup-preview).

## Use the bundle

1. Open the [Runtime CI workflow runs on main](https://github.com/ThorsDecree/eldritch-collab/actions/workflows/ci.yml?query=branch%3Amain) and choose the newest successful run triggered by a push to main.
2. In Artifacts, download `vestigia-manager-bootstrap-<commit>`, then extract the downloaded ZIP in File Explorer.
3. In the extracted folder, find `VESTIGIA-Manager-Bootstrap.zip`, right-click it, and choose Extract All.
4. Open the new inner folder. Double-click `Prepare-VESTIGIA.cmd`. It checks Python 3.11, Python 3.14, and Git and asks before installing missing prerequisites.
5. Double-click `Start-VESTIGIA-Manager.cmd` in that same inner folder. Review the package version, source commit, wheel checksum, Python, Git, and destination.
6. Type `SET UP MANAGER` only if you approve creating the isolated Manager environment. This is an approval phrase, not a shell command.
7. Leave the console window open while the guided installer runs. Review and confirm source acquisition and software installation separately in the browser. The Manager opens a loopback page in your browser; the console owns the foreground Manager process.

The preparation helper recognizes Python 3.11 and 3.14, the versions currently covered by Manager CI, and Git for Windows. It checks the Windows build before offering Python installation: the Python Install Manager requires build 19044 or later. On an older build it skips Python installation and gives an update instruction; it does not install an outdated standalone Python 3.11 binary. Git preparation remains independent. On a supported build, one confirmation can install the Python Install Manager and only the missing tested runtimes. It uses WinGet for a per-user Git for Windows install when WinGet is available. Windows Sandbox does not include WinGet, so in that case the helper opens Git's official download page and asks you to finish that install yourself. The Manager bootstrap remains a separate, explicit confirmation. The artifact is retained for 30 days and may change with each main-branch CI run; a stable versioned Windows download has not shipped yet.

## Files and recovery

The default Manager destination is `%LOCALAPPDATA%\VESTIGIA\Manager`. Its package is installed into a dedicated `.venv` folder. The bootstrap's latest progress receipt is `%LOCALAPPDATA%\VESTIGIA\ManagerBootstrap\bootstrap-receipt.json`; the installation receipt sits beside `.venv` as `bootstrap-installation.json`.

The bootstrap installs the wheel bundled with the script using pip without network access or dependency resolution. It records the exact wheel SHA-256, package version, and source commit. A later run reuses the Manager only when its receipt matches the same bundle and its version check succeeds. An interrupted or unexpected destination is kept intact for review; the bootstrap does not delete, repair, or resume it automatically.

The Manager bootstrap installs only the Manager package and opens its local guided installer. The guided installer can then install pinned Runtime and MCP software with separate confirmation. Neither step creates or imports a resident Home, configures a provider, stores credentials, or creates a background service; resident setup remains later work.

## Integrity and acceptance status

The embedded wheel checksum detects a changed wheel relative to the manifest packaged beside it. The rehearsal initializer derives the source commit from same-run provenance and the embedded manifest; operators no longer copy a SHA from the CI page. A source checkout alone does not contain the generated bootstrap ZIP, sidecar, or provenance; download the retained CI artifact and keep those files beside the initializer scripts. If a required file is missing, the initializer explains the recovery steps without changing evidence. For a field run it also confirms through GitHub's API that the recorded Runtime CI run completed successfully on main for that exact commit. It checks the SHA-256 sidecar for the complete bootstrap ZIP and the wheel digest. These are integrity and workflow checks, not a digital signature for the artifact or publisher identity. A field verification needs network access to GitHub; do not treat this acceptance bundle as a stable release channel.

Windows CI checks first install, receipt-backed reuse, changed-wheel rejection, prerequisite and interruption guidance, artifact-sidecar verification, receipt generation, and preservation of synthetic external fixtures. That does not establish clean-machine acceptance or novice usability. The reusable operator kit and first field report are documented in [the clean Windows rehearsal guide](../../docs/operation-welcome-home/windows-clean-install-rehearsal-kit.md). Formal receipt reconciliation and independent novice acceptance remain open.
