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

Jeff reports that Liora authored and approved a provider-side candidate. A private local profile binds her exact description and original creation-time script hint to the selected candidate and profile digest. The prompt, hint, voice ID, and project ID remain private and outside this repository. This is a provider-profile binding, not a Runtime binding. No provider request or live audio session was made while preparing it.

## Next steps

A separately consented, bounded probe can verify that the configured project is authorized and that the selected voice works in Live. Runtime integration remains a separate step requiring its own authority, consent, context, retention, disclosure, cancellation, and delivery review.
