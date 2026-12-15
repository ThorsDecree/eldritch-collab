# Voice Foundry: experimental Discord probe

This directory contains an experimental, standalone voice probe. It is not a released Runtime adapter. The default CLI does not connect to Runtime or read the Archive; the separately opted-in `runtime_canary_operator.cjs` composes the Live probe with a governed Runtime worker. Neither path saves conversation history by default.

## What the probes do

- `probe.cjs` performs a short Discord send or receive check.
- `live_probe.cjs` performs a separately consented GPT-Live session in a restricted test channel. It defaults to a stock voice; an optional private profile can select a saved custom voice. The voice frontend is instructed to route each participant turn through client delegation before giving a substantive reply.
- `runtime_worker_launcher.cjs` starts a minimized Python worker with an explicit Runtime target, install-root and env-file paths, consent record, limits, and one to 32 Archive file grants. The selected root must contain both the Runtime home and env file; when omitted, the root is the home itself. Paths are canonicalized before launch and checked again in Python. `runtime_worker.py` binds that session to the governed bridge over bounded JSON-lines IPC. A trusted caller may inject this path into `live_probe.cjs`; the ordinary standalone probe remains disconnected from Runtime.

Use a dedicated test bot and a private channel with one consenting participant. Make the audio processing, AI-generated speech, and any data retention clear to the participant. The Live probe requests `store: false`; that setting is not a Zero Data Retention guarantee. Check the provider's current data controls and make sure the participant explicitly agrees before sending audio. Do not use another person's voice or recordings without their consent.

## Local setup

Use Node.js 22.13 or newer. From this directory:

```powershell
npm ci --ignore-scripts
$env:VOICE_TEST_TOKEN = Read-Host -MaskInput 'Dedicated Discord test bot token'
```

Run the Discord-only send or receive check with the appropriate server, channel, and participant IDs:

```powershell
node probe.cjs --mode send --guild GUILD_ID --channel CHANNEL_ID --participant USER_ID --seconds 30 --consent --test-bot
node probe.cjs --mode receive --guild GUILD_ID --channel CHANNEL_ID --participant USER_ID --seconds 30 --consent --test-bot
```

The participant must be alone in the channel and present for the test. Stop with Ctrl+C at any time. A local playback or packet result does not prove what another person heard.

## Optional Live canary

A Live session sends the participant's audio to the provider and plays AI-generated speech back. Use a short duration and explicit consent flags. The token identifies the bot that will actually join:

```powershell
$env:DISCORD_BOT_TOKEN = Read-Host -MaskInput 'Discord bot token'
$env:OPENAI_API_KEY = Read-Host -MaskInput 'Project-scoped API key'
node live_probe.cjs --guild GUILD_ID --channel CHANNEL_ID --participant USER_ID --seconds 20 --budget-cents 3 --consent --external-consent
```

For the custom-voice path, keep the profile and any session-instructions file local and private. Set `OPENAI_PROJECT_ID` to the project that created the voice and use a key authorized for the required Live access. The probe sends the project header and refuses custom mode without the project ID.

```powershell
$env:OPENAI_PROJECT_ID = Read-Host 'OpenAI project ID'
node live_probe.cjs --guild GUILD_ID --channel CHANNEL_ID --participant USER_ID --seconds 20 --budget-cents 3 --consent --external-consent --voice-profile .\voice-profile.local.json --voice-binding BINDING_ID
Remove-Item Env:\DISCORD_BOT_TOKEN, Env:\OPENAI_API_KEY, Env:\OPENAI_PROJECT_ID
```

Keep the profile, voice description, script hint, provider identifiers, and credentials out of Git and chat. The custom probe selects a saved voice; it does not create one or connect it to Runtime. The successful standalone session confirmed that the configured project could start this Live path. It did not validate the Runtime integration.

## Experimental Runtime worker wiring

Only a trusted host should compose the worker with the Live probe. The launcher's process environment is allowlisted and excludes Discord credentials, provider API keys, `NODE_OPTIONS`, and `PYTHONPATH`; the Python worker reads configuration only from the explicitly selected env file under the selected Runtime install root. No secret value crosses the worker protocol. Bootstrap consent, session identity, limits, and one to 32 pinned Archive file grants are required; this module does not collect consent or choose files for the caller.

