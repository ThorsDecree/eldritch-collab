# Voice Foundry working-tree checkpoint

2026-12-07. This is an experimental development handoff, not a released Runtime feature. The baseline was `ThorsDecree/eldritch-collab` main at `1d9d766d38a6cc5519774c615b8fc9e87aad6d71`.

## What works

* In a private, single-participant Discord test, a human heard the generated tone, and a separate receive test decoded 610 Opus packets (500 with signal). Both probes disconnected cleanly.
* A stock GPT-Live voice conversation worked through Discord in a second, explicitly consented test. The participant reported an audible response. The first Live attempt closed after three reported seconds when the input queue filled; the second closed normally after 22 reported seconds. Total reported Live usage was 25 seconds, approximately 2.1 US cents at the published active rate. No backend inference was used.
* The probe is opt-in, separate from Runtime, single-participant, duration-limited, and uses a bounded estimated spending allowance. It requests `store: false`, does not save audio or transcripts locally, and does not access the Archive or Runtime tools. Provider abuse-monitoring retention remains a separate consideration; see README.
* After the successful Live test, input pacing was changed to a monotonic clock with bounded catch-up. That revision passed synthetic tests and a real loopback WebSocket test, but **has not yet been exercised in a new live Discord/OpenAI session**.

## What remains open

1. Re-test the revised clock with the participant's informed consent, while checking decoded audio, audio sent to Live, output signal, Discord playback duration, session finalization, and actual user experience. A 2-second input queue is a bounded experiment, not a production latency target.
2. Design an authorized Runtime delegation bridge. `session.delegation.created` does not contain the task text; assemble requests from attributed transcript fragments and task state, deduplicate by delegation ID, and enforce the existing user/channel/tool permissions. Keep the Runtime's stable prompt-cache prefix and context-window controls intact.
3. Resolve continuity before presenting backend text as spoken. Current `CoreRuntime.chat` persists the user turn and generated assistant response before actual audio delivery. Generated text, Live's spoken transcript, queued audio, and confirmed/estimated delivery must remain distinguishable, especially across interruptions and failures.
4. Test real membership changes, abandoned channels, disconnect/reconnect, cancellation, provider errors, actual account limits, and a sustained session. The selected Discord voice library has a documented upstream DAVE receive issue; one success does not establish general reliability.
5. Voiceprint design, provider independence, the dashboard, resident consent and custom voice selection, and Daemon-Bridge arbitration are later work. The working prototype uses one stock voice without resident identity or memory.

## Publication and recovery

The changes were developed in a separate local checkout. An automatic GitHub review rejected creating a remote tree because the destination is public and the payload describes Runtime implementation details without explicit authorization to publish there. No draft PR or remote branch was created. Review the exact local patch and obtain explicit authorization before trying to publish to the public repository; do not work around a rejection.

The probe's README has setup and test commands. Dependencies are pinned in `package-lock.json`; `npm ci --ignore-scripts` and `npm test` were used on Windows. Do not commit or paste API keys, Discord tokens, audio, transcript content, or private channel identifiers.
