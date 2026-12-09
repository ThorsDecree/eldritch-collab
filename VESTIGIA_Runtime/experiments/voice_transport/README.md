# Voice Foundry: Discord transport probe

`probe.cjs` is an **experimental, standalone** Phase 0 probe. It is not a Runtime adapter and does not connect to GPT-Live, call an inference provider, read the Archive, write Runtime history, transcribe audio, or retain audio. It performs one of two separate checks:

* `send`: join self-deafened and transmit one short synthesized tone.
* `receive`: join self-muted, subscribe only to the specified participant, decode their Opus packets in memory, and print packet counts. A packet with signal may be speech or background sound; this is not a transcript or proof of what was said.

The process requires an explicit single-participant consent flag, an explicit assertion that the bot is dedicated to this test, server/channel/participant IDs, and a maximum duration of 60 seconds. It refuses to join if the bot is already in a voice channel in that server. The timer includes login and connection time. It attempts to disconnect if the participant leaves, any other account enters, the Discord gateway or voice connection is lost, or the operator presses Ctrl+C. It never subscribes to anyone else. No raw audio or credentials are written to disk by the probe.

**Use a private, access-restricted voice channel with just the consenting participant.** Membership events and caches can lag the server, so automatic disconnection is an additional safeguard, not an instantaneous privacy boundary. A hard kill or power failure may leave a connection visible briefly until Discord detects it. Use a dedicated test bot, not a token for a currently running Runtime/Bridge bot: this experiment creates a separate Discord client. This probe is not designed for a group call, unattended listening, or public use.

## Setup

Requires Node.js 22.12 or newer and PowerShell 7 for the masked-token example below. Invite a dedicated test bot to the test server with **View Channel** and **Connect** permissions on the private channel; the send test also needs **Speak**. The bot needs no message-content or server-members privileged intent. Obtain the server, voice channel, and consenting participant's Discord IDs through Discord's developer mode. Do not paste a bot token into a chat or issue.

From this directory:

```powershell
npm ci --ignore-scripts
npm test
$env:VOICE_TEST_TOKEN = Read-Host -MaskInput 'Dedicated Discord test bot token'
```

Replace the three ID placeholders with numeric IDs. Run each mode separately; the consenting participant must already be alone in the voice channel:

```powershell
node probe.cjs --mode send --guild GUILD_ID --channel CHANNEL_ID --participant USER_ID --seconds 30 --consent --test-bot
node probe.cjs --mode receive --guild GUILD_ID --channel CHANNEL_ID --participant USER_ID --seconds 30 --consent --test-bot
Remove-Item Env:\VOICE_TEST_TOKEN
```

`--consent` is the participant's explicit permission for this short local receive test. It cannot supply consent on behalf of another person. `--test-bot` is the operator's assertion that the bot is dedicated to the experiment; the probe cannot independently verify that assertion. Restarting either mode requires a new command and fresh consent.

For send, the participant should report whether they actually heard the tone. `playback_complete` means the local player finished, not that Discord delivered sound or anyone heard it. For receive, speak briefly and inspect `decoded_packets` and `packets_with_signal`; no packets does not distinguish silence, permissions, unsupported encryption, or a transport failure by itself. Stop immediately with Ctrl+C at any time.

## DAVE qualification

Discord requires DAVE for ordinary voice channels. The pinned `@discordjs/voice` 0.19.2 release includes a DAVE dependency and exposes receive support, but Discord's receive protocol is not officially documented and the library does not guarantee its stability. An [upstream issue](https://github.com/discordjs/discord.js/issues/11653) reported receive decryption failures in 0.19.2; a later [upstream change](https://github.com/discordjs/discord.js/pull/11676) was merged on main. This probe is specifically an experiment, not evidence that a particular deployment or package version is reliable. Do not work around decryption failures by disabling encryption.

On 2026-12-07, one private Discord test confirmed both an audible tone and decoded participant audio; see [DISCOVERY.md](DISCOVERY.md). That single test does not qualify DAVE receive reliability across hosts, transitions, or repeated sessions.

## Optional stock-voice Live probe

`live_probe.cjs` is a separate experimental test after the two Discord-only checks. It sends the consenting participant's audio to OpenAI GPT-Live and plays a stock AI-generated voice back in the same restricted channel. Its CLI has **no resident identity context, Archive, Runtime tools, delegation backend, or persistent conversation history**. The CLI ignores transcript events rather than saving them locally. It is not a resident voice or a Runtime integration.