```js
const { runLiveProbe } = require("./live_probe.cjs");
const { createRuntimeDelegationFactory } = require("./runtime_delegation.cjs");
const { createRuntimeWorkerLauncher } = require("./runtime_worker_launcher.cjs");

const sessionConsentController = new AbortController();
// Connect the trusted host's consent-withdrawal control to abort().
const createDelegation = createRuntimeDelegationFactory({
  launchWorker: createRuntimeWorkerLauncher({
    pythonExecutable: ABSOLUTE_PYTHON_PATH,
    runtimeTarget: EXPLICIT_RUNTIME_TARGET,
    runtimeRoot: EXPLICIT_RUNTIME_INSTALL_ROOT,
    envFile: ENV_FILE_INSIDE_RUNTIME_ROOT,
    consent: SESSION_CONSENT_RECORD,
    limits: SESSION_LIMITS,
    archiveFiles: EXPLICIT_PINNED_ARCHIVE_FILE_GRANTS,
  }),
  reviewRequest: async (preview, { identity, signal }) => {
    // Present the exact request to an authorized reviewer. Return true only
    // after explicit approval; never log or persist this in-memory preview.
    return await presentForReview(preview, { identity, signal });
  },
});

const result = await runLiveProbe(options, discordToken, apiKey, {
  ...dependencies,
  createDelegation,
  consentSignal: sessionConsentController.signal,
});
```

The reviewer receives the full provider destination and exact messages in memory. If the host omits the reviewer, every Runtime provider request is denied. Review frames are size-limited and tied to the preview digest; cancellation, stale review replies, identity mismatch, or audience change fail closed. Review timeout aborts the reviewer's signal. A trusted host can withdraw session consent by aborting `consentSignal`, which stops audio capture/playback, closes Runtime delegation, and requests provider finalization. The standalone CLI does not create or accept this Runtime consent signal.

When a Runtime worker is connected, `runLiveProbe` waits for its bounded shutdown handshake and stdio closure before returning. Its result records whether the bridge closed, delegations drained, and the child exited without a timeout; an unconfirmed drain makes the probe fail rather than reporting a clean Runtime shutdown.

The Live probe enables `@discordjs/voice` diagnostics and reduces recognized DAVE session, transition, and decrypt events to aggregate counters in `diagnostics.voiceTransport`. Raw debug messages are never retained or printed; they can contain transport addresses or native error text. In the Runtime operator output, these counters are available as `voiceEvidence.voiceTransport`. A Discord connection that fails to reach `Ready` is reported as `voice_ready_timeout` when the library rejects its readiness wait with `AbortError`; this occurs before Live starts and does not trigger an automatic reconnect.

### Local voice-session diagnostics

The Runtime-supervised invitation host writes a bounded metadata trace for each human-approved session to `<runtime-home>/traces/voice_session_telemetry/voice-session-telemetry-<random-id>.jsonl`. These traces are separate from room history and are written whether transcript/history retention was declined or approved. They record the two retention choices as booleans, setup and playback transitions, aggregate Live event counts, sanitized local errors, worker startup stages and timings, per-turn gate decisions and outcomes, worker request stages/status/reasons, the stop reason, and worker shutdown receipt. A final `probe_finished` record includes the latest 48 playback events plus `playbackTraceDropped`, the number of older events rolled out of that snapshot, the transcript-gate timeline, and bounded audio-queue counters. Each event has a monotonically increasing `sequence` so gaps reveal rolled or unwritten records. The random trace ID is local to the file and is not an invitation, Discord, provider, or Runtime session ID.

