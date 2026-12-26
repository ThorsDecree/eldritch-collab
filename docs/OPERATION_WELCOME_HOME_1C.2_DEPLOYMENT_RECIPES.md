# Operation Welcome Home — Slice 1C.2 deployment recipes

This guide maps common deployment intentions to the existing Runtime and MCP configuration paths. It composes the checked-in examples; it does not define a new configuration loader.

Start with [VESTIGIA: Start Here](START_HERE.md), then use the authoritative component guide linked by the recipe. These examples describe current repository development `main`; follow the documentation shipped with a different installed revision.

## Who owns each setting?

| Setting or data | Owner | Read by | Notes |
|---|---|---|---|
| Stable resident ID and portable home choices | Runtime Home (`home.yaml`) | Runtime | The resident ID is explicit and can differ from the Home folder name. It is not a secret. |
| Provider keys, Discord bot token, Runtime process options | Runtime `.env` or one explicit Runtime env file | Runtime process | Runtime does not automatically search beside the Home or executable. Explicit `--env-file` selects that file instead of current-directory discovery. |
| Archive context enablement and Runtime-to-MCP deployment profile pointer | Runtime Home or Runtime env | Runtime | `VESTIGIA_CONTEXT_MCP_ENABLED` and `VESTIGIA_CONTEXT_MCP_DEPLOYMENT_ENV_FILE` are separate settings with separate effects. |
| Live/snapshot Archive roots, MCP state, deployment ID, and MCP module paths | MCP deployment env file | MCP child/server | Loaded with `--deployment-env PATH`; it is not implicitly loaded as a `.env` file. Required paths are absolute. |
| Mail account registry, resident grants, send policy | MCP Mailroom account JSON | Mailroom | Credential values stay in the OS keyring by default; the account file stores references. |
| OAuth client secrets, refresh tokens, IMAP passwords | OS credential store or explicitly selected credential backend | Mailroom provider adapter | Enrollment uses the same MCP deployment ID and state namespace that will consume the credentials. |
| Tunnel control-plane key and local pairing token | Ignored local sidecar or protected machine-local file | Tunnel launcher or Porchlight bridge | Keep these outside Git and separate from resident provider settings. |

The full precedence and environment preparation contract is in [Slice 1A configuration](OPERATION_WELCOME_HOME_1A_CONFIGURATION.md). Runtime env-file precedence is in [Runtime configuration](../VESTIGIA_Runtime/docs/CONFIGURATION.md).

## Recipe 1: one local Runtime

**Use when:** someone wants a private first conversation on one computer.

**Prerequisites:** Runtime source or a matching installed Runtime; Python 3.11 or newer for the checked-in Windows launcher; a provider choice. A hosted provider may have usage charges; a compatible local endpoint has its own resource and compatibility requirements.

1. Start with [`VESTIGIA_Runtime/.env.example`](../VESTIGIA_Runtime/.env.example). Copy it to a private `.env` and set only the chosen provider values.
2. On Windows, double-click [`Start VESTIGIA.cmd`](../VESTIGIA_Runtime/Start%20VESTIGIA.cmd). The local browser doorway is loopback-only. For other platforms or a manual path, use [Runtime setup](../VESTIGIA_Runtime/ELI5_SETUP.md).
3. Run `vestigia doctor` using the same Home and Runtime env file before relying on another doorway.

No MCP Server, Discord bot, tunnel, or module is required for this path.

## Recipe 2: Runtime with Discord

**Use when:** a resident wants a Discord doorway after the local provider/Home path works.

Use Recipe 1 first, then follow the Discord section in [Runtime setup](../VESTIGIA_Runtime/ELI5_SETUP.md). Add the `discord` extra to the Runtime environment, enable Discord in the Runtime env, and set the bot token plus intended user/channel allowlists. Keep the bot token out of `home.yaml`, source control, and screenshots. Discord access and visibility settings are separate; do not grant Administrator just for setup.

Verify with Runtime `doctor` using the same env file, then start the Discord doorway from that Runtime environment. Keep local CLI or browser available as the recovery path.

## Recipe 3: Runtime with private MCP stdio

**Use when:** one Runtime Home needs local Archive capabilities or tools from one dedicated MCP deployment.

### Archive context and browsing

Install the Runtime `mcp-context` extra and the MCP Server package in the Runtime's own Python environment. Follow the [Runtime MCP Archive client guide](../VESTIGIA_Runtime/docs/MCP_ARCHIVE_CLIENT.md). The optional Archive context switch is `VESTIGIA_CONTEXT_MCP_ENABLED=true`; its live root, optional snapshot root, and resident archive key are Runtime-side values. The resident archive key is an Archive routing hint, not the resident security ID.

### MCP deployment tools

If the Runtime also needs the selected MCP deployment's native tool inventory, add `VESTIGIA_CONTEXT_MCP_DEPLOYMENT_ENV_FILE` pointing to one absolute MCP deployment profile. A small copy-and-edit fragment is [runtime-private-mcp.env.example](operation-welcome-home/recipes/runtime-private-mcp.env.example). Its relevant fields are:

```dotenv
VESTIGIA_CONTEXT_MCP_ENABLED=true
VESTIGIA_CONTEXT_MCP_LIVE_ARCHIVE_ROOT=C:\path\to\VESTIGIA
VESTIGIA_CONTEXT_MCP_SNAPSHOT_ARCHIVE_ROOT=C:\path\to\Anima.zip
VESTIGIA_CONTEXT_MCP_RESIDENT_KEY=resident-archive-prefix
VESTIGIA_CONTEXT_MCP_DEPLOYMENT_ENV_FILE=C:\path\to\mcp-deployment.env
```

