"use strict";

const { PassThrough } = require("node:stream");
const { performance } = require("node:perf_hooks");
const { randomUUID } = require("node:crypto");
const fs = require("node:fs");
const { Client, GatewayIntentBits, ChannelType, Events } = require("discord.js");
const voice = require("@discordjs/voice");
const OpusScript = require("opusscript");
const WebSocket = require("ws");
const { participantsAreAllowed, enforceParticipants, makeGuard, hasSignal } = require("./policy.cjs");
const { Stereo48ToMono24, Mono24ToStereo48 } = require("./audio.cjs");
const { parseLiveArgs, InputQueue, AudioPacer, sessionStart, buildLiveVoiceInstructions } = require("./live_policy.cjs");
const { buildLiveVoiceSessionSettings } = require("./voice_profile.cjs");
const { ParticipantTurnWatcher } = require("./participant_turns.cjs");

class Stopped extends Error {}
// Hold output in a bounded rolling queue while transcript authorization catches up.
// 64 MiB holds about 23 minutes of 24 kHz mono PCM at playback rate. The queue
// still rolls instead of ending a live session if the provider gets ahead.
const MAX_RUNTIME_AUDIO_QUEUE_CHUNKS = 16_384;
const MAX_RUNTIME_AUDIO_QUEUE_BYTES = 64 * 1024 * 1024;
const RUNTIME_REPLY_PROMPT_ACK_TIMEOUT_MS = 10_000;
const RUNTIME_REPLY_TRANSCRIPT_TIMEOUT_MS = 60_000;
function whileActive(promise, guard) {
  return Promise.race([promise, guard.stopped.then((why) => { throw new Stopped(why); })]);
}

function localVoiceError(code) {
  const error = new Error(code);
  error.code = code;
  return error;
}

function readLocalVoiceText(filePath, maxBytes, errorCode) {
  let bytes;
  try { bytes = fs.readFileSync(filePath); }
  catch { throw localVoiceError(errorCode); }
  if (bytes.length > maxBytes) throw localVoiceError(errorCode);
  try { return new TextDecoder("utf-8", { fatal: true }).decode(bytes).replace(/^\uFEFF/, ""); }
  catch { throw localVoiceError(errorCode); }
}

function loadLiveVoiceSettings(options) {
  if (!options.voiceProfilePath) return null;
  const profileText = readLocalVoiceText(options.voiceProfilePath, 65536, "voice_profile_unreadable");
  let profile;
  try { profile = JSON.parse(profileText); }
  catch { throw localVoiceError("invalid_voice_profile_json"); }
  const residentInstructions = options.voiceInstructionsFile
    ? readLocalVoiceText(options.voiceInstructionsFile, 48000, "voice_instructions_unreadable") : "";
  const instructions = buildLiveVoiceInstructions(residentInstructions);
  return buildLiveVoiceSessionSettings(profile, options.voiceBindingId, instructions);
}