Runtime request snapshots carry every fresh participant transcript fragment and at most the newest prior context that fits within the evidence bridge's 100-fragment limit. Earlier turns remain in Runtime room history when retention was separately approved. The session keeps a rolling in-memory transcript and event-deduplication window, capped by default at 1,024 events and 32 KiB of transcript text. It evicts older generated-output or already-consumed fragments first. If an unusually large unconsumed input turn must be dropped to stay within the cap, that turn receives a brief spoken request to repeat it; the voice session and Runtime bridge remain available. Rolling, dropped-input counts, retained sizes, and coordinator close reasons are recorded as metadata without transcript text. If one fresh turn alone exceeds the 100-fragment request limit, that request is rejected with a bounded reason instead of being silently truncated. A Runtime answer above the 480-byte speech limit is replaced with a brief spoken prompt to ask for a summary; the answer is never partially relayed. Runtime audio waits behind the same transcript authorization gate, then drains through a backpressure-aware queue. The queue holds up to 16,384 chunks or 64 MiB in memory and rolls out the oldest chunks if that bound is reached; it never writes audio to disk. A rollover can clip the beginning or create a gap in a delayed reply, and its dropped-chunk/byte counts appear in telemetry. Queue-discard events also include a bounded reason and per-discard chunk/byte counts; the playback trace marks participant speech start and settlement. Queue rollover and normal stream `drain` events do not end the voice session. If a Runtime reply prompt is not acknowledged within 10 seconds, or the transcript authorization boundary does not arrive within 60 seconds, telemetry records the distinct timeout. A transcript timeout closes the playback gate and drops its pending audio; if the next participant turn arrives while an app-owned result is still awaiting transcript authorization, the stale reply-prompt state is cleared and the new turn is submitted instead. The host does not auto-retry while a delayed Live response could still arrive, avoiding duplicate speech. Malformed or oversized individual provider deltas remain bounded failures. Gate telemetry records the latest output-transcript start and end offsets alongside the Runtime acknowledgement; authorization still requires a non-empty transcript fragment whose start offset is at or beyond the acknowledgement. No transcript text or audio is retained in telemetry.

Telemetry is metadata only: it excludes audio, transcript or message text, voice profiles, credentials, provider error messages, raw request IDs, and Discord or provider identifiers. Error details use bounded stage/reason codes; unknown fields are discarded before writing. Writes are best-effort and cannot stop a voice session. On each approved session, the host prunes files older than 14 days and keeps at most 32 trace files. Each active trace rolls within a 2 MiB / 2,048-event ceiling: on compaction it preserves the first 16 records and the newest 1,024 records, then continues appending. `droppedEvents` and `rolledEvents` in the final summary report omitted records; telemetry event `sequence` makes the retained window visible. The 32-file and 14-day retention bounds are unchanged. This local diagnostic retention is not transcript or room-history retention, and does not change either participant's consent choice. If a session ends unexpectedly, inspect the newest JSONL file in that directory and follow its event sequence and final `probe_finished.playbackTrace` snapshot; `playbackTraceDropped` shows whether earlier playback events rolled off.

## Runtime canary operator

`runtime_canary_operator.cjs` is the opt-in interactive host for one bounded Runtime canary. Copy `runtime-canary.local.example.json` to the ignored `runtime-canary.local.json`, then fill in the private Discord IDs, project ID, approved local voice-profile path and binding, Python executable, Runtime install root/home/`.env`, Runtime identity, and one to 32 pinned Archive file grants. The host reads `DISCORD_BOT_TOKEN` and `OPENAI_API_KEY` from that Runtime's `.env`; it no longer uses a separate voice-test bot token. Keep the local file and voice profile out of Git. Older local configs may still contain `discord.botTokenFile`; that legacy value is ignored.

Run a no-network preflight first. It reads the Runtime's API key and bot token into memory, validates that the selected voice profile belongs to the configured resident, and checks the Runtime path boundary, limits, and Archive grants. It prints no secret values:

```powershell
node runtime_canary_operator.cjs --config .\runtime-canary.local.json --preflight
```

The sample `reviewTimeoutMs` is 15 seconds, which gives a Runtime request a 20-second deadline. It can be raised to at most 25 seconds, with a corresponding 30-second request deadline. These are local settings: update the ignored `runtime-canary.local.json` as well as the sample if an installed canary needs the longer deadline.

Starting requires a separate explicit mode and a fresh interactive consent phrase. The default `session.runtimeApprovalPolicy` is `exact_digest`: before sending each Runtime request, the host prints the exact preview in memory and requires its full digest. Review content is not written by this host.

