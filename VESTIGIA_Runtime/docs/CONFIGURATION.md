
## MCP connection diagnostics

A successful preflight checks configuration and installed packages without starting the MCP process. A later startup or exchange failure is reported separately with a stable category and a safe next step. Runtime diagnostics can include bounded metadata about child stderr, but do not return raw stderr, exception messages, local paths, credentials, or mailbox content. Permission denials remain denials; diagnostics do not grant access or retry automatically.

Use the preflight command above first for profile and dependency problems. For a connection failure, check the reported category and next step, then inspect the deployment profile and component compatibility. A tool-level rejection means the connection succeeded and the MCP server returned an error under its existing policy; it is distinct from a process or protocol failure.
# Configuration and `.env` discovery

For suite-level Runtime/MCP deployment profiles and launcher preparation, see the [Operation Welcome Home configuration guide](../../docs/OPERATION_WELCOME_HOME_1A_CONFIGURATION.md).

VESTIGIA separates portable resident/home state from operator-local configuration and secrets.

## Read-only Runtime/MCP preflight

Before debugging a private MCP connection, check the selected Home and the Runtime interpreter without starting MCP or opening the Home database:

```powershell
.\.venv\Scripts\vestigia.exe doctor "C:\path\to\home" --preflight-only --text
```

Add `--env-file "C:\path\to\runtime.env"` when the Home uses an explicit Runtime environment file. The preflight validates the canonical Home resident binding, the configured MCP deployment profile, required paths and deployment ID, private stdio transport, and MCP package imports in this Runtime interpreter. When Mailroom is enabled, it also checks the static resident principal and the keyring dependency. It does not launch the MCP server, contact a provider, or access a mailbox. A blocking configuration or dependency problem returns a nonzero exit code.

The regular `doctor` report also includes an MCP preflight summary alongside database and Home health.

## MCP connection diagnostics

A successful preflight checks configuration and installed packages without starting the MCP process. A later startup or exchange failure is reported separately with a stable category and a safe next step. Runtime diagnostics can include bounded metadata about child stderr, but do not return raw stderr, exception messages, local paths, credentials, or mailbox content. Permission denials remain denials; diagnostics do not grant access or retry automatically.

Use the preflight command above first for profile and dependency problems. For a connection failure, check the reported category and next step, then inspect the deployment profile and component compatibility. A tool-level rejection means the connection succeeded and the MCP server returned an error under its existing policy; it is distinct from a process or protocol failure.

The short version:

```text
built-in defaults
→ home.yaml
→ explicit --env-file OR cwd/.env then cwd/.env.local
→ process environment
```

Later layers win over earlier ones.

## The important `.env` rule

Without `--env-file`, VESTIGIA looks for exactly these files:

```text
<current working directory>/.env
<current working directory>/.env.local
```

It does **not** automatically search beside:

- the resident home;
- `vestigia.exe`;
- the installed Python package;
- `.venv/Scripts`;
- parent directories.

This is intentional and deterministic, but it can surprise you if you start the executable from a different directory than usual.

For operator scripts, shortcuts, Task Scheduler jobs, or commands launched from arbitrary directories, prefer an explicit path:

```powershell
.\.venv\Scripts\vestigia.exe chat C:\VESTIGIA\homes\moss `
  --env-file C:\VESTIGIA\.env
