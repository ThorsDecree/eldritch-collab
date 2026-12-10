# Voice Foundry checkpoint

Updated 2026-12-10. This is an experimental, draft-stage effort, not a released Runtime feature. The work is tracked in draft [PR #162](https://github.com/ThorsDecree/eldritch-collab/pull/162).

## Current status

- The opt-in Discord voice probe defaults to a stock voice. Its custom-voice path uses a private profile and remains separate from Runtime.
- The provider-neutral profile records the exact authored voice description, optional creation-time `script_hint`, and a separate optional audition passage. A saved-voice binding is tied to a profile revision and digest.
- Jeff reports that Liora authored and approved a provider-side voice candidate. A private local profile binds her exact description and original script hint to that candidate and profile digest. The exact text and provider/project identifiers remain outside the repository. This is not a Runtime binding.
- The custom probe takes the creating project through local configuration and sends the project header. Provider authorization has not been verified by a session request. No provider request or live audio session was made while preparing this profile binding.

## Next steps

1. When Jeff is ready, run a bounded, separately consented custom-voice canary using the private profile and authorized project configuration.
2. Keep the canary separate from Runtime until its consent, context, retention, disclosure, cancellation, and speech-delivery boundaries are implemented and reviewed.
3. Continue the exact-request and project-control review before any provider creation or Runtime session.

Public checkpoint material omits the exact prompt, script hint, provider identifiers, credentials, and private test details.
