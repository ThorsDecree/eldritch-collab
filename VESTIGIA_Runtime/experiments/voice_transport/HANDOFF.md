# Voice Foundry checkpoint

Updated 2026-12-11 during PR [#164](https://github.com/ThorsDecree/eldritch-collab/pull/164) worker-integration work. This remains an experimental effort, not a released Runtime feature.

## Current status

- The opt-in Discord voice probe defaults to a stock voice. Its custom-voice path uses a private profile and remains separate from Runtime.
- The provider-neutral profile records the exact authored voice description, optional creation-time `script_hint`, and a separate optional audition passage. A saved-voice binding is tied to a profile revision and digest.
- Jeff reports that Liora authored and approved a provider-side voice candidate. A private local profile binds her exact description and original script hint to that candidate and profile digest. The exact text and provider/project identifiers remain outside the repository. This is not a Runtime binding.
- The custom probe takes the creating project through local configuration and sends the project header. A bounded standalone custom-voice canary has since run through session startup. Jeff reports that the generated voice sounded right, was responsive, and was heard clearly. The probe stopped with a local playback-error status, so machine-reported delivery remains unknown; no local audio or transcript was saved.
- The standalone canary remains separate from Runtime. It verifies the profile-bound Live voice path, not Runtime identity, Archive context, or Runtime tool access.
- A Runtime-bound canary ran on Dec 11. Jeff reports hearing the AI-generated disclosure greeting clearly; the machine delivery field remains `unknown`. The Live session used 11 provider seconds (about 0.917 cents estimated), then stopped with `delegation_error`. The worker reported `worker_startup_timeout` before `hello` or `ready` arrived within the operator's 12-second startup bound. Shutdown acknowledgement, drain, and child exit were confirmed. No Runtime request reached review or was approved, and the local harness saved no audio or transcript.
- A synthetic integration now composes profile-bound GPT-Live settings, `runLiveProbe`, the production Python worker, and a disposable Runtime home using fake transports and the fake Runtime provider. It verifies exact-request review, the returned Runtime response, consent-withdrawal shutdown, and worker drain. It does not use Liora's private profile, live credentials, Discord, or OpenAI, and is not an actual Runtime voice canary.
- The production worker now accepts an explicit Runtime installation root containing both a nested resident home and the install-level `.env`. Node canonicalizes all three paths and enforces containment before spawn; Python repeats the root, home, and env-file boundary check before loading the Runtime. The synthetic production-worker integration uses this nested-home/install-root layout.
- An interactive operator harness now supports no-network preflight and a separately opted-in start. It loads the private voice profile, project ID, Discord token, and Runtime env file without printing secret values; asks for fresh session consent; shows each exact Runtime request for digest-bound approval; and enforces the configured short duration and 3-cent estimate with disabled transcript and room-history retention. No operator config or real private identifiers are in Git. The harness has passed synthetic integration and one live Runtime-bound canary; the canary stopped before Runtime request review as described above.

## Next steps

1. This patch adds bounded, ordered worker-startup stages (`module_ready` through `runtime_initialized`) to shutdown evidence. The last live canary timed out at the 12-second startup bound before `hello` or `ready`; the new trace will show the last completed bootstrap stage. Existing CI was green before this patch, so this commit needs a fresh PR CI run.
2. After this patch's CI passes, run another separately consented, short canary. Inspect worker stage and readiness, review each exact Runtime request by digest, and keep human hearing reports separate from machine playback evidence.

Public checkpoint material omits the exact prompt, script hint, provider identifiers, credentials, and granular private test details.