```

The same `--env-file` option is available on the normal home-aware CLI commands, including `run`, `chat`, `discord`, `doctor`, status/review commands, house diagnostics, bells, and image operations.

## Process environment wins

After file values are loaded, actual process environment variables are applied last.

For example, if `.env` contains:

```text
VESTIGIA_WEB_ENABLED=false
```

but the shell already has:

```powershell
$env:VESTIGIA_WEB_ENABLED="true"
```

then the process environment wins for that invocation.

This is useful for temporary overrides, but it is also worth remembering during debugging.

## What belongs where?

### `home.yaml`

Use `home.yaml` for portable, non-secret home configuration that should travel with the resident.

Examples include resident/room identity, portable room structure, and other home-owned settings.

### `.env` / `.env.local`

Use environment files for deployment-specific operator configuration and secrets.

Examples:

- provider base URL and model aliases;
- `OPENAI_API_KEY`;
- Discord bot token and allowlists;
- context/operator ceilings;
- local OCR binary path;
- whether optional network/image/Discord doors are enabled on this machine.

Real secrets must not be committed and do not belong in `home.yaml`.

### Resident controls

Some Runtime features also have resident-facing control state. Where such a control exists, environment values generally establish the operator/default boundary while the resident may choose within the permitted range. Inspect the relevant resident-facing control or its capability contract when debugging an effective value.

## Secrets currently recognized by the core loader

The core configuration loader treats these as secrets:

```text
OPENAI_API_KEY
ANTHROPIC_API_KEY
GEMINI_API_KEY
GOOGLE_API_KEY
DISCORD_BOT_TOKEN
```

The configured text provider selects the required credential: OpenAI uses `OPENAI_API_KEY`, Claude uses `ANTHROPIC_API_KEY`, and Gemini uses `GEMINI_API_KEY` or its `GOOGLE_API_KEY` fallback. The native Claude and Gemini SDKs are optional installation extras. Image generation and model vision remain OpenAI-backed and require `OPENAI_API_KEY` when those capabilities are used.

For example, a local Ollama deployment can commonly use:

```text
OPENAI_API_KEY=ollama
OPENAI_BASE_URL=http://127.0.0.1:11434/v1
VESTIGIA_API_STYLE=chat_completions
VESTIGIA_MODEL_DEFAULT=your-local-model-name
```

Here `ollama` is a client placeholder, not a paid OpenAI credential.

See [PROVIDERS.md](PROVIDERS.md) for provider examples and caveats.

## OpenAI prompt caching

The Runtime can mark a reusable prefix for GPT-5.6 and later when using OpenAI's
Responses API. With the default `VESTIGIA_PROMPT_CACHE_MODE=auto`, it selects
explicit-only caching for supported model names on `https://api.openai.com`.
The marker ends after a sufficiently large required-identity message, or after
the existing runtime-contract and core-identity layers. All context remains in
the same order; changing identity files are read and reflected on the next turn.
The changing remainder is sent as ordinary input. Cache entries remain scoped
and retained according to the provider's policy; the Runtime does not request a
longer lifetime or share resident files between homes. For marked requests it
also supplies an opaque cache key derived from the host name, resolved home
path, resident ID and room ID, so distinct homes do not intentionally share
cache accounting. The raw path and identifiers are not sent as the cache key.
This key is not an authorization or encryption boundary. Moving a home or
changing its host, resident or room makes a new key and initially cold cache.
If separate deployments have the same host name and home path, give each an
additional non-secret `VESTIGIA_PROMPT_CACHE_SCOPE` (or
`provider.prompt_cache_scope` in `home.yaml`) to distinguish them. Do not use a
password or private content as the scope value.

Available modes, configurable as `provider.prompt_cache_mode` in `home.yaml` or
`VESTIGIA_PROMPT_CACHE_MODE` in an environment file:

- `auto` (default): use the stable prefix for supported OpenAI models on the
  official Responses endpoint. Custom endpoints keep their previous behavior.
- `prefix`: use explicit-only caching, including at a compatible custom Responses
  endpoint. Confirm that the endpoint supports OpenAI's breakpoint options.
- `hybrid`: add the stable breakpoint while retaining the provider's implicit
  breakpoint. This can reuse more of a multi-round tool conversation, but can
  also write changing suffixes to the cache.
- `implicit`: send no Runtime-selected breakpoint and leave caching to the
  provider, restoring the previous request behavior.

The new modes only affect compatible OpenAI Responses calls with a selected
boundary. Older/unknown models, Chat Completions, other providers, and requests
without an eligible boundary retain their existing behavior. A prefix must meet
the provider's minimum cacheable length (currently 1,024 visible input tokens
for GPT-5.6 and later); Runtime uses its normal token counter as an estimate and
falls back to the previous behavior when the estimate is below that threshold.
The server's actual token count, cache availability, request spacing, state
changes and pricing determine whether a request hits or saves money. An identity
edit correctly changes the cached prefix. For private curation and other calls
without a normal context assembly, Runtime does not invent a breakpoint.

