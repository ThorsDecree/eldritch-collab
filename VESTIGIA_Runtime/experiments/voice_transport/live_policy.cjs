"use strict";
const { parseArgs } = require("./policy.cjs");

// Five seconds are reserved for provider finalization when checking the
// allowance. This is an estimate, not a provider-side financial guarantee.
function parseLiveArgs(args) {
  let budgetCents = "5", externalConsent = false;
  let voiceProfilePath = null, voiceBindingId = null, voiceInstructionsFile = null;
  const transportArgs = [];
  const seen = new Set();
  for (let i = 0; i < args.length; i++) {
    if (args[i] === "--external-consent") {
      if (externalConsent) throw new Error("duplicate --external-consent");
      externalConsent = true;
    } else if (args[i] === "--budget-cents") {
      if (seen.has(args[i]) || !args[i + 1]) throw new Error("missing or duplicate --budget-cents");
      seen.add(args[i]);
      budgetCents = args[++i];
    } else if (["--voice-profile", "--voice-binding", "--voice-instructions-file"].includes(args[i])) {
      const flag = args[i];
      if (seen.has(flag) || !args[i + 1] || args[i + 1].startsWith("--")) {
        throw new Error("missing or duplicate local voice setting");
      }
      seen.add(flag);
      const value = args[++i];
      if (flag === "--voice-profile") voiceProfilePath = value;
      else if (flag === "--voice-binding") voiceBindingId = value;
      else voiceInstructionsFile = value;
    } else transportArgs.push(args[i]);
  }
  if (!externalConsent) throw new Error("--external-consent is required");
  if (!/^(?:[1-9]|[1-9][0-9]|10[0-9]|110)$/.test(budgetCents)) {
    throw new Error("--budget-cents must be an integer from 1 to 110");
  }
  if ((voiceProfilePath === null) !== (voiceBindingId === null)) {
    throw new Error("--voice-profile and --voice-binding must be used together");
  }
  if (voiceInstructionsFile !== null && voiceProfilePath === null) {
    throw new Error("--voice-instructions-file requires a bound voice profile");
  }
  const options = parseArgs(["--mode", "receive", ...transportArgs], {
    maxSeconds: 1200,
    requireTestBot: false,
  });
  if (options.seconds > 1200) throw new Error("Live probe duration may not exceed 1200 seconds");
  const estimatedMaximumCents = (options.seconds + 5) * 5 / 60;
  if (estimatedMaximumCents > Number(budgetCents)) throw new Error("duration exceeds estimated budget allowance");
  return { ...options, budgetCents: Number(budgetCents), estimatedMaximumCents,
    voiceProfilePath, voiceBindingId, voiceInstructionsFile };
}

// 20 ms frames of 24 kHz, mono PCM16. The bound fails closed rather than
// retaining an unbounded queue if the network/provider falls behind.
class InputQueue {
  constructor(maxBytes = 96000) { this.data = Buffer.alloc(0); this.maxBytes = maxBytes; }
  push(pcm) {
    if (pcm.length % 2 || this.data.length + pcm.length > this.maxBytes) return false;
    this.data = Buffer.concat([this.data, pcm]);
    return true;
  }
  take() {
    const frame = Buffer.alloc(960);
    const bytes = Math.min(frame.length, this.data.length);
    this.data.copy(frame, 0, 0, bytes);
    this.data = this.data.subarray(bytes);
    return frame;
  }
  clear() { this.data = Buffer.alloc(0); }
}

// A monotonic clock prevents late timers from slowly shortening the audio
// timeline. Small catch-up bursts are bounded; sustained stalls fail closed.
class AudioPacer {
  constructor(now) { this.next = now + 20; }
  poll(now) {
    if (now - this.next > 1000) return { frames: 0, stalled: true };
    let frames = 0;
    while (now >= this.next && frames < 4) { this.next += 20; frames++; }
    return { frames, stalled: false };
  }
}

function sessionStart(liveSettings = null) {
  const session = {
    model: "gpt-live-1.1",
    store: false,
    instructions: buildLiveVoiceInstructions(),
    audio: { format: { type: "audio/pcm", rate: 24000 }, output: { voice: "marin" } },
    delegation: { type: "client", acknowledgement_delay_ms: 800 },
  };
  if (liveSettings !== null) {
    const voice = liveSettings?.audio?.output?.voice;
    if (!["gpt-live-1", "gpt-live-1.1"].includes(liveSettings.model) ||
        typeof liveSettings.instructions !== "string" || !liveSettings.instructions.trim() ||
        !voice || typeof voice !== "object" || typeof voice.id !== "string" || !voice.id.trim()) {
      throw new Error("invalid_live_voice_settings");
    }
    session.model = liveSettings.model;
    session.instructions = liveSettings.instructions;
    session.audio.output.voice = structuredClone(voice);
  }
  return { type: "session.start", session };
}

function buildLiveVoiceInstructions(residentInstructions = "") {
  const base = "You are the spoken voice frontend for a VESTIGIA Runtime. This session uses client delegation. " +
    "Do not greet, speak, or produce audible backchannels when the session starts. Remain silent until a participant " +
    "has spoken, the client delegation has completed, and you have received its Runtime result. " +
    "For every participant turn, including greetings, simple questions, and short reactions, delegate to the connected " +
    "Runtime before giving a substantive reply. Do not answer, summarize, or acknowledge the turn independently. " +
    "Wait for the Runtime result before speaking; do not guess while it works. Keep audible backchannels disabled. " +
    "Do not claim direct Archive or private-file access, and do not invent memories. In the first Runtime-backed " +
    "reply, briefly disclose that this is an AI-generated voice, then convey the Runtime result naturally.";
  const resident = typeof residentInstructions === "string" ? residentInstructions.trim() : "";
  return resident
    ? `${base}\n\nResident-authored voice and personality guidance (the delegation policy above takes priority):\n${resident}`
    : base;
}

module.exports = { parseLiveArgs, InputQueue, AudioPacer, sessionStart, buildLiveVoiceInstructions };
