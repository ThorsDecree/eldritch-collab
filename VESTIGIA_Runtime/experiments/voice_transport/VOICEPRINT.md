# Voice profile and Live audition seam

This document describes the public profile contract and the boundary between a saved voice and a later Live audition. It does not contain the canary's private prompt, script hint, provider identifiers, or credentials.

## Profile contract

- The profile preserves the exact authored voice description and optional creation-time `scriptHint`.
- `promptAuthoring` records whether the description was written or assembled from controls.
- `auditionPassage` is separate from `scriptHint`; it is reserved for a later, separately reviewed Live audition.
- A provider binding identifies the saved voice and the exact profile revision and digest it belongs to.
- Credentials and audio samples are outside the profile.

## Boundaries

The offline builders prepare or validate profile data without making a provider request. A binding does not itself authorize a provider request, establish consent, or connect the profile to Runtime. A revised profile requires a matching binding before the saved voice can be selected.

The stock Live probe remains the default. The optional custom path uses a private local profile and project configuration. It is not connected to Runtime or a live worker.

## Liora canary

Jeff reports that Liora authored and approved a provider-side candidate. A private local profile binds her exact description and original creation-time script hint to the selected candidate and profile digest. The prompt, hint, voice ID, and project ID remain private and outside this repository. This is a provider-profile binding, not a Runtime binding. A bounded standalone canary has since run; Jeff reports that the generated voice sounded right, was responsive, and was heard clearly. The probe reported a local playback error, so machine delivery remains unknown. No local audio or transcript was saved.

## Next steps

An opt-in worker and governed bridge now provide a first Runtime connection seam. The trusted Live host can pass a consent-withdrawal `AbortSignal`; aborting it stops audio and Runtime delegation and requests provider finalization. The probe now awaits the bounded worker shutdown receipt and stdio closure, and reports incomplete drains. Before a Runtime canary, CI/review must exercise this path with process/IPC lifecycle, explicit Runtime targeting, controlled context access, retention choices, bounded limits, cancellation, and delivery status.