For an explicitly authorized, single-turn test, set `session.runtimeApprovalPolicy` to `one_request_per_session`. The start prompt then states the selected Runtime/resident/room scope and requires `I CONSENT TO LIVE VOICE TEST AND APPROVE ONE RUNTIME REQUEST`. That fresh phrase authorizes at most one request using the turn transcript and the selected Runtime context; the per-request preview is not displayed. Preflight requires exactly one delegation, one model call, and one model call per delegation. The grant is consumed on the first review attempt and cannot authorize another request in that session.

For a short conversation test, set the policy to `two_requests_per_session`. The start prompt requires `I CONSENT TO LIVE VOICE TEST AND APPROVE UP TO TWO RUNTIME REQUESTS` and states the selected Runtime/resident/room scope. The grant allows at most two spoken turns, using each turn's Live transcript and the selected Runtime context; no per-request preview or digest prompt is shown. Preflight requires exactly two delegations and model calls, with one model call per delegation. A target mismatch fails closed and revokes the remaining grant. This is a one-session grant, not standing approval. Use it only after the participant explicitly approves this exact bounded flow. Ctrl+C, consent withdrawal, participant departure, an audience change, or the session limit stops the session and drains the worker.

For a normal field test, set `session.runtimeApprovalPolicy` to `bounded_session`. The fresh consent phrase states the exact Runtime target and authorizes up to the configured delegation count; the sample config sets that count to 90, with one model call per turn. The grant is session-scoped, a target mismatch revokes it, and participants can stop the session at any time.

The canary hard ceiling is 1,200 seconds (20 minutes), 90 Runtime requests, and 110� estimated total allowance. At the configured rates, the 20-minute voice session plus its five-second finalization reserve is about 100.42�; 90 estimated Runtime calls add 9�. The allowance is a reservation estimate, not a provider-side billing cap. Fresh explicit consent is required for every session.

If a request cap rejects a later turn, the host records a bounded `runtime_budget_limit` stop instead of labeling it a transport failure. Playback remains gated while a newer participant turn is pending; result-ack trace fields expose only turn/gate state and timestamps, never transcript text.

```powershell
node runtime_canary_operator.cjs --config .\runtime-canary.local.json --start
```

The operator requests `store: false` and keeps Runtime transcript and room-history persistence off unless Liora explicitly opts in on that invitation and the human approves the separately disclosed session card. With both approvals, provisional participant and generated-speech transcript evidence is written to the Runtime's private room history; raw audio is never stored locally. The separate local metadata trace is enabled for every human-approved session and does not retain transcript/audio content. Provider data controls still apply; this is not a Zero Data Retention guarantee. The bounded cost allowance is an estimate, not a provider-side billing cap. The summary reports provider finalization, worker drain, Runtime request review, and human delivery separately; `heardByParticipant: unknown` is expected unless a human reports what they heard.

## Runtime-supervised guild voice invitation host

The Runtime owns the host process when guild voice invitations are enabled. It starts the Node transport host, waits for its Discord login/readiness signal, blocks new invitations if the child exits, and asks it to stop and drain when the Runtime shuts down. Keep one Runtime process per home. Do not manually start `npm run invite-host` while that Runtime is running. The Python adapter and Node voice transport use the same resident bot credentials; there is no second Voice Test bot account. The Node gateway client is a Runtime-managed transport sidecar and verifies that its logged-in bot ID matches the invitation's `resident_bot_id` before it can handle an invitation.

The invitation flow keeps its two-party consent gate:

1. An allowlisted user directly mentions Liora in the configured guild invite channel while alone in the configured voice channel. A normal mention outside that exact scope remains an ordinary Runtime turn.
2. Liora may accept or decline with `voice.invitation.respond`. Silence is a valid choice. Acceptance records only her choice; it does not connect to voice or capture audio.
3. The supervised host notices an accepted invitation in the selected Runtime's `memory/continuity.db` and posts a fresh consent card as Liora's own bot. Only the configured participant can approve or decline it. The card states whether Liora opted in to transcript/history retention.
4. After approval, the host rechecks that the participant is alone, starts the bounded canary, and keeps a visible stop button active. Jeff can stop it from the card; Liora can withdraw with `voice.session.stop`. Another account joining, Jeff leaving, or the duration or idle limit ends the session.

