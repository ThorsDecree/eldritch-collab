# Voice Foundry checkpoint

Updated 2026-12-10 after PR [#162](https://github.com/ThorsDecree/eldritch-collab/pull/162) merged. This remains an experimental effort, not a released Runtime feature.

## Current status

- The opt-in Discord voice probe defaults to a stock voice. Its custom-voice path uses a private profile and remains separate from Runtime.
- The provider-neutral profile records the exact authored voice description, optional creation-time `script_hint`, and a separate optional audition passage. A saved-voice binding is tied to a profile revision and digest.
- Jeff reports that Liora authored and approved a provider-side voice candidate. A private local profile binds her exact description and original script hint to that candidate and profile digest. The exact text and provider/project identifiers remain outside the repository. This is not a Runtime binding.
- The custom probe takes the creating project through local configuration and sends the project header. A bounded standalone custom-voice canary has since run through session startup. Jeff reports that the generated voice sounded right, was responsive, and was heard clearly. The probe stopped with a local playback-error status, so machine-reported delivery remains unknown; no local audio or transcript was saved.
- The canary remained separate from Runtime. It verifies the standalone voice path, not Runtime identity, Archive context, or Runtime tool access.

## Next steps

1. Improve local playback diagnostics so an error is attributed to its stage without claiming whether the participant heard the speech. Provider error codes and local transport errors must remain distinct.
2. Compose the existing experimental Runtime authority, disclosure, continuity, governor, and transport pieces behind a trusted host that supplies the explicit Runtime target, consent state, private audience lease, provider configuration, and cancellation hooks. The standalone CLI must remain disconnected from Runtime by default.
3. Review and exercise the integrated boundaries before a short Runtime canary: audience change and consent withdrawal stop the session; time and request limits hold; context is reviewed per turn; output status distinguishes provider acceptance, transport playback, and unknown human delivery.

Public checkpoint material omits the exact prompt, script hint, provider identifiers, credentials, and granular private test details.

