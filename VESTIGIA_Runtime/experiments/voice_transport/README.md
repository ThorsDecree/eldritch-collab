# Voice Foundry: experimental Discord probe

This directory contains an experimental, standalone voice probe. It is not a released Runtime adapter. The CLI does not connect to Runtime, read the Archive, or save conversation history.

## What the probes do

- `probe.cjs` performs a short Discord send or receive check.
- `live_probe.cjs` performs a separately consented GPT-Live session in a restricted test channel. It defaults to a stock voice; an optional private profile can select a saved custom voice.
- The delegation and Runtime pieces in this experiment are not launched by the CLI and are not connected to a live Runtime.

Use a dedicated test bot and a private channel with one consenting participant. Make the audio processing, AI-generated speech, and any data retention clear to the participant. The Live probe requests `store: false`; that setting is not a Zero Data Retention guarantee. Check the provider's current data controls and make sure the participant explicitly agrees before sending audio. Do not use another person's voice or recordings without their consent.

## Local setup

Use Node.js 22.12 or newer. From this directory:

```powershell
npm ci --ignore-scripts
$env:VOICE_TEST_TOKEN = Read-Host -MaskInput 'Dedicated Discord test bot token'
```

Run the Discord-only send or receive check with the appropriate server, channel, and participant IDs:

```powershell
node probe.cjs --mode send --guild GUILD_ID --channel CHANNEL_ID --participant USER_ID --seconds 30 --consent --test-bot
node probe.cjs --mode receive --guild GUILD_ID --channel CHANNEL_ID --participant USER_ID --seconds 30 --consent --test-bot
```

The participant must be alone in the channel and present for the test. Stop with Ctrl+C at any time. A local playback or packet result does not prove what another person heard.

## Optional Live canary

A Live session sends the participant's audio to the provider and plays AI-generated speech back. Use a short duration, a dedicated bot, and the explicit consent flags:

```powershell
$env:OPENAI_API_KEY = Read-Host -MaskInput 'Project-scoped API key'
node live_probe.cjs --guild GUILD_ID --channel CHANNEL_ID --participant USER_ID --seconds 20 --budget-cents 3 --consent --test-bot --external-consent
```

For the custom-voice path, keep the profile and any session-instructions file local and private. Set `OPENAI_PROJECT_ID` to the project that created the voice and use a key authorized for the required Live access. The probe sends the project header and refuses custom mode without the project ID.

```powershell
$env:OPENAI_PROJECT_ID = Read-Host 'OpenAI project ID'
node live_probe.cjs --guild GUILD_ID --channel CHANNEL_ID --participant USER_ID --seconds 20 --budget-cents 3 --consent --test-bot --external-consent --voice-profile .\voice-profile.local.json --voice-binding BINDING_ID
Remove-Item Env:\VOICE_TEST_TOKEN, Env:\OPENAI_API_KEY, Env:\OPENAI_PROJECT_ID
```

Keep the profile, voice description, script hint, provider identifiers, and credentials out of Git and chat. The custom probe selects a saved voice; it does not create one or connect it to Runtime. Verify the selected voice and project authorization in a separately consented session.

## Merge and Runtime roadmap

1. Review the latest CI and resolve any failures or review feedback.
2. Merge the experimental probe and profile work while keeping it opt-in.
3. Use the standalone custom-voice probe for the first bounded canary.
4. Build and review the Runtime connection separately. It needs explicit session and audience consent, controlled identity/context access, retention choices, clear speech disclosure, reliable cancellation, and honest delivery status before a resident conversation is routed through it.

This experiment remains draft-stage until those Runtime boundaries are implemented and reviewed.