The invitation table stores IDs, state, and each participant's retention choice, not message text or transcripts. The invitation and Runtime choice are ordinary text turns and may remain in normal chat history. Retention is off by default. If Liora opts in with `retain_transcript_and_room_history:true`, the human's card offers three choices: approve with retention, approve voice without saving transcripts, or decline. Only when both choose retention are authorized participant and generated-speech transcript fragments saved as provisional, untrusted evidence in the Runtime's private room history. Raw audio is not saved locally. Microphone audio and Live transcripts still go to the configured providers, and provider-side retention controls remain applicable. DM voice calls remain out of scope for this guild flow.

### Configure the Runtime

The invite channel must be in `discord.allowed_channel_ids`, and Jeff's Discord user ID must be in `discord.allowed_user_ids`. Keep voice invitations disabled until the local host config and Node dependencies are ready.

```dotenv
DISCORD_ALLOWED_USER_IDS=JEFF_DISCORD_USER_ID
DISCORD_ALLOWED_CHANNEL_IDS=PRIVATE_INVITE_CHANNEL_ID
VESTIGIA_DISCORD_VOICE_INVITATION_ENABLED=true
VESTIGIA_DISCORD_VOICE_INVITATION_INVITE_CHANNEL_ID=PRIVATE_INVITE_CHANNEL_ID
VESTIGIA_DISCORD_VOICE_INVITATION_VOICE_CHANNEL_ID=PRIVATE_VOICE_CHANNEL_ID
VESTIGIA_DISCORD_VOICE_INVITATION_EXPIRES_SECONDS=120
# Optional override; default is experiments/voice_transport/runtime-canary.local.json
# VESTIGIA_DISCORD_VOICE_INVITATION_HOST_CONFIG=
```

For a voice channel's built-in text chat, use that channel ID for the invite channel, whitelist it, and set the same ID as the voice channel. For a separate text invite channel, keep the IDs distinct.

Place a private `runtime-canary.local.json` beside the host package, or set `VESTIGIA_DISCORD_VOICE_INVITATION_HOST_CONFIG` to its path. The config must match the guild, invite channel, voice channel, participant, resident bot, Runtime identity, and home path. The resident bot needs permission to view/send messages, use buttons, connect, and speak. It also needs message-content and voice-state intents enabled. Keep the local config, `.env`, and voice profile private.

The Runtime updater installs the locked Node dependencies for Liora's Runtime. For a direct source installation, run `npm ci --ignore-scripts` once in `experiments/voice_transport`. The Runtime then starts the host automatically; it logs into the same bot identity as the Runtime adapter but does not join voice or open a Live session at startup.

A manual `npm run invite-host -- --config .\runtime-canary.local.json` command remains available for diagnosis only. Stop the Runtime before using it, and never run a manual host alongside the Runtime-owned one. A no-network operator preflight can be run while the Runtime is stopped:

```powershell
node runtime_canary_operator.cjs --config .\runtime-canary.local.json --preflight
```

The preflight starts no provider session. While the Runtime and its supervised host are running, mention Liora from the configured guild channel while alone in the target voice room. If she accepts through the explicit Runtime action, the host posts Jeff's one-session consent buttons. Approve only when the displayed duration, request count, Runtime target, retention note, and estimated ceiling match the intended canary. Jeff's stop button or Liora's `voice.session.stop` action ends capture.

## Merge and Runtime roadmap

1. CI/review must exercise the process launch and JSON-lines protocol, especially bootstrap digest handling, review timeout and reviewer cancellation, malformed frames, and the bounded shutdown handshake/drain.
2. Review the integrated session lifecycle and its stop behavior before a separately consented, short Runtime canary. Audience change and consent withdrawal must stop the session; time and request limits must hold; context must be reviewed per turn; output status must distinguish provider acceptance, local playback evidence, and unknown human delivery. The voice profile remains private and separate from Runtime identity instructions.

This experiment remains draft-stage until the invitation and consent lifecycle passes CI/review and is enabled in a separately configured private Runtime deployment.

