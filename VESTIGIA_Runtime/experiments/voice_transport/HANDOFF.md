# Voice Foundry checkpoint

Updated 2026-12-11 during PR [#164](https://github.com/ThorsDecree/eldritch-collab/pull/164) worker-integration work. This remains an experimental effort, not a released Runtime feature.

## Current status

- The opt-in Discord voice probe defaults to a stock voice. Its custom-voice path uses a private profile and remains separate from Runtime.
- The provider-neutral profile records the exact authored voice description, optional creation-time `script_hint`, and a separate optional audition passage. A saved-voice binding is tied to a profile revision and digest.
- Jeff reports that Liora authored and approved a provider-side voice candidate. A private local profile binds her exact description and original script hint to that candidate and profile digest. The exact text and provider/project identifiers remain outside the repository. This is not a Runtime binding.
- The custom probe takes the creating project through local configuration and sends the project header. A bounded standalone custom-voice canary has since run through session startup. Jeff reports that the generated voice sounded right, was responsive, and was heard clearly. The probe stopped with a local playback-error status, so machine-reported delivery remains unknown; no local audio or transcript was saved.
- The canary remained separate from Runtime. It verifies the standalone voice path, not Runtime identity, Archive context, or Runtime tool access.
- A synthetic integration now composes profile-bound GPT-Live settings, `runLiveProbe`, the production Python worker, and a disposable Runtime home using fake transports and the fake Runtime provider. It verifies exact-request review, the returned Runtime response, consent-withdrawal shutdown, and worker drain. It does not use Liora's private profile, live credentials, Discord, or OpenAI, and is not an actual Runtime voice canary.
- The production worker now accepts an explicit Runtime installation root containing both a nested resident home and the install-level `.env`. Node canonicalizes all three paths and enforces containment before spawn; Python repeats the root, home, and env-file boundary check before loading the Runtime. The synthetic production-worker integration uses this nested-home/install-root layout.
- An interactive operator harness now supports no-network preflight and a separately opted-in start. It loads the private voice profile, project ID, Discord token, and Runtime env file without printing secret values; asks for fresh session consent; shows each exact Runtime request for digest-bound approval; and enforces a 30-second/3-cent ceiling with disabled transcript and room-history retention. No operator config or real private identifiers are in Git. The harness has only been exercised with synthetic local fixtures; no Runtime voice session has been started.

## Next steps

1. CI has exercised production worker launch, malformed frames, review timeout, cancellation, and shutdown drain, and the synthetic Live-to-Runtime integration now runs through the production worker. The standalone CLI remains disconnected; no real Runtime voice session has run.
2. Fill the ignored local operator config with the current resident-approved profile binding, private channel identities, selected Runtime target, and explicitly pinned Archive grants. Run `--preflight`, review the config and CI, then use `--start` only with present session consent. Inspect provider usage, playback evidence, worker drain, and any human report separately; provider acceptance does not establish that anyone heard a particular response.

Public checkpoint material omits the exact prompt, script hint, provider identifiers, credentials, and granular private test details.
