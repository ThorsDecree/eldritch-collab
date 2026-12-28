# Windows Manager bootstrap

This entry point installs the VESTIGIA Manager package and opens its local guided installer. It is a CI-built bootstrap bundle for 2A.5c acceptance work, not a signed public release or a general Runtime installer.

## Use the bundle

1. Download the `vestigia-manager-bootstrap-<commit>` artifact from the CI run for the commit you intend to try.
2. Extract the ZIP somewhere you can write to.
3. Double-click `Start-VESTIGIA-Manager.cmd`.
4. Check the displayed package version, source commit, wheel checksum, Python, Git, and destination. Type `SET UP MANAGER` only when you want to install the Manager.
5. Leave the console window open while the guided installer runs. The Manager opens a loopback page in your browser; the console owns the foreground Manager process.

The bootstrap recognizes Python 3.11 and 3.14, the versions currently covered by Manager CI, and requires Git for Windows. It reports missing prerequisites with a next step. It does not install Python or Git.

## Files and recovery

The default Manager destination is `%LOCALAPPDATA%\VESTIGIA\Manager`. Its package is installed into a dedicated `.venv` folder. The bootstrap's latest progress receipt is `%LOCALAPPDATA%\VESTIGIA\ManagerBootstrap\bootstrap-receipt.json`; the installation receipt sits beside `.venv` as `bootstrap-installation.json`.

The bootstrap installs the wheel bundled with the script using pip without network access or dependency resolution. It records the exact wheel SHA-256, package version, and source commit. A later run reuses the Manager only when its receipt matches the same bundle and its version check succeeds. An interrupted or unexpected destination is kept intact for review; the bootstrap does not delete, repair, or resume it automatically.

The Manager bootstrap does not create or import a resident Home, configure a provider, store credentials, install Runtime or MCP, or create a background service. Those actions belong to later, separately confirmed steps.

## Integrity and acceptance status

The embedded wheel checksum detects a changed wheel relative to the manifest packaged beside it. The rehearsal kit also ships a SHA-256 sidecar for the complete bootstrap ZIP and same-run provenance metadata. These are integrity checks, not a digital signature for the artifact or publisher identity. Use the CI artifact from the intended successful main-branch push; do not treat this acceptance bundle as a stable release channel.

Windows CI checks first install, receipt-backed reuse, changed-wheel rejection, prerequisite and interruption guidance, artifact-sidecar verification, receipt generation, and preservation of synthetic external fixtures. That does not establish clean-machine acceptance or novice usability. The reusable operator kit is documented in [the clean Windows rehearsal guide](../../docs/operation-welcome-home/windows-clean-install-rehearsal-kit.md); the actual field run remains for 2A.5c.3b/3c and 2A.5d.
