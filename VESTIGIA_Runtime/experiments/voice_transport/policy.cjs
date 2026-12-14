"use strict";

const ID = /^[0-9]{17,20}$/;
const MODES = new Set(["send", "receive"]);

function parseArgs(args, { maxSeconds = 80 } = {}) {
  const result = {};
  const names = new Set(["mode", "guild", "channel", "participant", "seconds"]);
  for (let i = 0; i < args.length; i++) {
    const arg = args[i];
    if (arg === "--consent" || arg === "--test-bot") {
      const key = arg.slice(2);
      if (result[key]) throw new Error(`duplicate ${arg}`);
      result[key] = true;
      continue;
    }
    if (!arg.startsWith("--") || !names.has(arg.slice(2))) {
      throw new Error(`unrecognized option: ${arg}`);
    }
    const key = arg.slice(2);
    if (result[key] !== undefined || !args[i + 1] || args[i + 1].startsWith("--")) {
      throw new Error(`missing or duplicate value for ${arg}`);
    }
    result[key] = args[++i];
  }
  if (!result.consent || !result["test-bot"]) {
    throw new Error("--consent and --test-bot are both required");
  }
  if (!MODES.has(result.mode)) throw new Error("--mode must be send or receive");
  for (const key of ["guild", "channel", "participant"]) {
    if (!ID.test(result[key] || "")) throw new Error(`--${key} must be a Discord ID`);
  }
  const secondsText = result.seconds === undefined ? "20" : result.seconds;
  if (!/^[0-9]+$/.test(secondsText)) throw new Error("--seconds must be an integer");
  result.seconds = Number(secondsText);
  if (result.seconds < 1 || result.seconds > maxSeconds) {
    throw new Error(`--seconds must be between 1 and ${maxSeconds}`);
  }
  return result;
}

// Refuse if the participant is absent, or if any other account is present.
// The probe's own bot is allowed after it joins. An incomplete cache fails closed.
function participantsAreAllowed(states, channelId, participantId, botId, requireBot = false) {
  const present = [...states].filter((state) => state.channelId === channelId)
    .map((state) => state.id);
  return present.includes(participantId) &&
    (!requireBot || present.includes(botId)) &&
    present.every((id) => id === participantId || id === botId);
}

function enforceParticipants(states, channelId, participantId, botId, guard, requireBot = false) {
  if (!participantsAreAllowed(states, channelId, participantId, botId, requireBot)) {
    guard.stop("membership_changed");
    return false;
  }
  return true;
}

function makeGuard(seconds, cleanup) {
  let reason = null;
  let resolveStopped;
  const stopped = new Promise((resolve) => { resolveStopped = resolve; });
  const timer = setTimeout(() => stop("duration_limit"), seconds * 1000);
  function stop(why) {
    if (reason !== null) return;
    reason = why;
    clearTimeout(timer);
    try { cleanup(); } finally { resolveStopped(why); }
  }
  return { stop, stopped, get active() { return reason === null; }, get reason() { return reason; } };
}

// 600 ms of 48 kHz, stereo, signed 16-bit PCM with short fades; no files.
function makeTestTone() {
  const sampleRate = 48000;
  const samples = Math.floor(sampleRate * 0.6);
  const fade = Math.floor(sampleRate * 0.02);
  const pcm = Buffer.alloc(samples * 4);
  for (let i = 0; i < samples; i++) {
    const envelope = Math.min(1, i / fade, (samples - i - 1) / fade);
    const value = Math.round(4500 * envelope * Math.sin(2 * Math.PI * 660 * i / sampleRate));
    pcm.writeInt16LE(value, i * 4);
    pcm.writeInt16LE(value, i * 4 + 2);
  }
  return pcm;
}

function hasSignal(pcm) {
  for (let i = 0; i + 1 < pcm.length; i += 2) {
    if (Math.abs(pcm.readInt16LE(i)) > 200) return true;
  }
  return false;
}

module.exports = { parseArgs, participantsAreAllowed, enforceParticipants, makeGuard, makeTestTone, hasSignal };
