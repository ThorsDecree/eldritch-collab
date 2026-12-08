# Voice Foundry working-tree checkpoint

Updated 2026-12-08. This is an experimental development handoff, not a released Runtime feature. The baseline was `ThorsDecree/eldritch-collab` main at `1d9d766d38a6cc5519774c615b8fc9e87aad6d71`; the prior checkpoint was published as draft [PR #162](https://github.com/ThorsDecree/eldritch-collab/pull/162).

## What works

* In a private, single-participant Discord test, a human heard the generated tone, and a separate receive test decoded 610 Opus packets (500 with signal). Both probes disconnected cleanly.
* A stock GPT-Live voice conversation worked through Discord in a second, explicitly consented test. The participant reported an audible response. The first Live attempt closed after three reported seconds when the input queue filled; the second closed normally after 22 reported seconds. Total reported Live usage was 25 seconds, approximately 2.1 US cents at the published active rate. No backend inference was used.
* The probe is opt-in, separate from Runtime, single-participant, duration-limited, and uses a bounded estimated spending allowance. It requests `store: false`, does not save audio or transcripts locally, and does not access the Archive or Runtime tools. Provider abuse-monitoring retention remains a separate consideration; see README.
* After the successful Live test, input pacing was changed to a monotonic clock with bounded catch-up. On December 8, a new, separately consented 22-second Live test finalized cleanly. The participant reported hearing the voice and having a short exchange. The peak input queue was approximately 160 ms; estimated voice cost was about 1.83 US cents.
* An opt-in, in-memory client-delegation coordinator is tested with synthetic events and a fake backend. It preserves transcript attribution and uncertainty, avoids duplicate dispatch within a process, and suppresses results after shutdown or loss of authorization. It is not connected to a real Runtime or enabled by the CLI. A disposable-home Runtime test using a fake provider and mocked MCP confirms both the existing retrieval path and the premature persistence problem.

## What remains open

1. Build an authorized Runtime delegation bridge. `session.delegation.created` does not contain task text; transcript snapshots are provisional. The coordinator's backend `readOnly` and retention declarations are assertions by trusted injected code, not independently enforced policy. Enforce participant and audience permissions, content disclosure, capability restrictions, cancellation, durable idempotency, and transcript consent inside the real integration. Keep the Runtime's stable prompt-cache prefix and context-window controls intact.
2. Resolve continuity before presenting backend text as spoken. Current `CoreRuntime.chat` persists the user turn and generated assistant response before actual audio delivery; it can also run resident controls and other effects. Generated text, Live's spoken transcript, queued audio, and confirmed/estimated delivery must remain distinguishable, especially across interruptions and failures. The fake Runtime fixture intentionally demonstrates the existing behavior; it does not implement a fix.
3. Test real membership changes, abandoned channels, disconnect/reconnect, cancellation, provider errors, actual account limits, and a sustained session. The selected Discord voice library has a documented upstream DAVE receive issue; the short successes do not establish general reliability.
4. Voiceprint design, provider independence, the dashboard, resident consent and custom voice selection, and Daemon-Bridge arbitration are later work. The working prototype uses one stock voice without resident identity or memory.

## Publication and recovery

The first checkpoint was explicitly approved for publication and is available in draft PR #162. Follow-up work is developed separately; confirm its current publication status before treating it as remotely available. Avoid placing credentials, private content, or transcript material in a public change.

The probe's README has setup and test commands. Dependencies are pinned in `package-lock.json`; `npm ci --ignore-scripts` and `npm test` were used on Windows. Do not commit or paste API keys, Discord tokens, audio, transcript content, or private channel identifiers.
