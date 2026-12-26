# Operation Welcome Home — Slice 1C.3 troubleshooting and recovery

Use this guide when a Runtime, private MCP deployment, Mailroom, or the Windows updater does not behave as expected. It routes you to existing checks; it does not add a new repair or permission path.

Commands below are PowerShell examples. Replace the paths and IDs with the values for the selected installation. Run them locally and keep credentials out of commands, screenshots, and shared logs.

## Start with a read-only Runtime/MCP preflight

Use the Runtime interpreter that launches the selected Home:

```powershell
$runtimeRoot = "C:\VESTIGIA\VESTIGIA_Runtime"
$homePath = "C:\VESTIGIA\homes\resident"
$runtimeEnvFile = "C:\VESTIGIA\VESTIGIA_Runtime\.env"
$vestigia = Join-Path $runtimeRoot ".venv\Scripts\vestigia.exe"

& $vestigia doctor $homePath --env-file $runtimeEnvFile --preflight-only --text
```

If the Runtime uses its normal current-directory environment discovery, omit `--env-file $runtimeEnvFile`. An explicit `--env-file` selects that file instead of current-directory discovery.

Preflight checks the selected Home's exact resident binding, private MCP profile, paths, deployment ID, transport, package imports, keyring dependency, and package consistency. It does not open the Home database, launch MCP, contact a provider, or access a mailbox. A `not_configured` result is expected when this Home is intentionally Runtime-only.

