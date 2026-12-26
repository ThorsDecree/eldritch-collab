# Operation Welcome Home — Slice 1A configuration and preparation

This is implementation documentation for [Slice 1A](https://github.com/ThorsDecree/eldritch-collab/issues/187). It records the current precedence at the Runtime and MCP boundaries and the shared Windows preparation path. The tables describe current behavior, including legacy defaults; they do not create new policy.

## Configuration precedence

Values are resolved per setting. Runtime skips empty values after merging sources; an explicitly empty process variable can mask the same key from an env file, leaving the lower home/default value in effect. Avoid setting a variable to empty when you intend to inherit its env-file value.

| Context | Precedence, lowest to highest | Notes |
|---|---|---|
| Runtime home settings | built-in defaults → selected `home.yaml` → environment file(s) → process environment | With `--env-file PATH`, that one file replaces working-directory discovery. Without it, Runtime reads current-working-directory `.env`, then `.env.local`; process environment is applied last. CLI options override only the values they explicitly control. |
| MCP server started with `--deployment-env PATH` | MCP defaults → explicit deployment file → explicit CLI options | The profile loader requires absolute live Archive and state paths plus a deployment ID. It currently seeds `VESTIGIA_MCP_GAMETABLE_ENABLED=1` for deployment profiles unless the file sets another value. Before applying the profile, the CLI clears inherited `VESTIGIA_MCP_*` variables, so machine-global MCP settings cannot silently leak into this deployment. Non-MCP process variables are outside that isolation. Transport, host, port and dashboard CLI options override their corresponding environment settings. |
| MCP server started directly from process environment | MCP defaults → process environment → explicit CLI options | The Python CLI does not automatically read a `.env` file. Use an explicit deployment profile or launch it from a process that deliberately sets the environment. |
| MCP tunnel batch launcher | inherited process values → local `Start VESTIGIA MCP Tunnel.local.bat` overrides → launcher defaults where unset; suite routing explicitly supplies selected Runtime values | The batch launcher is not a general `.env` reader and is not the Python server's configuration loader. Its local sidecar is ignored by Git. Tunnel profile is selected by the batch argument. |
| One-shot `vestigia-mcp mail` admin CLI | compiled defaults → environment → explicit `--config`, `--state-dir`, and `--deployment-id` options | Enrollment and doctor use the chosen deployment ID as the keyring namespace. Use the same deployment ID as the MCP service that will resolve those credentials. |

### Mailroom profile fields

Mailroom is disabled unless `VESTIGIA_MCP_MAIL_CONFIG_FILE` points to an account configuration. For a private Runtime stdio deployment, put these settings in that Runtime's MCP deployment profile:

```text
VESTIGIA_MCP_MAIL_CONFIG_FILE=C:/path/to/mail-accounts.json
VESTIGIA_MCP_MAIL_PRINCIPAL_ID=the-exact-resident-id-from-home-yaml
```

Runtime passes its resolved resident ID as a trusted launch binding. The MCP profile must use that exact ID; it must not be guessed from the Home folder name. A shared HTTP deployment uses its verified OAuth subject-to-resident mapping and does not use the static principal field. Account grants and provider scopes remain separate checks.

The global MCP `.env.example` now documents these opt-in settings without enabling them or supplying a real path. It is a template, not a file automatically loaded by the CLI.

## Environment preparation

`VESTIGIA_Runtime/tools/prepare_environment.py` is the shared preparation entry point used by the Runtime click launcher and the suite PowerShell launcher.

- The Runtime click launcher prepares `Runtime/.venv`; when the sibling MCP source is present, it also installs the MCP package into that Runtime interpreter for the private stdio child. A Discord launch requests the Discord extra; ordinary web launch does not.
- `Start-VESTIGIA-Suite.ps1` calls the same helper with `--standalone-mcp`, preparing both the Runtime interpreter and `MCP_Server/.venv`. The standalone environment receives both local packages because the MCP Runtime projection imports Runtime.
- The helper checks each environment's dependency consistency, imports and source origins. The Runtime interpreter's private MCP path also checks `keyring`, the MCP SDK and the `vestigia-mcp` entry point.
- It records a local digest of the project metadata in each virtual environment. A normal repeat launch reuses a verified environment. Missing dependencies, failed probes, or changed project metadata trigger preparation from the checked-out local source; this does not fetch or update component source.
- Preparation may need network access if the Python environment is missing or a newly declared dependency is not cached. It does not touch Homes, Archives, deployment profiles, credentials, or mailbox data.

The helper is not a manifest-driven manager and does not discover or adopt arbitrary installations. It prepares the component roots supplied by the launcher.

## Safe verification

The automated checks use temporary files and source/package probes. They do not inspect real Homes, read credential values, contact a mailbox, or grant permissions. For an installed suite, the operator can run:

```powershell
Start-VESTIGIA-Suite.ps1 -PrepareOnly
```

This validates/prepares both managed environments without starting the tunnel or Runtime interface. For a Runtime-only checkout, double-clicking `Start VESTIGIA.cmd` uses the same helper for its Runtime environment.