async function runLiveProbe(options, discordToken, apiKey, dependencies = {}) {
  const DiscordClient = dependencies.Client || Client;
  const Socket = dependencies.WebSocket || WebSocket;
  const transport = dependencies.voice || voice;
  const Decoder = dependencies.OpusScript || OpusScript;
  const channelTypes = dependencies.ChannelType || ChannelType;
  const log = dependencies.log || console.log;
  const liveSessionSettings = dependencies.liveSessionSettings ?? null;
  const consentSignal = dependencies.consentSignal ?? null;
  if (consentSignal !== null && (typeof consentSignal.aborted !== "boolean" ||
      typeof consentSignal.addEventListener !== "function" ||
      typeof consentSignal.removeEventListener !== "function")) {
    throw localVoiceError("invalid_consent_signal");
  }
  const ownsClient = !dependencies.client;
  const client = dependencies.client || new DiscordClient({
    intents: [GatewayIntentBits.Guilds, GatewayIntentBits.GuildVoiceStates],
  });
  const queue = new InputQueue();
  const inputConverter = new Stereo48ToMono24();
  const outputConverter = new Mono24ToStereo48();
  let guild, connection, stream, decoder, player, resource, output, socket, inputTimer, closeTimer, coordinator;
  let workerShutdown = null, workerShutdownEvidence = null, participantTurnWatcher = null;
  let voiceReady = false, started = false, finalized = false, settled = false;
  const runtimeBound = typeof dependencies.createDelegation === "function";
  let runtimePlaybackGateOpen = !runtimeBound, suppressedOutputChunks = 0;
  let runtimePlaybackGateAwaitingTranscript = false, runtimeResultAckEndMs = null;
  let latestOutputTranscriptStartMs = -1, latestOutputTranscriptEndMs = -1;
  let setupStage = "discord_login";
  let latestUsageSeconds = null, inputPackets = 0, outputChunks = 0, errorCode = null;
  const localErrors = [];
  let inputFramesSent = 0, inputAudioBytes = 0, maxInputPacketBytes = 0, peakQueueBytes = 0;
  let outputSignalChunks = 0, outputPcmBytes = 0, queuedOutputChunks = 0, queuedOutputPcmBytes = 0;
  let playbackMilliseconds = 0, playbackDurationObserved = false, deliveryEvidence = null;
  const playerStates = new Set();
  const traceStartedAt = performance.now();
  const playbackTrace = [];
  const maxPlaybackTraceEvents = 48;
  let playbackTraceDropped = 0;
  const runtimeResultAppendIds = new Map();
  const runtimeReplyPromptIds = new Set();
  const runtimeReplyPromptTimers = new Map();
  let runtimeReplyTranscriptTimer = null;
  const runtimeAudioQueue = [];
  const outputResourceStates = new WeakMap();
  let runtimeAudioQueueHead = 0, runtimeAudioQueueBytes = 0;
  let outputBackpressured = false;
  const runtimeAudioQueueStats = {
    totalChunks: 0, totalBytes: 0, peakChunks: 0, peakBytes: 0,
    rolledChunks: 0, rolledBytes: 0, discardedChunks: 0, discardedBytes: 0,
    flushedChunks: 0, flushedBytes: 0, backpressureEvents: 0,
  };
  let lastAudioQueueRollTelemetry = 0;
  let pendingRuntimeReplyRequestId = null, runtimeReplyPromptInFlight = false;
  const providerEventCounts = {
    inputTranscriptFragments: 0,
    clientDelegations: 0,
    outputTranscriptFragments: 0,
    outputAudioDeltas: 0,
    thinkingAppendAcks: 0,
    commentaryAppendAcks: 0,
  };
  const voiceTransportDebugCounts = {
    daveSessionInitialized: 0,
    daveSessionReinitialized: 0,
    daveExternalSenderSet: 0,
    daveSessionReset: 0,
    daveEpochPrepared: 0,
    daveTransitionPrepared: 0,
    daveTransitionExecuted: 0,
    daveDecryptFailures: 0,
    daveMlsControlErrors: 0,
  };
  function countVoiceTransportDebug(message) {
    if (typeof message !== "string") return;
    // @discordjs/voice debug strings can include transport addresses and native
    // error text. Keep only fixed, aggregate DAVE event classes; never retain
    // or print the source message.
    if (/^\[DAVE\] Session initialized for protocol version \d+$/.test(message)) {
      voiceTransportDebugCounts.daveSessionInitialized++;
    } else if (/^\[DAVE\] Session reinitialized for protocol version \d+$/.test(message)) {
      voiceTransportDebugCounts.daveSessionReinitialized++;
    } else if (message === "[DAVE] Set MLS external sender") {
      voiceTransportDebugCounts.daveExternalSenderSet++;
    } else if (message === "[DAVE] Session reset") {
      voiceTransportDebugCounts.daveSessionReset++;
    } else if (/^\[DAVE\] Preparing for epoch \(\d+\)$/.test(message)) {
      voiceTransportDebugCounts.daveEpochPrepared++;
    } else if (/^\[DAVE\] Preparing for transition \(\d+, v\d+\)$/.test(message)) {
      voiceTransportDebugCounts.daveTransitionPrepared++;
    } else if (/^\[DAVE\] Transition executed \(v\d+ -> v\d+, id: \d+\)$/.test(message)) {
      voiceTransportDebugCounts.daveTransitionExecuted++;
    } else if (/^\[DAVE\] Failed to decrypt a packet(?: \(|$)/.test(message)) {
      voiceTransportDebugCounts.daveDecryptFailures++;
    } else if (/^\[DAVE\] MLS (?:commit|welcome) errored from transition \d+:/.test(message)) {
      voiceTransportDebugCounts.daveMlsControlErrors++;
    }
  }
  function tracePlayback(event, details = {}) {
    const item = { event, elapsedMs: Math.max(0, Math.round(performance.now() - traceStartedAt)) };
    if (typeof details.bufferStage === "string" && /^[a-z_]{1,32}$/.test(details.bufferStage)) {
      item.bufferStage = details.bufferStage;
    }
    for (const key of ["from", "to", "playerState"]) {
      if (typeof details[key] === "string" && /^[A-Za-z_]{1,24}$/.test(details[key])) item[key] = details[key];
    }
    if (typeof details.reason === "string" && /^[a-z_]{1,48}$/.test(details.reason)) item.reason = details.reason;
    if (typeof details.code === "string" && /^[A-Za-z0-9_.:-]{1,80}$/.test(details.code)) item.code = details.code;
    for (const key of ["sourceDestroyed", "sourceReadableEnded", "resourceDestroyed", "resourceReadableEnded",
      "playbackGateOpen", "participantTurnPending", "transcriptReady", "awaitingTranscript"]) {
      if (typeof details[key] === "boolean") item[key] = details[key];
    }
    for (const key of ["resultAckEndMs", "latestOutputTranscriptStartMs", "latestOutputTranscriptEndMs",
      "transcriptGateLagMs", "timeoutMs"]) {
      if (Number.isSafeInteger(details[key]) && details[key] >= -1) item[key] = details[key];
    }
    for (const key of ["incomingBytes", "pendingBytes", "pendingChunks", "maxBytes", "maxChunks",
      "writableLength", "writableHighWaterMark", "pcmBytes", "incomingEncodedChars", "maxEncodedChars",
      "rolledChunks", "rolledBytes", "totalChunks", "totalBytes", "peakChunks", "peakBytes",
      "discardedChunks", "discardedBytes", "flushedChunks", "flushedBytes", "backpressureEvents"]) {
      if (Number.isSafeInteger(details[key]) && details[key] >= 0) item[key] = details[key];
    }
    // Keep the end of the session visible when the bounded event list fills.
    if (playbackTrace.length >= maxPlaybackTraceEvents) {
      playbackTrace.shift();
      playbackTraceDropped++;
    }
    playbackTrace.push(item);
    reportTelemetry("probe_event", { probeEvent: event, ...item });
  }
  function reportTelemetry(event, details = {}) {
    try { dependencies.onTelemetry?.(event, details); } catch {}
  }
  function setSetupStage(stage) {
    setupStage = stage;
    reportTelemetry("probe_setup_stage", { stage });
  }
  reportTelemetry("probe_started", { runtimeBound });
  setSetupStage(setupStage);
  function clearRuntimeReplyPromptTimer(eventId) {
    const timer = runtimeReplyPromptTimers.get(eventId);
    if (timer) clearTimeout(timer);
    runtimeReplyPromptTimers.delete(eventId);
  }
  function clearRuntimeReplyTranscriptTimer() {
    if (runtimeReplyTranscriptTimer) clearTimeout(runtimeReplyTranscriptTimer);
    runtimeReplyTranscriptTimer = null;
  }
  function clearRuntimeReplyPromptTimers() {
    for (const eventId of runtimeReplyPromptTimers.keys()) clearRuntimeReplyPromptTimer(eventId);
  }
  function clearRuntimeReplyWaits() {
    clearRuntimeReplyPromptTimers();
    runtimeReplyPromptIds.clear();
    runtimeReplyPromptInFlight = false;
    clearRuntimeReplyTranscriptTimer();
  }
  function waitForRuntimeReplyTranscript() {
    clearRuntimeReplyTranscriptTimer();
    const timer = setTimeout(() => {
      runtimeReplyTranscriptTimer = null;
      if (!guard.active || !runtimePlaybackGateAwaitingTranscript) return;
      const queued = snapshotRuntimeAudioQueue();
      runtimePlaybackGateAwaitingTranscript = false;
      runtimePlaybackGateOpen = false;
      discardRuntimeAudioQueue("transcript_timeout");
      tracePlayback("runtime_reply_transcript_timeout", {
        timeoutMs: RUNTIME_REPLY_TRANSCRIPT_TIMEOUT_MS,
        playbackGateOpen: false,
        awaitingTranscript: true,
        resultAckEndMs: runtimeResultAckEndMs ?? -1,
        latestOutputTranscriptStartMs,
        latestOutputTranscriptEndMs,
        pendingChunks: queued.pendingChunks,
        pendingBytes: queued.pendingBytes,
      });
    }, RUNTIME_REPLY_TRANSCRIPT_TIMEOUT_MS);
    timer.unref?.();
    runtimeReplyTranscriptTimer = timer;
  }
  function sendRuntimeReplyPrompt() {
    if (!guard.active || !socket || socket.readyState !== Socket.OPEN) return false;
    const eventId = `voice_reply_prompt_${randomUUID()}`;
    runtimeReplyPromptIds.add(eventId);
    try {
      socket.send(JSON.stringify({ type: "session.thinking.append", event_id: eventId,
        delegation_id: null,
        content: "The latest commentary update is the response. Reply aloud now using it; do not add facts." }));
      runtimeReplyPromptInFlight = true;
      tracePlayback("runtime_reply_prompt_sent", { playbackGateOpen: false });
      const timer = setTimeout(() => {
        runtimeReplyPromptTimers.delete(eventId);
        if (!guard.active || !runtimeReplyPromptIds.delete(eventId)) return;
        runtimeReplyPromptInFlight = false;
        tracePlayback("runtime_reply_prompt_ack_timeout", {
          timeoutMs: RUNTIME_REPLY_PROMPT_ACK_TIMEOUT_MS,
          playbackGateOpen: false,
        });
      }, RUNTIME_REPLY_PROMPT_ACK_TIMEOUT_MS);
      timer.unref?.();
      runtimeReplyPromptTimers.set(eventId, timer);
      return true;
    } catch {
      clearRuntimeReplyPromptTimer(eventId);
      runtimeReplyPromptIds.delete(eventId);
      guard.stop("provider_send_error");
      return false;
    }
  }
  function pendingRuntimeAudioChunks() {
    return runtimeAudioQueue.length - runtimeAudioQueueHead;
  }
  function snapshotRuntimeAudioQueue() {
    return {
      ...runtimeAudioQueueStats,
      pendingChunks: pendingRuntimeAudioChunks(),
      pendingBytes: runtimeAudioQueueBytes,
      maxChunks: MAX_RUNTIME_AUDIO_QUEUE_CHUNKS,
      maxBytes: MAX_RUNTIME_AUDIO_QUEUE_BYTES,
    };
  }
  function resetRuntimeAudioQueue() {
    runtimeAudioQueue.length = 0;
    runtimeAudioQueueHead = 0;
    runtimeAudioQueueBytes = 0;
  }
  function discardRuntimeAudioQueue(reason = "unspecified") {
    const pendingChunks = pendingRuntimeAudioChunks();
    if (pendingChunks > 0) {
      const discardedBytes = runtimeAudioQueueBytes;
      suppressedOutputChunks += pendingChunks;
      runtimeAudioQueueStats.discardedChunks += pendingChunks;
      runtimeAudioQueueStats.discardedBytes += discardedBytes;
      tracePlayback("runtime_audio_queue_discarded", {
        reason, discardedChunks: pendingChunks, discardedBytes, playbackGateOpen: runtimePlaybackGateOpen,
      });
    }
    resetRuntimeAudioQueue();
  }
  function createOutputResource() {
    const source = new PassThrough({ highWaterMark: 384000 });
    outputBackpressured = false;
    const sourceState = { hadAudio: false, retiredByPlayer: false };
    output = source;
    tracePlayback("audio_source_created");
    source.on("error", (error) => {
      tracePlayback("audio_source_error", {
        code: safeErrorCode(error), playerState: safeStatus(player?.state?.status,
          ["idle", "buffering", "playing", "paused", "autopaused"]),
        sourceDestroyed: source.destroyed, sourceReadableEnded: source.readableEnded,
        playbackGateOpen: runtimePlaybackGateOpen,
      });
      if (sourceState.retiredByPlayer && error?.code === "ERR_STREAM_PREMATURE_CLOSE") {
        tracePlayback("audio_resource_retired_cleanly", { playbackGateOpen: runtimePlaybackGateOpen });
        return;
      }
      recordLocalError("audio_output_stream", error);
      guard.stop("playback_error");
    });
    for (const eventName of ["end", "finish", "close"]) {
      source.on(eventName, () => tracePlayback(`audio_source_${eventName}`, {
        playerState: safeStatus(player?.state?.status, ["idle", "buffering", "playing", "paused", "autopaused"]),
        sourceDestroyed: source.destroyed, sourceReadableEnded: source.readableEnded,
        playbackGateOpen: runtimePlaybackGateOpen,
      }));
    }
    const nextResource = transport.createAudioResource(source, { inputType: transport.StreamType.Raw });
    resource = nextResource;
    outputResourceStates.set(nextResource, sourceState);
    if (nextResource?.playStream && typeof nextResource.playStream.on === "function") {
      nextResource.playStream.on("error", (error) => tracePlayback("discord_resource_error", {
        code: safeErrorCode(error), resourceDestroyed: nextResource.playStream.destroyed,
        resourceReadableEnded: nextResource.playStream.readableEnded,
        playbackGateOpen: runtimePlaybackGateOpen,
      }));
      for (const eventName of ["end", "finish", "close"]) {
        nextResource.playStream.on(eventName, () => tracePlayback(`discord_resource_${eventName}`, {
          resourceDestroyed: nextResource.playStream.destroyed,
          resourceReadableEnded: nextResource.playStream.readableEnded,
          playbackGateOpen: runtimePlaybackGateOpen,
        }));
      }
    }
    return nextResource;
  }
  function ensureOutputResource() {
    if (output && !output.destroyed && !output.writableEnded) return true;
    if (!guard.active || !player || player.state?.status !== "idle") {
      if (guard.active) guard.stop("playback_error");
      return false;
    }
    try {
      player.play(createOutputResource());
      tracePlayback("audio_resource_restarted", { playerState: "buffering", playbackGateOpen: runtimePlaybackGateOpen });
      return true;
    } catch {
      guard.stop("playback_error");
      return false;
    }
  }
  function playOutputAudio(input) {
    if (!guard.active) return false;
    if (hasSignal(input)) outputSignalChunks++;
    let pcm;
    try { pcm = outputConverter.convert(input); }
    catch (error) {
      recordLocalError("audio_output_conversion", error);
      guard.stop("playback_error");
      return false;
    }
    outputChunks++;
    outputPcmBytes += pcm.length;
    if (!pcm.length) return true;
    if (!ensureOutputResource()) return false;
    const sourceState = outputResourceStates.get(resource);
    if (!sourceState) { guard.stop("playback_error"); return false; }
    sourceState.hadAudio = true;
    let accepted;
    try { accepted = output.write(pcm); }
    catch (error) {
      recordLocalError("audio_output_stream", error);
      guard.stop("playback_error");
      return false;
    }
    queuedOutputChunks++;
    queuedOutputPcmBytes += pcm.length;
    if (!accepted) {
      const backpressuredOutput = output;
      outputBackpressured = true;
      runtimeAudioQueueStats.backpressureEvents++;
      tracePlayback("output_stream_backpressure", { bufferStage: "output_stream_backpressure", pcmBytes: pcm.length,
        writableLength: output.writableLength, writableHighWaterMark: output.writableHighWaterMark });
      backpressuredOutput.once("drain", () => {
        if (!guard.active) return;
        if (output === backpressuredOutput) outputBackpressured = false;
        tracePlayback("output_stream_drain", { writableLength: backpressuredOutput.writableLength,
          writableHighWaterMark: backpressuredOutput.writableHighWaterMark });
        drainRuntimeAudioQueue();
      });
    }
    return true;
  }
  function drainRuntimeAudioQueue() {
    while (pendingRuntimeAudioChunks() > 0 && runtimePlaybackGateOpen && guard.active && !outputBackpressured) {
      const input = runtimeAudioQueue[runtimeAudioQueueHead];
      runtimeAudioQueue[runtimeAudioQueueHead++] = null;
      runtimeAudioQueueBytes -= input.length;
      if (!playOutputAudio(input)) {
        runtimeAudioQueueStats.discardedChunks++;
        runtimeAudioQueueStats.discardedBytes += input.length;
        return false;
      }
      runtimeAudioQueueStats.flushedChunks++;
      runtimeAudioQueueStats.flushedBytes += input.length;
    }
    if (runtimeAudioQueueHead > 1024 && runtimeAudioQueueHead * 2 >= runtimeAudioQueue.length) {
      runtimeAudioQueue.splice(0, runtimeAudioQueueHead);
      runtimeAudioQueueHead = 0;
    } else if (runtimeAudioQueueHead === runtimeAudioQueue.length) {
      resetRuntimeAudioQueue();
    }
    return guard.active;
  }
  function enqueueRuntimeAudio(input) {
    runtimeAudioQueueStats.totalChunks++;
    runtimeAudioQueueStats.totalBytes += input.length;
    let rolledThisCall = 0;
    while (pendingRuntimeAudioChunks() + 1 > MAX_RUNTIME_AUDIO_QUEUE_CHUNKS ||
        runtimeAudioQueueBytes + input.length > MAX_RUNTIME_AUDIO_QUEUE_BYTES) {
      const oldest = runtimeAudioQueue[runtimeAudioQueueHead];
      runtimeAudioQueue[runtimeAudioQueueHead++] = null;
      runtimeAudioQueueBytes -= oldest.length;
      runtimeAudioQueueStats.rolledChunks++;
      runtimeAudioQueueStats.rolledBytes += oldest.length;
      rolledThisCall++;
    }
    runtimeAudioQueue.push(input);
    runtimeAudioQueueBytes += input.length;
    runtimeAudioQueueStats.peakChunks = Math.max(runtimeAudioQueueStats.peakChunks, pendingRuntimeAudioChunks());
    runtimeAudioQueueStats.peakBytes = Math.max(runtimeAudioQueueStats.peakBytes, runtimeAudioQueueBytes);
    if (rolledThisCall && (lastAudioQueueRollTelemetry === 0 ||
        runtimeAudioQueueStats.rolledChunks - lastAudioQueueRollTelemetry >= 128)) {
      lastAudioQueueRollTelemetry = runtimeAudioQueueStats.rolledChunks;
      const stage = runtimePlaybackGateOpen ? "output_stream_backpressure" : "transcript_preroll";
      tracePlayback("runtime_audio_queue_rolled", { bufferStage: stage,
        rolledChunks: runtimeAudioQueueStats.rolledChunks, rolledBytes: runtimeAudioQueueStats.rolledBytes,
        pendingChunks: pendingRuntimeAudioChunks(), pendingBytes: runtimeAudioQueueBytes,
        maxChunks: MAX_RUNTIME_AUDIO_QUEUE_CHUNKS, maxBytes: MAX_RUNTIME_AUDIO_QUEUE_BYTES });
    }
    if (runtimeAudioQueueHead > 1024 && runtimeAudioQueueHead * 2 >= runtimeAudioQueue.length) {
      runtimeAudioQueue.splice(0, runtimeAudioQueueHead);
      runtimeAudioQueueHead = 0;
    }
    if (runtimePlaybackGateOpen) return drainRuntimeAudioQueue();
    return true;
  }
  function safeStatus(value, allowed) { return allowed.includes(value) ? value : "other"; }
  function safeErrorCode(error) {
    return typeof error?.code === "string" && /^[A-Za-z0-9_.:-]{1,80}$/.test(error.code) ? error.code : null;
  }
  let resolveFinal;
  const finalEvent = new Promise((resolve) => { resolveFinal = resolve; });
  function settleFinal() { if (!settled) { settled = true; clearTimeout(closeTimer); resolveFinal(); } }
  function closeProvider() {
    if (!socket) { settleFinal(); return; }
    if (finalized) { try { socket.close(); } catch {} settleFinal(); return; }
    if (started && socket.readyState === Socket.OPEN) {
      try {
        socket.send(JSON.stringify({ type: "session.close" }));
        closeTimer = setTimeout(() => { try { socket.terminate(); } catch {} settleFinal(); }, dependencies.closeTimeoutMs || 5000);
        return;
      } catch {}
    }
    try { socket.terminate(); } catch {}
    settleFinal();
  }
  const guard = makeGuard(options.seconds, () => {
    clearRuntimeReplyWaits();
    try { workerShutdown = coordinator?.close("session_stopped") ?? workerShutdown; } catch {}
    participantTurnWatcher?.close();
    discardRuntimeAudioQueue("session_stop");
    clearInterval(inputTimer);
    queue.clear();
    try { stream?.destroy(); } catch {}
    try { decoder?.delete(); } catch {}
    if (Number.isFinite(resource?.playbackDuration)) {
      playbackMilliseconds = resource.playbackDuration;
      playbackDurationObserved = true;
    }
    let summary = null;
    try { if (typeof coordinator?.deliverySummary === "function") summary = coordinator.deliverySummary(); } catch {}
    deliveryEvidence = {
      sessionStopReason: guard.reason,
      commentaryAppends: summary?.commentaryAppends || null,
      generatedOutputTranscriptFragments: summary?.generatedOutputTranscriptFragments ?? 0,
      transcriptWindow: summary?.transcriptWindow || null,
      generatedOutputTranscriptDelivery: "unknown",
      delegations: summary?.delegations || [],
      outputAudioDeltas: outputChunks,
      outputSignalDeltas: outputSignalChunks,
      decodedOutputPcmBytes: outputPcmBytes,
      queuedOutputChunks,
      queuedOutputPcmBytes,
      localPlaybackMilliseconds: playbackMilliseconds,
      localPlaybackDurationObserved: playbackDurationObserved,
      localPlayerStates: [...playerStates],
      localErrors: structuredClone(localErrors),
      heardByParticipant: "unknown",
    };
    try { player?.stop(true); } catch {}
    try { output?.destroy(); } catch {}
    try { connection?.destroy(); } catch {}
    if (ownsClient) { try { client.destroy(); } catch {} }
    closeProvider();
  });
  function recordLocalError(stage, error) {
    if (!guard.active || localErrors.length >= 4) return;
    // Keep diagnostics useful without copying arbitrary provider or transport
    // error messages into logs; those may include session or content data.
    const name = typeof error?.name === "string" && /^[A-Za-z0-9_$.-]{1,60}$/.test(error.name)
      ? error.name : "Error";
    const code = typeof error?.code === "string" && /^[A-Za-z0-9_.:-]{1,80}$/.test(error.code)
      ? error.code
      : Number.isInteger(error?.code) && error.code >= 0 && error.code <= 999999999
        ? String(error.code) : null;
    const item = { stage, name, code };
    localErrors.push(item);
    reportTelemetry("local_error", item);
  }
  const stopBySignal = () => guard.stop("operator_cancelled");
  const withdrawConsent = () => {
    const reason = consentSignal?.reason;
    guard.stop(["idle_timeout", "resident_withdrawn", "session_authority_failed"].includes(reason)
      ? reason : "consent_withdrawn");
  };
  process.once("SIGINT", stopBySignal);
  process.once("SIGTERM", stopBySignal);
  consentSignal?.addEventListener("abort", withdrawConsent, { once: true });
  if (consentSignal?.aborted) withdrawConsent();
  const onClientError = (error) => { recordLocalError("discord_gateway", error); guard.stop("discord_gateway_error"); };
  const onShardDisconnect = () => guard.stop("discord_gateway_disconnected");
  const onVoiceStateUpdate = (oldState, newState) => {
    if (!guild || !client.user || !guard.active) return;
    if (newState?.channelId === options.channel && newState.id !== options.participant &&
      newState.id !== client.user.id) return guard.stop("membership_changed");
    if (oldState?.channelId === options.channel && newState?.channelId !== options.channel &&
      (oldState.id === options.participant || (voiceReady && oldState.id === client.user.id))) {
      return guard.stop("membership_changed");
    }
    enforceParticipants(guild.voiceStates.cache.values(), options.channel,
      options.participant, client.user.id, guard, voiceReady);
  };
  client.on("error", onClientError);
  client.on("shardDisconnect", onShardDisconnect);
  client.on("voiceStateUpdate", onVoiceStateUpdate);

  try {
    const ready = new Promise((resolve) => {
      if (client.isReady()) resolve(); else client.once(Events.ClientReady, resolve);
    });
    if (ownsClient) {
      setSetupStage("discord_login");
      const login = client.login(discordToken);
      login.then(() => { if (!guard.active) client.destroy(); }, () => {});
      await whileActive(login, guard);
    }
    setSetupStage("gateway_ready");
    await whileActive(ready, guard);
    if (!client.user || client.user.id === options.participant) throw new Error("invalid_discord_bot_identity");
    setSetupStage("guild_fetch");
    guild = await whileActive(client.guilds.fetch(options.guild), guard);
    setSetupStage("channel_fetch");
    const channel = await whileActive(guild.channels.fetch(options.channel), guard);
    if (!channel || channel.type !== channelTypes.GuildVoice) throw new Error("invalid_voice_channel");
    if ([...guild.voiceStates.cache.values()].some((s) => s.id === client.user.id && s.channelId)) {
      throw new Error("bot_already_in_voice");
    }
    if (!participantsAreAllowed(guild.voiceStates.cache.values(), options.channel,
      options.participant, client.user.id)) throw new Error("participant_not_alone");
    setSetupStage("voice_join");
    connection = transport.joinVoiceChannel({ guildId: options.guild, channelId: options.channel,
      adapterCreator: guild.voiceAdapterCreator, selfDeaf: false, selfMute: false, debug: true });
    connection.on("error", (error) => {
      recordLocalError("discord_voice_connection", error);
      guard.stop("voice_connection_error");
    });
    connection.on("stateChange", (old, next) => {
      tracePlayback("voice_connection_state", {
        from: safeStatus(old?.status, ["connecting", "signalling", "ready", "disconnected", "destroyed"]),
        to: safeStatus(next?.status, ["connecting", "signalling", "ready", "disconnected", "destroyed"]),
      });
      if (guard.active && (next.status === transport.VoiceConnectionStatus.Disconnected ||
        next.status === transport.VoiceConnectionStatus.Destroyed)) guard.stop("voice_connection_lost");
    });
    connection.on("debug", countVoiceTransportDebug);
    setSetupStage("voice_ready");
    await whileActive(transport.entersState(connection, transport.VoiceConnectionStatus.Ready, 15000), guard);
    if (!enforceParticipants(guild.voiceStates.cache.values(), options.channel,
      options.participant, client.user.id, guard, true)) throw new Stopped(guard.reason);
    voiceReady = true;

    setSetupStage("provider_connect");
    const providerHeaders = { Authorization: `Bearer ${apiKey}` };
    if (dependencies.openaiProjectId) providerHeaders["OpenAI-Project"] = dependencies.openaiProjectId;
    socket = new Socket("wss://api.openai.com/v1/live/sessions", {
      headers: providerHeaders, maxPayload: 1024 * 1024,
    });
    socket.on("open", () => {
      if (!guard.active) return socket.terminate();
      if (!enforceParticipants(guild.voiceStates.cache.values(), options.channel,
        options.participant, client.user.id, guard, true)) return;
      try { socket.send(JSON.stringify(sessionStart(liveSessionSettings))); }
      catch { guard.stop("provider_send_error"); }
    });
    socket.on("error", (error) => {
      recordLocalError("provider_connection", error);
      guard.stop("provider_connection_error");
    });
    socket.on("close", () => { settleFinal(); if (guard.active) guard.stop("provider_connection_lost"); });
    socket.on("message", (data) => {
      let event;
      try { event = JSON.parse(data.toString()); } catch { return guard.stop("invalid_provider_event"); }
      if (event.type === "session.started") {
        providerEventCounts.sessionStarted = (providerEventCounts.sessionStarted || 0) + 1;
        tracePlayback("live_session_started");
      } else if (event.type === "session.input_transcript.delta") providerEventCounts.inputTranscriptFragments++;
      else if (event.type === "session.delegation.created" && event.delegation?.target === "client") {
        providerEventCounts.clientDelegations++;
      } else if (event.type === "session.output_transcript.delta") providerEventCounts.outputTranscriptFragments++;
      else if (event.type === "session.output_audio.delta") providerEventCounts.outputAudioDeltas++;
      else if (event.type === "session.thinking.appended") {
        providerEventCounts.thinkingAppendAcks++;
        if (typeof event.client_event_id === "string" && runtimeReplyPromptIds.delete(event.client_event_id)) {
          clearRuntimeReplyPromptTimer(event.client_event_id);
          runtimeReplyPromptInFlight = false;
          runtimeResultAckEndMs = Number.isSafeInteger(event.end_ms) && event.end_ms >= 0 ? event.end_ms : null;
          const participantTurnPending = Boolean(participantTurnWatcher?.hasPendingTurn);
          const transcriptReady = runtimeResultAckEndMs !== null &&
            latestOutputTranscriptStartMs >= runtimeResultAckEndMs;
          runtimePlaybackGateAwaitingTranscript = !participantTurnPending && !transcriptReady;
          runtimePlaybackGateOpen = !participantTurnPending && transcriptReady;
          if (runtimePlaybackGateOpen) {
            pendingRuntimeReplyRequestId = null;
            clearRuntimeReplyTranscriptTimer();
            drainRuntimeAudioQueue();
          } else if (runtimePlaybackGateAwaitingTranscript) {
            waitForRuntimeReplyTranscript();
          } else {
            clearRuntimeReplyTranscriptTimer();
          }
          tracePlayback("runtime_reply_prompt_ack", {
            playbackGateOpen: runtimePlaybackGateOpen,
            participantTurnPending,
            transcriptReady,
            awaitingTranscript: runtimePlaybackGateAwaitingTranscript,
            resultAckEndMs: runtimeResultAckEndMs,
            latestOutputTranscriptStartMs,
            latestOutputTranscriptEndMs,
            transcriptGateLagMs: runtimeResultAckEndMs !== null && latestOutputTranscriptStartMs >= 0
              ? Math.max(0, runtimeResultAckEndMs - latestOutputTranscriptStartMs) : -1,
          });
        }
      }
      else if (event.type === "session.commentary.appended") {
        providerEventCounts.commentaryAppendAcks++;
        if (coordinator) {
          try { coordinator.handle(event); }
          catch (error) { recordLocalError("runtime_delegation", error); guard.stop("delegation_error"); return; }
        }
        if (typeof event.client_event_id === "string" && runtimeResultAppendIds.has(event.client_event_id)) {
          const requestId = runtimeResultAppendIds.get(event.client_event_id);
          runtimeResultAppendIds.delete(event.client_event_id);
          const resultAckEndMs = Number.isSafeInteger(event.end_ms) && event.end_ms >= 0 ? event.end_ms : null;
          const participantTurnPending = Boolean(participantTurnWatcher?.hasPendingTurn);
          const transcriptReady = resultAckEndMs !== null && latestOutputTranscriptStartMs >= resultAckEndMs;
          const appOwnedTurn = typeof requestId === "string" && requestId.startsWith("app_");
          tracePlayback("runtime_result_context_ack", {
            playbackGateOpen: !participantTurnPending && transcriptReady,
            participantTurnPending,
            transcriptReady,
            awaitingTranscript: !participantTurnPending && !transcriptReady,
            resultAckEndMs,
            latestOutputTranscriptStartMs,
            latestOutputTranscriptEndMs,
            transcriptGateLagMs: resultAckEndMs !== null && latestOutputTranscriptStartMs >= 0
              ? Math.max(0, resultAckEndMs - latestOutputTranscriptStartMs) : -1,
          });
          if (appOwnedTurn && participantTurnPending) {
            pendingRuntimeReplyRequestId = requestId;
            clearRuntimeReplyPromptTimers();
            runtimeReplyPromptIds.clear();
            runtimeReplyPromptInFlight = false;
            runtimeResultAckEndMs = null;
            runtimePlaybackGateAwaitingTranscript = false;
            runtimePlaybackGateOpen = false;
            clearRuntimeReplyTranscriptTimer();
            tracePlayback("runtime_reply_deferred_until_participant_quiet", {
              participantTurnPending: true,
            });
          } else if (appOwnedTurn && !transcriptReady) {
            // An app-owned turn has no provider delegation ID to resume. Give
            // Live an explicit cue to speak the already-appended Runtime result.
            pendingRuntimeReplyRequestId = requestId;
            runtimeResultAckEndMs = null;
            runtimePlaybackGateAwaitingTranscript = false;
            runtimePlaybackGateOpen = false;
            sendRuntimeReplyPrompt();
          } else {
            runtimeResultAckEndMs = resultAckEndMs;
            runtimePlaybackGateAwaitingTranscript = !participantTurnPending && !transcriptReady;
            runtimePlaybackGateOpen = !participantTurnPending && transcriptReady;
            if (runtimePlaybackGateOpen) {
              pendingRuntimeReplyRequestId = null;
              clearRuntimeReplyTranscriptTimer();
              drainRuntimeAudioQueue();
            } else if (runtimePlaybackGateAwaitingTranscript) {
              waitForRuntimeReplyTranscript();
            }
          }
        }
      }
      if (event.type === "session.output_transcript.delta" && runtimePlaybackGateAwaitingTranscript &&
          !participantTurnWatcher?.hasPendingTurn && typeof event.delta === "string" && event.delta.trim() &&
          runtimeResultAckEndMs !== null && Number.isSafeInteger(event.start_ms) &&
          event.start_ms >= runtimeResultAckEndMs) {
        runtimePlaybackGateAwaitingTranscript = false;
        runtimePlaybackGateOpen = true;
        pendingRuntimeReplyRequestId = null;
        clearRuntimeReplyTranscriptTimer();
        tracePlayback("runtime_output_transcript_authorized", {
          playbackGateOpen: true, resultAckEndMs: runtimeResultAckEndMs,
          latestOutputTranscriptStartMs: event.start_ms,
          latestOutputTranscriptEndMs: Number.isSafeInteger(event.end_ms) ? event.end_ms : -1,
        });
        drainRuntimeAudioQueue();
      }
      if (event.type === "session.output_transcript.delta" && typeof event.delta === "string" && event.delta.trim() &&
          Number.isSafeInteger(event.start_ms)) {
        latestOutputTranscriptStartMs = Math.max(latestOutputTranscriptStartMs, event.start_ms);
        if (Number.isSafeInteger(event.end_ms) && event.end_ms >= 0) {
          latestOutputTranscriptEndMs = Math.max(latestOutputTranscriptEndMs, event.end_ms);
        }
      }
      if (event.type === "session.closed") {
        finalized = true;
        if (Number.isFinite(event.usage?.seconds)) latestUsageSeconds = event.usage.seconds;
        settleFinal();
        if (guard.active) guard.stop("provider_closed");
        else { try { socket.close(); } catch {} }
        return;
      }
      if (event.type === "session.usage.updated" && Number.isFinite(event.usage?.seconds)) {
        latestUsageSeconds = event.usage.seconds;
        if (latestUsageSeconds * 5 / 60 >= options.budgetCents) guard.stop("budget_allowance");
        return;
      }
      if (!guard.active) return;
      if (event.type === "error") {
        const code = event.error?.code;
        if (typeof code === "string" && /^[a-zA-Z0-9_]{1,60}$/.test(code)) errorCode = code;
        return guard.stop("provider_error");
      }
      if (event.type === "session.started" && !started) {
        if (event.session?.store === true) return guard.stop("unexpected_provider_storage");
        if (!enforceParticipants(guild.voiceStates.cache.values(), options.channel,
          options.participant, client.user.id, guard, true)) return;
        started = true;
        try {
          if (dependencies.onSessionStarted?.(event.session?.id) === false) {
            guard.stop("session_authority_failed");
            return;
          }
        } catch {
          guard.stop("session_authority_failed");
          return;
        }
        try { dependencies.onParticipantActivity?.("session_started"); } catch {}
        tracePlayback("live_session_initialized");
        try {
          // The CLI never supplies a delegation factory. A trusted caller can
          // inject one for isolated experiments; real Runtime authority and
          // transcript retention must be established separately.
          if (dependencies.createDelegation) {
            tracePlayback("runtime_worker_launch_requested");
            coordinator = dependencies.createDelegation({
              sessionId: event.session?.id,
              guildId: options.guild,
              channelId: options.channel,
              participantId: options.participant,
              botId: client.user.id,
              send: (update) => socket.send(JSON.stringify(update)),
              isAuthorized: () => guard.active && socket.readyState === Socket.OPEN &&
                participantsAreAllowed(guild.voiceStates.cache.values(), options.channel,
                  options.participant, client.user.id, true),
              readMembers: () => [...guild.voiceStates.cache.values()]
                .filter((state) => state.channelId === options.channel).map((state) => state.id),
              onRuntimeResult: (eventId, requestId) => {
                if (typeof eventId === "string" && eventId.length <= 200) {
                  runtimeResultAppendIds.set(eventId, requestId);
                }
                tracePlayback("runtime_result_append_sent");
              },
              onFailure: (failureCode) => guard.stop(failureCode === "worker_stop:budget_limit"
                ? "runtime_budget_limit" : "delegation_error"),
            });
            tracePlayback("runtime_worker_launched");
            participantTurnWatcher = new ParticipantTurnWatcher({
              participantId: options.participant,
              settleMs: dependencies.participantTurnSettleMs ?? 1500,
              onStart: () => {
                try { dependencies.onParticipantActivity?.("speech_started"); } catch {}
                coordinator?.noteParticipantSpeechStart();
                runtimePlaybackGateOpen = false;
                runtimePlaybackGateAwaitingTranscript = false;
                runtimeResultAckEndMs = null;
                latestOutputTranscriptStartMs = -1;
                latestOutputTranscriptEndMs = -1;
                clearRuntimeReplyWaits();
                discardRuntimeAudioQueue("participant_speech");
                try {
                  socket.send(JSON.stringify({ type: "session.thinking.append",
                    event_id: `voice_turn_quiet_${randomUUID()}`, delegation_id: null, content: "" }));
                } catch { guard.stop("provider_send_error"); return; }
                tracePlayback("participant_speech_started", { playbackGateOpen: false });
              },
              onTurn: () => {
                try { dependencies.onParticipantActivity?.("speech_settled"); } catch {}
                tracePlayback("participant_speech_settled", { playbackGateOpen: runtimePlaybackGateOpen });
                if (!guard.active || !coordinator) return;
                if (pendingRuntimeReplyRequestId !== null) {
                  pendingRuntimeReplyRequestId = null;
                  runtimeResultAckEndMs = null;
                  runtimePlaybackGateAwaitingTranscript = false;
                  runtimePlaybackGateOpen = false;
                  clearRuntimeReplyWaits();
                  tracePlayback("runtime_reply_abandoned_after_participant", {
                    reason: "new_participant_turn", playbackGateOpen: false,
                  });
                }
                try {
                  const submitted = coordinator.submitObservedTurn();
                  tracePlayback(submitted ? "application_turn_submitted" : "application_turn_no_fresh_text",
                    { playbackGateOpen: runtimePlaybackGateOpen });
                } catch (error) { recordLocalError("runtime_delegation", error); guard.stop("delegation_error"); }
              },
            }).attach(connection.receiver.speaking);
          }
          decoder = new Decoder(48000, 2, Decoder.Application.AUDIO);
          stream = connection.receiver.subscribe(options.participant, { end: { behavior: transport.EndBehaviorType.Manual } });
          stream.on("error", (error) => { recordLocalError("discord_receive_stream", error); guard.stop("receive_error"); });
          stream.on("data", (packet) => {
            if (!guard.active || !enforceParticipants(guild.voiceStates.cache.values(), options.channel,
              options.participant, client.user.id, guard, true)) return;
            try {
              const decoded = decoder.decode(packet);
              inputAudioBytes += decoded.length;
              maxInputPacketBytes = Math.max(maxInputPacketBytes, decoded.length);
              const pcm = inputConverter.convert(decoded);
              peakQueueBytes = Math.max(peakQueueBytes, queue.data.length + pcm.length);
              if (!queue.push(pcm)) return guard.stop("input_buffer_exceeded");
              inputPackets++;
            } catch { guard.stop("decode_error"); }
          });
          player = transport.createAudioPlayer();
          player.on("error", (error) => {
            tracePlayback("discord_player_error", { code: safeErrorCode(error),
              playerState: safeStatus(player?.state?.status, ["idle", "buffering", "playing", "paused", "autopaused"]),
              playbackGateOpen: runtimePlaybackGateOpen });
            recordLocalError("discord_audio_player", error);
            guard.stop("playback_error");
          });
          player.on("stateChange", (old, next) => {
            const from = safeStatus(old?.status, ["idle", "buffering", "playing", "paused", "autopaused"]);
            const to = safeStatus(next?.status, ["idle", "buffering", "playing", "paused", "autopaused"]);
            if (next?.status) playerStates.add(next.status);
            if (guard.active && old?.status === "playing" && next?.status === "idle" && old.resource) {
              const sourceState = outputResourceStates.get(old.resource);
              if (sourceState?.hadAudio) {
                sourceState.retiredByPlayer = true;
                tracePlayback("audio_resource_retired_by_player", { playbackGateOpen: runtimePlaybackGateOpen });
                if (old.resource === resource && outputBackpressured) {
                  outputBackpressured = false;
                  tracePlayback("output_stream_backpressure_cleared_on_player_retirement");
                  drainRuntimeAudioQueue();
                }
              }
            }
            tracePlayback("player_state", { from, to, playbackGateOpen: runtimePlaybackGateOpen });
          });
          connection.subscribe(player);
          player.play(createOutputResource());
          if (!guard.active) return;
          const pacer = new AudioPacer(performance.now());
          inputTimer = setInterval(() => {
            if (!guard.active || socket.readyState !== Socket.OPEN) return;
            if (!enforceParticipants(guild.voiceStates.cache.values(), options.channel,
              options.participant, client.user.id, guard, true)) return;
            if (socket.bufferedAmount > 128000) return guard.stop("provider_buffer_exceeded");
            try {
              const due = pacer.poll(performance.now());
              if (due.stalled) return guard.stop("input_clock_stalled");
              for (let i = 0; i < due.frames; i++) {
                socket.send(JSON.stringify({ type: "session.input_audio.append", audio: queue.take().toString("base64") }));
                inputFramesSent++;
              }
            }
            catch { guard.stop("provider_send_error"); }
          }, 10);
          log("Live test active. Your audio is being sent to OpenAI; the probe itself does not save audio or transcripts.");
        } catch (error) {
          recordLocalError("audio_setup", error);
          guard.stop("audio_setup_error");
        }
      } else if (event.type === "session.output_audio.delta" && started) {
        if (!enforceParticipants(guild.voiceStates.cache.values(), options.channel,
          options.participant, client.user.id, guard, true)) return;
        try {
          if (typeof event.delta !== "string") {
            tracePlayback("output_buffer_limit", { bufferStage: "invalid_encoded_delta" });
            return guard.stop("output_buffer_exceeded");
          }
          if (event.delta.length > 256000) {
            tracePlayback("output_buffer_limit", { bufferStage: "encoded_delta_size",
              incomingEncodedChars: event.delta.length, maxEncodedChars: 256000 });
            return guard.stop("output_buffer_exceeded");
          }
          const input = Buffer.from(event.delta, "base64");
          if (!runtimePlaybackGateOpen) {
            if (runtimePlaybackGateAwaitingTranscript && runtimeResultAckEndMs !== null) {
              const wasEmpty = pendingRuntimeAudioChunks() === 0;
              enqueueRuntimeAudio(input);
              if (wasEmpty && pendingRuntimeAudioChunks() > 0) {
                tracePlayback("runtime_audio_buffered_until_transcript", { playbackGateOpen: false });
              }
              return;
            }
            suppressedOutputChunks++;
            if (suppressedOutputChunks === 1) tracePlayback("runtime_audio_suppressed", { playbackGateOpen: false });
            return;
          }
          enqueueRuntimeAudio(input);
        } catch { guard.stop("output_decode_error"); }
      } else if (started && coordinator) {
        try { coordinator.handle(event); }
        catch (error) { recordLocalError("runtime_delegation", error); guard.stop("delegation_error"); }
      }
      // Without an explicitly injected coordinator, transcript events are ignored.
    });
    await guard.stopped;
  } catch (error) {
    if (!(error instanceof Stopped)) {
      recordLocalError(setupStage, error);
      const known = new Set(["invalid_test_bot", "invalid_voice_channel", "bot_already_in_voice", "participant_not_alone"]);
      const reason = known.has(error.message) ? error.message :
        (setupStage === "voice_ready" && error?.name === "AbortError"
          ? "voice_ready_timeout" : "setup_or_transport_error");
      guard.stop(reason);
    }
  } finally {
    guard.stop("finished");
    await finalEvent;
    if (workerShutdown) {
      try { workerShutdownEvidence = await workerShutdown; }
      catch { workerShutdownEvidence = { ack: null, timedOut: true, childExited: false }; }
      if (deliveryEvidence) deliveryEvidence.runtimeWorkerShutdown = workerShutdownEvidence;
    }
    process.removeListener("SIGINT", stopBySignal);
    process.removeListener("SIGTERM", stopBySignal);
    consentSignal?.removeEventListener("abort", withdrawConsent);
    client.removeListener("error", onClientError);
    client.removeListener("shardDisconnect", onShardDisconnect);
    client.removeListener("voiceStateUpdate", onVoiceStateUpdate);
  }
  reportTelemetry("probe_finished", {
    reason: guard.reason,
    voiceReady,
    started,
    finalized,
    latestUsageSeconds,
    inputPackets,
    outputChunks,
    inputFramesSent,
    inputAudioBytes,
    maxInputPacketBytes,
    peakQueueBytes,
    outputSignalChunks,
    playbackMilliseconds,
    playbackGateOpen: runtimePlaybackGateOpen,
    playbackGateAwaitingTranscript: runtimePlaybackGateAwaitingTranscript,
    resultAckEndMs: runtimeResultAckEndMs,
    latestOutputTranscriptStartMs,
    latestOutputTranscriptEndMs,
    suppressedOutputChunks,
    runtimeAudioQueue: snapshotRuntimeAudioQueue(),
    providerErrorCode: errorCode,
    providerEventCounts,
    voiceTransport: voiceTransportDebugCounts,
    localErrors,
    deliveryEvidence,
    delegations: deliveryEvidence?.delegations || [],
    runtimeWorkerShutdown: workerShutdownEvidence,
    playbackTrace: playbackTrace.map((event) => ({ ...event })),
    playbackTraceDropped,
  });
  return { reason: guard.reason, voiceReady, started, finalized, latestUsageSeconds, inputPackets, outputChunks, errorCode,
    inputFramesSent, inputAudioBytes, maxInputPacketBytes, peakQueueBytes, outputSignalChunks, playbackMilliseconds,
    playerStates: [...playerStates], localErrors, deliveryEvidence, runtimeWorkerShutdown: workerShutdownEvidence,
    diagnostics: { providerEventCounts: { ...providerEventCounts },
      voiceTransport: { ...voiceTransportDebugCounts }, runtimePlaybackGateOpen,
      runtimePlaybackGateAwaitingTranscript, suppressedOutputChunks,
      resultAckEndMs: runtimeResultAckEndMs, latestOutputTranscriptStartMs, latestOutputTranscriptEndMs,
      runtimeAudioQueue: snapshotRuntimeAudioQueue(),
      playbackTrace: playbackTrace.map((event) => ({ ...event })), playbackTraceDropped } };
}

async function main() {
  let options;
  try { options = parseLiveArgs(process.argv.slice(2)); }
  catch (error) { console.error(`Invalid arguments: ${error.message}`); process.exitCode = 2; return; }
  const discordToken = process.env.DISCORD_BOT_TOKEN, apiKey = process.env.OPENAI_API_KEY;
  if (!discordToken || !apiKey) { console.error("Set DISCORD_BOT_TOKEN and OPENAI_API_KEY in the process environment."); process.exitCode = 2; return; }
  let liveSessionSettings = null;
  try { liveSessionSettings = loadLiveVoiceSettings(options); }
  catch (error) {
    console.error(`Invalid local voice settings: ${error.code || "invalid_voice_profile"}`);
    process.exitCode = 2;
    return;
  }
  const openaiProjectId = process.env.OPENAI_PROJECT_ID?.trim() || null;
  if (liveSessionSettings && (!openaiProjectId || openaiProjectId.length > 256 || /[\r\n]/.test(openaiProjectId))) {
    console.error("Set OPENAI_PROJECT_ID to the project that created the saved voice.");
    process.exitCode = 2;
    return;
  }
  const result = await runLiveProbe(options, discordToken, apiKey, { liveSessionSettings, openaiProjectId });
  const estimatedCents = result.latestUsageSeconds === null ? "unknown" : (result.latestUsageSeconds * 5 / 60).toFixed(3);
  console.log(`Live probe ended: ${result.reason}; voice_ready=${result.voiceReady}; live_started=${result.started}; finalized=${result.finalized}; seconds=${result.latestUsageSeconds ?? "unknown"}; estimated_cents=${estimatedCents}; input_packets=${result.inputPackets}; input_frames_sent=${result.inputFramesSent}; input_audio_bytes=${result.inputAudioBytes}; max_input_packet_bytes=${result.maxInputPacketBytes}; peak_queue_bytes=${result.peakQueueBytes}; output_chunks=${result.outputChunks}; output_signal_chunks=${result.outputSignalChunks}; playback_ms=${result.playbackMilliseconds}; heard_delivery=${result.deliveryEvidence?.heardByParticipant ?? "unknown"}; worker_shutdown=${JSON.stringify(result.runtimeWorkerShutdown)}; player_states=${result.playerStates.join(",")}; provider_error_code=${result.errorCode ?? "none"}; local_errors=${JSON.stringify(result.localErrors)}`);
  const workerDrained = result.runtimeWorkerShutdown === null ||
    (result.runtimeWorkerShutdown?.ack?.bridge_closed === true &&
      result.runtimeWorkerShutdown?.ack?.delegations_drained === true &&
      result.runtimeWorkerShutdown?.timedOut === false &&
      result.runtimeWorkerShutdown?.childExited === true &&
      result.runtimeWorkerShutdown?.childClosed === true);
  if (!result.started || !result.finalized || !workerDrained ||
      !["duration_limit", "operator_cancelled", "consent_withdrawn", "budget_allowance"].includes(result.reason)) {
    process.exitCode = 1;
  }
}

if (require.main === module) main().catch(() => { console.error("Live probe failed."); process.exitCode = 1; });
module.exports = { runLiveProbe };