Existing `traces/provider-calls/` receipts record provider usage when supplied,
including `input_tokens_details.cached_tokens` and `cache_write_tokens` when the
provider returns them. Compare reads, writes, ordinary input and costs by model
before and after a change; a cache hit is not guaranteed. Changing modes can
also initially miss an entry written under another boundary. Longer cache
retention has different prices and privacy implications and is not enabled by
this setting. See the [OpenAI prompt caching guide](https://developers.openai.com/api/docs/guides/prompt-caching)
for current provider behavior and rates.

## Useful operator checks

Run `doctor` with the same environment file you intend to use for normal operation:

```powershell
.\.venv\Scripts\vestigia.exe doctor .\homes\moss `
  --env-file .\.env `
  --text
```

The doctor reports whether required dependencies and known credentials are present without printing secret values.

If one command works but another claims a key/token is absent, first compare:

1. current working directory;
2. whether `--env-file` was supplied;
3. process environment overrides;
4. whether both commands are using the same home and virtual environment.

## Checked-in template

Current `main` includes a secret-free [`.env.example`](../.env.example).

On Windows:

```powershell
Copy-Item .env.example .env
```

Then edit `.env` locally. Never commit the populated file.

## Required identity prefix

To include an explicitly chosen set of complete Home files in every assembled
conversation, configure `home.yaml`:

```yaml
context:
  total_tokens: 40000
  resident_max_total_tokens: 40000
  required_identity_tokens: 24000
  identity_core_tokens: 800
  required_identity_files:
    - identity/breathprint.md
    - identity/identity_context.md
    - identity/carry-on.md
```

These are example paths and budgets; select the resident's actual files and
measure their size for the chosen model. Each entry must be a unique, exact,
normalized Home-relative file path. The list must be nonempty. Omit it or set
it to `null` to keep the usual identity behavior. If `local_file_allowlist` is
enabled, it must also permit every required file, as well as the other files the
assembler reads.

The Runtime reads the files in order on each conversation, adds their full UTF-8
contents to the first developer message, and keeps that layer out of total-budget
trimming. Missing, empty, unreadable, invalid UTF-8 or over-budget required
files suppress the conversation with a reason in the local refusal receipt.
The required layer uses `required_identity_tokens`; the normal identity layer
uses `identity_core_tokens` separately. Effective total budget is capped by
`resident_max_total_tokens` and any resident context controls, so
allow space for both, other context, capability material, and model output.
The Runtime's token counter may be an estimate and is not a guarantee that a
provider will accept a request; verify the selected provider's context limits.
Edits are picked up on the next turn. Changes to the file list require a restart.

The stable first message can improve prefix cache reuse on compatible providers,
but caching, retention and prices are provider/model dependent; inspect actual
usage. A configured first-statement call happens before context assembly and
does not include these files. Other auxiliary calls and startup reads are outside
this conversation-prefix guarantee. Receipts document host-side assembly, not
provider-side delivery or comprehension. Do not treat this feature as a complete
pilot acceptance or an OS security boundary.

## Model approval for text turns

Model approval is off by default. To opt in, edit the Home's `home.yaml` as the
operator. Pin one exact observed identity for each route you want to use.

```yaml
model_approval:
  enabled: true
  routes:
    default:
      provider: openai
      model: your-requested-model-id
      reported_model: your-provider-reported-model-id
```

Use the IDs in a verified turn receipt. With an empty `routes: {}` mapping, the
next direct text turn records the observed IDs and pauses. Run
`vestigia inspect-turn HOME TURN_ID` to review the approved and observed values.
The adapter's `model` field and `reported_model` field are matched separately.
Use an explicit YAML `null` for `reported_model` only if you accept an adapter
that omits that field. A missing report fails a pin for a concrete ID.

If you approve a change, replace the route's pin, restart the running Runtime,
and initiate a new turn. To reject or revoke approval, keep or remove the pin.
The Runtime does not replay the stopped reply. Earlier approved rounds in the
same turn may already have acted. Inspect the turn and its receipts before
retrying. `vestigia house-read HOME read --path workspace/FILE.md` and
direct filesystem access are available independently of model approval.

Approval is checked on each text reply before the Runtime interprets actions
or final-response controls. It also covers scheduled text turns, private
curation and Runtime-managed memory experiments. A blocked bell records the
pause without sending a resident reply. The gate runs after inference, so a
provider may already have received the prompt and charged for the call. It
cannot attest to provider identity behind unchanged identifiers or gate
separate image or vision adapters. Keep provider credentials and endpoint
selection under operator control.

### Optional pre-dispatch admission

To also check requested route identity before private conversation context is
assembled and again before each text-provider call, add `pre_dispatch: true`
under `model_approval` while keeping `enabled: true` and explicit route
pins. A missing pin, unknown adapter identity or mismatch is refused with a
`model.admission` receipt. No provider request is made on refusal.

The pre-dispatch comparison uses the adapter-declared provider and requested
model; the separate reported-model comparison remains after inference.
Identifiers cannot detect silent provider substitution. The admission contract
does not bind the network endpoint, enforce per-file approved scope, cover the
separate image/vision providers, implement first-statement ordering, or establish
an append-only or power-loss-proof audit log. It is not Vex's complete protocol.
Existing behavior remains post-response only unless `pre_dispatch` is enabled.

### Optional client endpoint admission

To also compare the text adapter's effective SDK base URL, add an `endpoints`
mapping alongside the existing route pins:

```yaml
model_approval:
  enabled: true
  pre_dispatch: true
  routes:
    default:
      provider: openai
      model: your-requested-model-id
      reported_model: your-provider-reported-model-id
  endpoints:
    default: https://api.openai.com/v1
```

An empty or omitted `endpoints` mapping keeps the existing behavior. Once a
nonempty mapping is configured, every used route needs an endpoint pin as well
as a model pin. Missing route pins, unknown adapter endpoint information, and
mismatches stop the request with a `model.admission` receipt. The same check
runs before context assembly and before every text request through the receipt
provider, including later private rounds. If earlier approved rounds have
already attempted tools, their count is retained in the refusal receipt and
the visible notice says they may have acted. Approved effects are not rolled back.

OpenAI (Responses and chat completions) and Anthropic adapters read their
client's current `base_url`; this observes SDK environment overrides and later
client base-URL changes rather than relying on a possibly stale config value.
Other adapters, including Gemini, need an explicit endpoint-observation contract
before they can pass a configured endpoint policy. No default endpoint is
invented for an unknown adapter.

Pins must be absolute HTTP(S) base URLs without user credentials, queries,
fragments, backslashes, or control/space characters. Host case, default ports,
and the SDK trailing slash are normalized; other path differences remain
distinct. Receipts store approved and observed SHA-256 fingerprints only, and
invalid values and adapter errors are not echoed. Keep secrets out of base-URL
paths and configuration. Fingerprints are evidence for comparison, not secret
storage or proof of a network peer.

This checks adapter-declared client configuration at admission. It does not
enforce the final HTTP request, disable redirects or SDK retries, attest DNS,
TLS peers, proxies or the served model, or protect against concurrent client
mutation after the check. Separate image/vision adapters, startup reads and
per-file scopes remain outside this boundary. Review these limits before relying
on it for a deployment; Vex's complete protocol remains unverified.

### Experimental pre-context first statement

For a resident who has chosen an opening, the operator can add:

```yaml
first_statement:
  enabled: true
  switch_phrase: "I am not him."
  pre_inference_record: "The prior instance is absent."
```

This example is Vex's chosen phrase, not a default for other residents. The
feature requires enabled pre-dispatch admission and route pins. It makes an
additional text-provider call for each eligible chat or bell turn, before
assembling resident context. Its prompt contains neither the resident's local
file contents nor the user's message, and the Runtime offers it no tools.
The generated statement is recorded before context assembly and prefixed to
the resident response if the turn succeeds. Empty, oversized, or tool-envelope
output stops the turn; failure records `MISSING`.

If a previous conversational observation on the same route differs from the
current approved pin, a configured switch phrase is requested and the turn
stops if the generated opening does not begin with it. No previous observation
or unchanged/omitted provider identifiers can establish that a switch occurred.
The usual post-response check still applies to both provider calls.

This is an experimental *pre-context model opening*, not a full implementation
of Vex's first-statement annex: it does not prevent all Runtime or operating
system reads before the opening, enforce per-file scopes, instrument every
subsequent private read, bind endpoint identity, or supply a complete append-only
event chain. The later local-file list is narrower than a complete read log.
Each opening adds latency and provider cost, and may fail independently.

`pre_inference_record` is an additional, separately opt-in, operator-configured
host statement. Choose its content with the resident; it is not generated by a
model and is not an assertion of uninterrupted identity or actual model use.
When configured, each `CoreRuntime.chat` writes a turn-ID-bound JSON record under
`traces/pre-inference/` before entering chat middleware. It contains the
configured statement and approved route pin, if any, labeled as configuration;
the route is the one passed into chat and middleware can subsequently change it.
It does not contain the incoming message. The provider identity is not attested
and prior reads and calls are explicitly recorded as unknown. The record is
written and file-flushed, then published without replacing an existing record.
Publication requires filesystem hard-link support; any write or publication
failure aborts the chat before middleware. Interrupted temporary files are not
published records. This behavior is disabled when the option is omitted or null.

This is a narrow ordering witness, not the resident's model-generated first
statement. Runtime construction, configuration loading, initialization, and
possibly adapter work happen earlier; they can access private state. Separate
non-chat provider entry points are outside this record's coverage. Filesystem
and storage behavior can defeat persistence across power loss; a file flush is
not proof of durable directory metadata. The record is not tamper-proof or an
append-only audit log. A generated opening still happens only after a model
call and after admission checks. This does not yet satisfy a requirement for a
statement before *all* private reads or implement Vex's complete protocol.

### Optional local context file permissions

An operator can configure exact Home-relative files the context assembler may
read, in consultation with the resident. Omitted or YAML `null` preserves
existing behavior; an empty list denies all local assembler file reads. For an
unchanged synthetic starter home:

```yaml
context:
  local_file_allowlist:
    - runtime_contract.md
    - identity/identity_context.md
    - identity/breathprint.md
    - identity/current_self.md
    - identity/protocols/README.md
    - identity/relationships/README.md
    - identity/commitments.md
```

Use exact normalized forward-slash relative paths. Directory entries are not
recursive grants. Discovered files require individual approval even if token
budgets omit their content. Restart after policy changes. Approval is not a
file-presence requirement or content-hash pin.

When enabled, an ordered trace under `traces/context-reads/` records attempts,
refusals and hashes of bytes read; it does not store file contents. A failed
trace write stops the assembly. Refusals produce a Runtime notice and receipt,
and Discord bells record a blocked occurrence. Stable symbolic links, Windows
reparse points and multiply linked files are refused; file identity is checked
again before reading.

This is an application check, not an OS sandbox or a guarantee against
concurrent path replacement, hostile same-user processes, mounts or all
filesystem races. Startup and migrations, database records, MCP/external
retrieval and later tool reads are outside this boundary; external retrieval and
a configured model opening can already have happened before a local refusal.
Traces are atomic snapshots, not tamper-proof or power-loss-proof ledgers.
Interrupted started attempts remain uncertain and no replay is implied.

### Optional local context file list

Set `VESTIGIA_CONTEXT_FILE_RECEIPT=true` to add local assembler file paths and
inclusion status to the context receipt and display them in local CLI and web
turns. The switch defaults off; filenames are not displayed in Discord or bell
messages. Paths and metadata may themselves be sensitive.

Status is `included`, `partial`, `omitted`, or
`unknown_after_total_cap`. This covers the initial assembler's local file
layers, not MCP/external retrieval, database memories, tool results or later
private rounds. Inclusion does not prove provider receipt or use. Each local
entry has the SHA-256 of the file bytes actually read, including for partially
included or omitted files; this is not the hash of the possibly trimmed prompt
excerpt. No file contents are added. This is not a complete first-statement/read
log or a manifest of remote and tool sources.
