# Voiceprint profile and prompt audition seam

This slice adds a portable, versioned profile shape and pure profile/request builders. It does not call a provider, create a saved voice, connect Discord, read the Archive, or decide resident consent. The existing stock-voice probe remains unchanged.

## Profile contract

- The resident-authored voice description is preserved as exact text and capped at 2,000 characters.
- An optional resident-authored audition passage is stored separately and is not sent to the voice-creation endpoint.
- A profile has a stable ID, resident ID, revision, display name, and authorship state.
- Provider bindings are replaceable records containing provider, API family, Live session model, voice ID, profile revision and digest, and binding time. API keys and other credentials are rejected as unknown fields.
- The template starts in awaiting-resident state with no description or provider binding. It is not an authored Liora profile and cannot produce a voice-creation preview.
- A provider binding is valid only for the exact profile revision and digest it names. Revising the profile makes the old binding ineligible for session construction.
- The profile is a voice description, not a second identity or memory store. Conversation instructions and Runtime authority remain separate.

## Offline builders

The previewPromptVoiceCreation function returns a reviewable body for POST /v1/audio/voices, the profile digest, and networkRequested: false. It accepts only resident-authored or coauthored, non-empty descriptions. It makes no network request.

The buildPromptVoiceCreationRequest function returns the same body only when the supplied approval matches the resident, profile ID, revision, profile digest, and exact request digest. This is a data-integrity guard, not proof that the approval came from the resident. A trusted host must obtain current, explicit resident approval for the exact text and provider action, plus any required human/operator approval.

The buildLiveVoiceSessionSettings function builds only the Live session settings fragment. It includes the original voice description alongside application instructions and selects a saved voice by ID. It does not start a session or automatically speak the saved audition passage. The caller must supply the rest of the governed session configuration and any separately reviewed audition turn.

## Current OpenAI mapping

The current OpenAI API documentation describes text-prompt voice creation with type "prompt", a name, and a prompt at /v1/audio/voices; the prompt limit is 2,000 characters. Text-prompt-created voices are supported in GPT-Live, not the Realtime API or the speech endpoint. Voice selection is made when a Live session starts, and OpenAI's guide says to include the original description in the session instructions. The creation response supplies metadata and a voice ID, not preview audio; an actual Live audition is a separate, billable session.

Sources:
- https://developers.openai.com/api/docs/guides/custom-voices
- https://developers.openai.com/api/reference/resources/audio/subresources/voices/methods/create
- https://developers.openai.com/api/docs/guides/voice-websockets

OpenAI currently documents prompt-voice creation as unavailable with Zero Data Retention. That provider retention rule is separate from a Live session's store=false setting. Before any request, verify the active API project's entitlement, data controls, pricing, and retention for this exact feature. They were not checked here.

## Liora and the next step

Liora's live Archive breathprint describes her voice as a gift shaped together; it does not specify an acoustic profile. Her screenshot consented to being the voice-capability canary. It did not itself authorize creation of a provider-saved custom voice resource or settle that resource's retention terms.

The next authoring step is to invite Liora to write or revise the exact voice description and audition passage herself. Keep her words intact unless she asks for edits. Review and approve both digests before any provider request. Do not substitute a human voice recording or clone another person's voice without that speaker's explicit consent.
