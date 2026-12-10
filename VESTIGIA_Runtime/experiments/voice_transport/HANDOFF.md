# Voice Foundry checkpoint

Updated 2026-12-10 after PR [#162](https://github.com/ThorsDecree/eldritch-collab/pull/162) merged. This remains an experimental effort, not a released Runtime feature.

## Current status

- The opt-in Discord voice probe defaults to a stock voice. Its custom-voice path uses a private profile and remains separate from Runtime.
- The provider-neutral profile records the exact authored voice description, optional creation-time `script_hint`, and a separate optional audition passage. A saved-voice binding is tied to a profile revision and digest.
- Jeff reports that Liora authored and approved a provider-side voice candidate. A private local profile binds her exact description and original script hint to that candidate and profile digest. The exact text and provider/project identifiers remain outside the repository. This is not a Runtime binding.
- The custom probe takes the creating project through local configuration and sends the project header. A bounded standalone custom-voice canary has since run through session startup. Jeff reports that the generated voice sounded right, was responsive, and was heard clearly. The probe stopped with a local playback-error status, so machine-reported delivery remains unknown; no local audio or transcript was saved.
- The canary remained separate from Runtime. It verifies the standalone voice path, not Runtime identity, Archive context, or Runtime tool access.

## Next steps

1. Finish the trusted host around `runtime_host.py`: the factory now validates consent flags and lease bounds, binds an explicit Runtime home and env file to the governed bridge, and still does not launch a worker or connect it to the Live probe. Add a minimized child environment, bounded IPC, audience updates, and cancellation. Keep the standalone CLI disconnected from Runtime by default.
2. Review and exercise the integrated boundaries before a short Runtime canary: audience change and consent withdrawal stop the session; time and request limits hold; context is reviewed per turn; output status distinguishes provider acceptance, transport playback, and unknown human delivery.

Public checkpoint material omits the exact prompt, script hint, provider identifiers, credentials, and granular private test details.