`VESTIGIA_CONTEXT_MCP_ENABLED` exposes the Runtime's bounded `mcp.archive.*` surface. The deployment-profile pointer lets the Runtime discover/call deployment tools such as `mcp.tools` and `mcp.call`. A profile pointer alone does not turn on the Archive context source.

The Runtime passes its exact configured resident ID as the trusted launch binding. If Mailroom is in the MCP profile, `VESTIGIA_MCP_MAIL_PRINCIPAL_ID` must match that Home ID exactly. Do not copy a resident display name or infer the ID from a path.

An example MCP-side profile is [mcp-private-deployment.env.example](operation-welcome-home/recipes/mcp-private-deployment.env.example):

```dotenv
VESTIGIA_MCP_LIVE_ARCHIVE_ROOT=C:\path\to\VESTIGIA
VESTIGIA_MCP_STATE_DIR=C:\path\to\mcp-state
VESTIGIA_MCP_DEPLOYMENT_ID=resident-desktop
VESTIGIA_MCP_GAMETABLE_ENABLED=0
```

Replace both path examples with absolute paths for the host OS; place MCP state outside every Archive root. The deployment loader does not expand `%VARIABLE%`, `$VARIABLE`, or `~`. Keep the file outside the repository. Give each deployment its own state directory and deployment ID. Explicit deployment profiles enable GameTable by default unless they set `VESTIGIA_MCP_GAMETABLE_ENABLED=0`.

To verify without a provider call, use Runtime's read-only [MCP preflight](../VESTIGIA_Runtime/docs/CONFIGURATION.md#read-only-runtimemcp-preflight). In a private Runtime turn, `mcp.tools` can confirm which tools the selected deployment advertises. See [Runtime MCP deployment settings](../VESTIGIA_Runtime/docs/MCP_ARCHIVE_CLIENT.md#dedicated-mcp-deployment).

## Recipe 4: standalone MCP

**Use when:** an external MCP host or explicitly managed tunnel should connect to MCP without using the Runtime private stdio projection.

Start from the MCP Server's [`.env.example`](../VESTIGIA_MCP_Server/.env.example) for key names, but remember that the MCP CLI does not automatically read `.env`. For an explicit profile, copy and edit [mcp-private-deployment.env.example](operation-welcome-home/recipes/mcp-private-deployment.env.example), then launch `vestigia-mcp --deployment-env C:\path\to\mcp-deployment.env`. The profile requires an absolute live Archive path, absolute state path outside the Archive, and a nonblank deployment ID.

For the repository's Windows tunnel launcher, use the [MCP Server setup and tunnel guide](../VESTIGIA_MCP_Server/README.md#one-click-secure-mcp-tunnel-launcher) and the local ignored sidecar. The tunnel profile and control-plane key belong to the launcher; they are not MCP Mailroom OAuth credentials.

## Recipe 5: shared MCP over authenticated HTTP

**Use when:** multiple MCP clients need a shared authenticated HTTP deployment.

Follow [Shared MCP HTTP authentication](../VESTIGIA_MCP_Server/docs/HTTP_AUTH.md). The server binds to loopback behind a trusted TLS reverse proxy; the verified OAuth subject maps to a resident and capability ceiling per request. This mode does not use the static private-stdio Mailroom principal. Mailbox resident grants and provider scopes remain separate gates. Do not point an untrusted client at an unauthenticated MCP process.

## Optional module overlays

| Module | Add to | Enable/behavior | Verify with |
|---|---|---|---|
| Mailroom | MCP deployment profile points to a separate account JSON; private stdio also sets the exact `VESTIGIA_MCP_MAIL_PRINCIPAL_ID` | Enrollment, provider scopes, resident grants, Runtime/MCP capability policy, and send policy are distinct. Start read-only and use a dedicated test mailbox. | [Mailroom guide](../VESTIGIA_MCP_Server/docs/MAILROOM.md), including its one-shot `mail doctor` |
| Porchlight | MCP process settings and a machine-local pairing token path; extension configuration stores the paired bridge URL/origin | Local loopback bridge plus explicit extension pairing. Sharing still requires the resident's separate action. | [Porchlight guide](../VESTIGIA_MCP_Server/docs/PORCHLIGHT.md) |
| Lanternslide | MCP state directory | Available as explicit MCP tools; scans are invoked deliberately and use configured Archive source/prefix bounds. | [Lanternslide guide](../VESTIGIA_MCP_Server/docs/LANTERNSLIDE.md) |
| GameTable | MCP deployment profile | Deployment-env profiles enable it by default; set `VESTIGIA_MCP_GAMETABLE_ENABLED=0` to leave it off. | [GameTable guide](../VESTIGIA_MCP_Server/docs/GAMETABLE.md) |

Modules layer onto a chosen Runtime/MCP route; do not replace its base env file with a module-only snippet. The [MCP multi-house registry](../VESTIGIA_MCP_Server/runtimes.example.json) configures MCP's `runtime.*` projection; it does not launch or configure multiple private Runtime stdio deployments. Give every Home an explicit stable ID, and use one profile per private stdio deployment.

## Verify the intended deployment

1. Run Runtime's read-only preflight with the selected Home and explicit Runtime env file. It checks the Home binding, profile shape, absolute paths, transport, and consumer-interpreter imports without launching MCP or contacting a provider/mailbox.
2. Start only the intended Runtime or MCP launcher. For Runtime stdio, use a private turn to query `mcp.tools` and inspect tool names; don't infer connection success from `--help` alone.
3. Use each module's documented read-only status/doctor checks before enabling consequential actions. For Mailroom, first confirm the enrolled account and resident grant; provider scope does not create a grant.

Different deployment IDs namespace MCP receipts and keyring references; they do not isolate mutually untrusted processes running under the same OS account. Use separate OS accounts and protected state when that stronger local boundary is required. Keep all real credentials and account registries out of the repository.