For ordinary Home/database health, use the full [Runtime doctor](../VESTIGIA_Runtime/docs/DIAGNOSTICS_AND_RECOVERY.md#doctor). It can refresh the resident-readable house index; add `--no-refresh-index` for an inspection that skips that refresh.

## Find the symptom

| Symptom | First check | Repair boundary |
|---|---|---|
| A command works in one terminal, but not from the launcher | Run the command with the intended Home, explicit Runtime env file, and Runtime executable. Process working directory and environment are per-launch. | Change only the intended Runtime environment or launcher setting. See [Runtime environment discovery](../VESTIGIA_Runtime/docs/CONFIGURATION.md#the-important-env-rule). |
| Runtime starts, but the expected MCP tools are absent | Run the preflight above. In a private Runtime conversation, use `mcp.tools` to inspect the selected deployment's advertised names. | `mcp.archive.*` requires Archive context to be enabled. `mcp.tools` and `mcp.call` require the deployment profile pointer. They are separate settings; a pointer alone does not enable Archive context. See the [deployment recipes](OPERATION_WELCOME_HOME_1C.2_DEPLOYMENT_RECIPES.md). |
| Runtime reports `unknown resident capability: gmail` | Inspect the live list returned by `mcp.tools`. Mailroom exposes `mail.*` tools; Gmail is a provider name, not a Runtime capability name. | Use the exact advertised tool name. Do not change OAuth or resident grants to repair a tool-name mismatch. |
| Preflight reports a resident or Mailroom principal mismatch | Compare `resident.id` and `room.active_resident_ids` in the selected Home with `VESTIGIA_MCP_MAIL_PRINCIPAL_ID` in the selected private MCP deployment profile. | Set the static principal to the exact stable Home ID only after confirming the intended Home. Do not derive it from a folder or display name. |
| MCP closes during startup or reports an `ExceptionGroup` / `Connection closed` | Read the Runtime's classified MCP diagnostic and next step, then repeat preflight with the same Home and env file. | Follow the category table below. A protocol/process failure is different from a connected tool being denied. See [MCP connection diagnostics](../VESTIGIA_Runtime/docs/CONFIGURATION.md#mcp-connection-diagnostics). |
| Mailroom reports 403, missing credentials, or denied access | Run Mailroom's one-shot `doctor` and `accounts` commands in the consuming interpreter with the same account config, state directory, and deployment ID used by the MCP service. | Check provider authorization, credential availability, principal binding, resident grant, and capability policy as separate gates. The [Mailroom guide](../VESTIGIA_MCP_Server/docs/MAILROOM.md) owns the detailed flow. |
| Updater preview says no upstream source baseline matches | Run a normal preview and inspect the listed paths and selected component root. | Preserve the preview for review. The [force update](../VESTIGIA_Updater/README.md#explicit-force-update) replaces changed upstream-managed files; it does not bypass running-process, link, dependency, or unfinished-recovery stops. |
| Runtime or MCP did not return after a reboot | Check the intended launcher and process paths, then rerun preflight. A private stdio MCP child starts with its Runtime and uses that Runtime interpreter. | Restart the intended launcher after configuration is verified. Do not terminate processes by a broad name match. |

## Interpret MCP failures

The Runtime reports safe categories rather than raw child stderr or exception messages. Use the category and its next step:

| Category | Meaning | Next action |
|---|---|---|
| `mcp_dependency_missing` | A required MCP package could not be imported in the Runtime or child environment. | Prepare/repair the Runtime environment using the shared [environment preparation path](OPERATION_WELCOME_HOME_1A_CONFIGURATION.md#environment-preparation), then repeat preflight. |
| `mcp_process_missing` | The configured module or executable could not be found. | Check the Runtime interpreter and the deployment profile path; verify the MCP package is importable in the Runtime environment. |
| `mcp_permission_denied` | The operating system or MCP policy denied access. | Inspect local permissions and the existing resident/capability grants. Diagnostics do not expand authority. |
| `mcp_timeout` | Startup or an exchange exceeded its configured timeout. | Check profile validity and child startup health. Retry deliberately after the cause is understood. |
| `mcp_connection_lost` | The MCP process closed before the exchange completed. | Check child startup diagnostics and Runtime/MCP compatibility. |
| `mcp_protocol_mismatch` or `mcp_protocol_error` | The Runtime and MCP could not complete protocol negotiation or request handling. | Confirm the component versions and selected transport/profile. |
| `mcp_unknown_failure` | The failure did not match a known safe classifier. | Capture the local doctor report and a reviewed support bundle if needed. Do not paste raw stderr or secrets into a ticket. |

A tool-level rejection means the Runtime connected and MCP returned a policy or input error. Fix the selected tool name, arguments, or explicitly configured policy; do not reinstall the transport for a permission denial.

## Check interpreter and profile identity

For a private Runtime-to-MCP stdio connection, the child uses the Runtime's Python interpreter. Confirm the import origin locally:

```powershell
$runtimePython = Join-Path $runtimeRoot ".venv\Scripts\python.exe"
& $runtimePython -c "import vestigia_mcp; print(vestigia_mcp.__file__)"
```

The reported path should belong to the MCP package installation intended for that Runtime. If it points at a different checkout or environment, repair that environment through its launcher/preparation path, then rerun preflight. The [deployment recipes](OPERATION_WELCOME_HOME_1C.2_DEPLOYMENT_RECIPES.md) explain the Runtime/MCP split.

Private stdio uses the exact stable ID loaded from the Home. Shared authenticated HTTP instead resolves the resident from the verified OAuth subject mapping on each request. Use the [HTTP authentication guide](../VESTIGIA_MCP_Server/docs/HTTP_AUTH.md) for shared HTTP; do not apply the private static-principal procedure to it.

## Diagnose Mailroom without changing access

The Mail CLI does not automatically load the server's `--deployment-env` profile. Pass the account config, state directory, and deployment ID explicitly, and use the Python interpreter that consumes the account. For private stdio, that is the selected Runtime's interpreter; for standalone MCP, use that MCP environment.

```powershell
$consumerPython = "C:\VESTIGIA\VESTIGIA_Runtime\.venv\Scripts\python.exe"
$mailConfig = "C:\VESTIGIA\private\mail-accounts.json"
$mcpState = "C:\VESTIGIA\private\mcp-state"
$deploymentId = "resident-desktop"

& $consumerPython -m vestigia_mcp.cli mail --config $mailConfig --state-dir $mcpState --deployment-id $deploymentId doctor
& $consumerPython -m vestigia_mcp.cli mail --config $mailConfig --state-dir $mcpState --deployment-id $deploymentId accounts
```

These checks report credential availability without printing secret values and list resident grants without exposing credentials. The deployment ID and state directory must match the service that enrolled the credentials.

Use the failure layer to choose the next check:

1. **Provider authentication and scopes:** a provider 403 can indicate provider-side authorization or scope configuration. It does not, by itself, prove the resident grant is missing.
2. **Credential backend:** confirm the `keyring` dependency and credentials are available in the consuming interpreter and the selected deployment namespace.
3. **Principal binding:** for private stdio, the profile principal must exactly match the selected Home's stable ID.
4. **Mailbox grant and Runtime/MCP policy:** provider scopes do not grant a resident mailbox access. A connected policy denial remains a denial; grant or policy changes are deliberate operator actions documented in the [Mailroom guide](../VESTIGIA_MCP_Server/docs/MAILROOM.md).
5. **Send authorization:** keep draft, send, approval, and provider scope checks distinct. If a send returns an uncertain or interrupted outcome, use `mail.reconcile` for its read-only Sent lookup. A missing Sent match does not prove non-submission; reconciliation never resends. Do not recreate and resend blindly.

Re-enrollment with `--replace` is not a general repair step: it replaces a credential generation and clears resident grants for renewed authorization.

## Preview updater recovery

For a baseline collision, open the updater's normal preview first and inspect the component root and source paths it reports. The updater can identify an unknown local baseline without knowing which local edits are safe to replace.

From the updater directory, run the force preview for a selected instance:

```powershell
.\Preview-Force-Updates.cmd --instance resident-runtime
```

Review the exact plan and backup behavior in [Explicit force update](../VESTIGIA_Updater/README.md#explicit-force-update). Force does not delete local-only files or bypass process, link, dependency, or unfinished-recovery checks. Never use it to overwrite a Home, Archive, deployment profile, state directory, or credentials.

For interruption or recovery-record problems, stop and use the updater's documented recovery path. Keep the updater folder and its local backups intact until the recovery state is understood.

## Reboot and process checks

Configuration edits affect new processes. Restart the intended launcher after verifying its Home and env/profile paths. For local process inventory, executable paths are more useful than a broad process-name kill:

```powershell
Get-CimInstance Win32_Process |
  Where-Object { $_.Name -match 'python|vestigia|tunnel-client' } |
  Select-Object ProcessId, ParentProcessId, Name, ExecutablePath
```

This can include unrelated processes and reveals local paths. Keep the output local or redact it before sharing. Close managed instances with their launchers; do not terminate every matching Python process.

## Review support material before sharing

A Runtime support bundle is privacy-redacted, but it remains private operational material. Review the generated archive before sharing. Use `--no-refresh-index` to avoid the doctor's optional index refresh:

```powershell
$supportBundle = Join-Path $env:TEMP "vestigia-support.zip"
& $vestigia doctor $homePath --env-file $runtimeEnvFile --no-refresh-index --support-bundle $supportBundle --text
```

Do not combine `--support-bundle` with `--preflight-only`; those modes are separate. Avoid printing full `.env` files or the process environment. A support bundle does not include raw transcripts or secret values, but the operator should still inspect its contents and destination.

## Existing regression evidence

These established synthetic tests cover representative profile and transport failures, nested MCP exception groups, dependency failures, connection loss, permissions, and unknown errors:

- [Runtime MCP preflight tests](../VESTIGIA_Runtime/tests/test_mcp_preflight.py)
- [Runtime MCP failure classification tests](../VESTIGIA_Runtime/tests/test_mcp_diagnostics.py)

Start from [VESTIGIA: Start Here](START_HERE.md) for the full setup and recovery map.