This probe explicitly requests `store: false`, disabling the provider's stored-session/recording feature. That is not a promise of zero retention: [OpenAI's data controls](https://developers.openai.com/api/docs/guides/your-data) describe standard abuse-monitoring logs retained up to 30 days, potentially including customer content, unless approved data controls apply. Explain this to the participant and obtain their explicit agreement before sending their audio. Use no third-party voice samples or recordings.

The maximum Discord/session duration is 30 seconds from process startup. The configurable local allowance is at most five US cents, calculated at $0.05 per minute plus a five-second finalization reserve; it stops early if reported usage reaches the allowance. Provider billing and late finalization may differ: the allowance is an estimate, not an account-enforced hard spending cap. The model is configured for client delegation, and the CLI does not invoke a backend. There is no automatic reconnection. The 48/24 kHz conversion uses basic averaging/interpolation for a test, not production audio quality. Interruption and delivered-speech accounting are not implemented.

After the Discord-only test, set the two keys in the process environment and run from this directory (PowerShell 7):

```powershell
$env:VOICE_TEST_TOKEN = Read-Host -MaskInput 'Dedicated Discord test bot token'
$env:OPENAI_API_KEY = Read-Host -MaskInput 'OpenAI project API key'
node live_probe.cjs --guild GUILD_ID --channel CHANNEL_ID --participant USER_ID --seconds 30 --budget-cents 3 --consent --test-bot --external-consent
Remove-Item Env:\VOICE_TEST_TOKEN, Env:\OPENAI_API_KEY
```

`--external-consent` confirms that the sole participant understands their audio goes to OpenAI and agrees to this specific session. `--budget-cents` is a whole number from 1 to 5; configurations whose estimated duration plus the finalization reserve exceed it are refused. The terminal reports whether Live started, whether `session.closed` confirmed finalization, usage seconds when reported, and aggregate audio counts. A missing `session.closed` means final usage is unconfirmed. Press Ctrl+C to stop. A successful local playback queue is not evidence the listener heard the output.

## Experimental delegation seam

`delegation.cjs` is a coordinator for synthetic or explicitly injected experiments; the CLI does not attach it to a backend. It keeps bounded transcript fragments in memory, labels generated speech as delivery unknown, and waits briefly for delayed input before dispatch. The snapshot is always provisional: Live does not mark a completed transcript turn. Replayed IDs are deduplicated only for the life of this process, and a missing or busy request must be repeated rather than silently reused. Closing the session signals an abort and suppresses late replies, but a backend that ignores the signal can continue running.

The injected backend's `readOnly` and `persistsTranscripts` values are trusted declarations, **not enforcement**. Before a real Runtime is connected, its capability and audience permissions, transcript retention, cancellation, and durable idempotency need their own enforced implementation. A provider `session.commentary.appended` acknowledgment means context was accepted, not that the text was spoken faithfully or heard. GPT-Live may paraphrase backend content.

`npm test` exercises the coordinator with fake backends and a simulated Live/Discord flow. With Python 3.11+ and the Runtime's dependencies installed, `python test/runtime_boundary_test.py` also exercises the existing Runtime in a disposable home with a fake provider and mocked MCP. It makes no real Archive or model request. That characterization test intentionally demonstrates that ordinary Runtime chat persists a generated response even though the fixture did not play audio; it is not a safe voice adapter.

## Experimental continuity evidence

`src/vestigia/voice_continuity.py` provides an **unwired** writer for a single participant's consented voice evidence. It stores bounded, explicitly labeled input transcript fragments, provider-generated output transcripts, backend drafts, and local playback/interruption observations as data in the existing room's `turns` table. It never treats a draft, transcript, or playback progress as proof that anyone heard specific words. `evidence_bridge.py` translates a synthetic client-delegation snapshot after checking its participant, session, and channel against the supplied scope; it does not connect a live session or capture the whole session.

Writing requires both explicit transcript-retention consent and explicit consent for inclusion in the room's ordinary history, plus caller-supplied session-authorization and disclosure-policy callbacks. Those callbacks are **hooks for trusted application policy**, not a complete permission system. A real adapter must verify the resident, participant and current audience, enforce content disclosure, and serialize consent/membership changes with the whole database operation. It must also supply separately informed consent for external audio processing. No consent is inferred from connecting to a channel.

When consent is absent, the writer creates no voice-specific table or turn. A first authorized write creates a small hash-only event index in the same database; retries and concurrent writers are deduplicated atomically. The web doorway and recent-conversation search identify these records as provisional voice evidence. Existing context-window limits still apply and may omit or truncate them; their warning remains at the start of each stored turn. This does not prevent prompt injection or guarantee that a model will reason correctly about uncertain evidence.

Room history may be used by other authorized interfaces, model calls, searches, summaries, curation, and backups. The writer does **not** implement a complete retention, revocation, or deletion lifecycle for those derived copies. Do not enable real-session persistence until that lifecycle and the actual authorization callbacks are implemented and approved. Revoking consent must stop future writes; deleting one turn alone is not proof that all derived copies are gone.

`python test/voice_continuity_test.py` exercises the writer with disposable databases and synthetic data, including a Node-to-Python coordinator snapshot, failed and concurrent retries, rollback on changed authorization, normal text-context resumption, search/UI labels, and preservation of the stable prompt-cache prefix.

## Experimental Runtime draft

`CoreRuntime.preview_voice_draft` is an **unwired experimental entry point**, exercised only with synthetic input and a fake provider/MCP response. It checks model admission before assembling attributed voice context, uses the ordinary context assembler and bounded private tool loop, and returns a draft whose delivery is unknown. It does not insert the transcript or draft into conversation turns. Ordinary `chat()` refuses the reserved `discord_voice` interface because it would persist an answer before playback.

The first experimental capability grant permits only `mcp.archive.read_text` on explicitly granted source/path pairs with an approved SHA-256. Reads must return a complete, nontruncated file matching the approved bytes; unexpected MCP result fields are removed before the result reaches Runtime receipts or inference. The normal capability registry and its existing policy checks still run. External context sources are not automatically retrieved in this voice mode; a required external source causes refusal. Voice context receipts are disabled because they can contain transcript query terms.

Each voice provider call now requires a separate `VoiceRequestGrant` from a trusted `context_review` callback. The callback receives an in-memory `VoiceRequestPreview` containing the exact rendered messages, request metadata, session scope, route, cache breakpoint, and the adapter's declared provider/model/endpoint (the endpoint can be unknown). A grant binds the complete request and declared destination by digest; a changed request, destination, audience authorization, stale grant, callback failure, or boolean-only approval is refused before that provider call. A follow-up after a tool result needs its own review. The cache breakpoint is preserved.

The preview can contain identity, history, transcript text, and linkable metadata. Keep both it and its digest private; the digest is not anonymization. The callback is synchronous and runs inside the Runtime turn lock, so it must not wait for an interactive user. The only automatic grants in this repository belong to disposable synthetic tests. This is a review mechanism, not proof of human or resident consent, a content classifier, a prompt-injection defense, or a guarantee about provider transport. The adapter declares its destination; it is not independent network attestation. A real design still needs an informed consent flow, content-selection policy, revocation handling and output-disclosure review. Runtime/MCP receipts may already contain an approved tool result before a later provider request is refused.

For the **first** provider call, an experimental two-step API lets a trusted host call `prepare_voice_draft`, inspect the resulting preparation and grant that exact preview after the Runtime lock is released. `complete_prepared_voice_draft` takes that one-use preparation and grant, reassembles current context under the lock, and refuses changed content, destination, session authorization or an expired preparation. Preparations have a bounded 1-300 second lifetime and can be canceled; a timer clears the preparation's internal reference after expiry, but cannot erase copies held by a reviewer. After dispatch starts, cancellation still depends on the session authority and cannot recall a request already sent.

This preparation API is not wired into the Discord bridge or session governor. A trusted host must own and settle any governor claim, cancel pending preparations when a session ends, bound how many previews it retains, and avoid logging their content. The preparation covers only the initial request: a later call containing a tool result still uses the synchronous `context_review` hook and has no interactive pause/resume path. Context assembly and model-admission policies may create their usual local audit records even though the preview itself is not persisted by this mechanism.

`runtime_preview.py` translates a coordinator snapshot into this draft path using only fresh, attributed human fragments; it neither invokes a live session nor treats prior generated speech as heard. It does not carry earlier Live conversation context into the backend. The resulting draft is not an instruction to speak and has no verified delivery status.

**Do not connect this path to real Discord sessions yet.** The grants require explicit consent for Runtime/tool audit retention and trusted session, request-review and output-disclosure callbacks, but those hooks do not verify Discord membership or classify private data by themselves. Resident identity, memory and room history may enter the model context, so a real disclosure policy must cover the entire generated answer, not only Archive tool results. Runtime and MCP audit records may retain paths or approved file content; this is separate from transcript retention. Trusted plugins and the MCP server are not OS-sandboxed by this grant.

The preview deliberately skips chat middleware, queued reflections and resident-control execution; it refuses homes requiring a first statement. It has no live adapter or full retention/deletion lifecycle. Cancellation is cooperative: it rechecks authorization after blocking calls, but cannot guarantee that an in-flight provider or MCP request stops immediately. A real adapter must also check authorization before delivering a draft, preserve current participant state, handle prompt-injection risk, and implement the remaining consent and budget policy.

`python test/voice_authority_test.py` tests the synthetic draft, exact-file and audience restrictions, output disclosure, malformed or changed results, revocation, and refusal of unapproved actions. It makes no live provider or Archive request.

## Experimental session governor

`vestigia.voice_governor` and `governed_preview.py` add a **synthetic-only**, single-human session path. Opening it requires separate explicit inputs for participation, external audio processing, backend inference, and Runtime audit retention; these trusted inputs are not independently verified consent records and do not enable transcript retention. The caller also supplies trusted current-audience and disconnect callbacks. Membership changes, withdrawal, deadlines, or exhausted reservations stop the session and request disconnection; a blocking database cannot delay that request. Callback success means only that the request was accepted, not that Discord or the provider actually disconnected.

Before calling the Runtime, this path atomically claims each session/delegation ID in the existing Runtime database and reserves a bounded number of application-level model calls. A duplicate never dispatches another inference or replays a draft. After an interrupted process, a previously claimed request is **uncertain** and cannot automatically be retried, even if the original call never reached the provider. Existing session IDs cannot be reopened. These guarantees apply only to callers using this governor, not to the separately exposed preview entry points or SDK/network retries. The ledger holds linkable hashes, timing, statuses and cost counters, but no raw IDs, audio, transcripts, or draft text; hashes are not anonymization. The owner marker is an in-process coordination value, not a security credential.

The per-session allowance reserves a caller-supplied voice rate through the configured duration plus a finalization buffer, and caller-supplied estimates for bounded backend calls. Its meter shows elapsed voice cost through the current time or the **disconnect request**, plus reserved amounts; it does not know the provider's final close time, actual token charges, credit eligibility, or invoice. Delayed timers and failed disconnections may exceed these estimates. Independent sessions can each spend their own allowance, and this is not an account- or organization-enforced cap. The application-level model-call bound does not cap SDK retries or token pricing.

The governor's callbacks and flags do not independently establish current membership, informed consent, content disclosure, or successful cancellation. A live integration must supply authoritative event handling, recheck permission immediately before audible delivery, coordinate shutdown across processes, account for Runtime/MCP audit retention, implement a broader budget policy and retention lifecycle, and deal with process failure (when a timer cannot request disconnection). Session and tool audit records can retain data independently of the metadata-only governor ledger. Do not use this synthetic path as authorization for a live voice session.

`python test/voice_governor_test.py` exercises consent inputs, budgets, audience changes, disconnect requests, duplicate and concurrent claims, database stalls and abrupt process exit using temporary databases and no network. `python test/voice_authority_test.py` also exercises the synthetic governed preview and revocation during mocked provider and MCP calls.

## Experimental transport-to-Runtime bridge

`runtime_channel.cjs` and `session_bridge.py` provide a bounded private-pipe seam between an injected Node coordinator and the governed Python preview. The stock probe CLI does **not** launch a worker or attach a Runtime; the only end-to-end worker in this tree is a synthetic test fixture. Its test-only launcher uses a fixed fixture entry point, no shell, a minimal environment and a bounded bootstrap frame on stdin. It is not a production worker launcher. Each Python bridge requires a `VoiceRuntimeTarget` with a named non-default route ID, absolute home path, resident ID and room ID. It checks those values against the Runtime config, database path and voice scope at startup and again around delegation. The host supplies this descriptor from its trusted deployment configuration; the ID is not independently resolved against an MCP registry by this experiment. The synthetic fixture targets only a disposable `synthetic-fixture` home. A trusted host must still supply the private child process, separate consent inputs, file grants, disclosure policy and limits. The transport supplies its observed channel membership and stops the session if its worker fails. There is no public socket, production consent interface, real disclosure classifier, or production access policy here.

The Python side accepts strictly sequenced, short-lived membership leases and checks the session, guild, channel, participant and bot against its fixed scope. A changed audience, expired lease, malformed frame, worker loss, cancellation or shutdown closes the bridge. A dedicated reader and watchdog can revoke authorization while backend work is blocked. The Node side rechecks its transport guard, observed member list and a recent acknowledged lease before dispatch and before relaying a result; the coordinator checks again immediately before sending commentary. The probe also checks observed membership before queuing each output audio chunk. The governor's durable claim prevents a second inference even if a duplicate reaches it.

These are checks against the transport's **observed** state, not proof that Discord events or its cache are complete or instantaneous. The private pipe and its endpoints must be trusted; the lease is not an identity credential. Process scheduling, queued messages and network events leave unavoidable timing windows. A provider or MCP request already in flight may continue after revocation, and stopping or killing the local worker does not prove the remote request was cancelled. The pipe temporarily carries attributed transcript fragments and draft text in memory; Runtime/MCP audit records may retain separate data. No delivery or consent for transcript persistence is implied.

`npm test` covers the Node-only transport and channel tests. With the Runtime's Python dependencies installed, `node --test test/session_bridge_integration.cjs` also starts a disposable Python worker with a fake provider and mocked MCP, crosses the real private pipes and Runtime tool loop, and checks interruption and worker loss. Set `VOICE_BRIDGE_TEST_PYTHON` to the desired Python executable if `python` on PATH is not the Runtime environment. `python test/session_bridge_test.py` separately exercises the lease and concurrent shutdown. The Windows CI job runs these tests; none connects to Discord, OpenAI, or a real Archive.
