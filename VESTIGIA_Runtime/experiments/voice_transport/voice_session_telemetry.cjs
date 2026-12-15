"use strict";

const fs = require("node:fs");
const path = require("node:path");
const { randomUUID } = require("node:crypto");

const SCHEMA = "vestigia.voice-session-telemetry.v1";
const FILE_PREFIX = "voice-session-telemetry-";
const MAX_EVENTS = 2048;
const MAX_FILE_BYTES = 2 * 1024 * 1024;
const FINAL_EVENT_RESERVE_BYTES = 32 * 1024;
const COMPACT_TO_EVENTS = 1024;
const COMPACT_TO_FILE_BYTES = 1024 * 1024;
const HEADER_EVENTS = 16;
const MAX_FILES = 32;
const MAX_AGE_MS = 14 * 24 * 60 * 60 * 1000;

const DETAIL_KEYS = new Set([
  "event", "probeEvent", "stage", "reason", "from", "to", "playerState", "code", "name",
  "elapsedMs", "timeoutMs", "runtimeBound", "voiceReady", "started", "finalized", "retentionEnabled",
  "residentRetention", "humanRetention", "requestLimit", "modelCallLimit", "sessionSeconds",
  "approvalPolicy", "latestUsageSeconds", "inputPackets", "outputChunks",
  "inputFramesSent", "inputAudioBytes", "maxInputPacketBytes", "peakQueueBytes", "outputSignalChunks",
  "playbackMilliseconds", "playbackGateOpen", "playbackGateAwaitingTranscript", "suppressedOutputChunks",
  "participantTurnPending", "transcriptReady", "awaitingTranscript", "resultAckEndMs",
  "latestOutputTranscriptStartMs", "latestOutputTranscriptEndMs", "transcriptGateLagMs",
  "inputTranscriptFragments", "clientDelegations",
  "outputTranscriptFragments", "outputAudioDeltas", "thinkingAppendAcks", "commentaryAppendAcks",
  "sessionStarted", "daveSessionInitialized", "daveSessionReinitialized", "daveExternalSenderSet",
  "daveSessionReset", "daveEpochPrepared", "daveTransitionPrepared", "daveTransitionExecuted",
  "daveDecryptFailures", "daveMlsControlErrors", "localErrors", "providerEventCounts", "voiceTransport",
  "delegations", "state", "backendOutcome", "commentaryStatuses", "source", "sentToTransport",
  "providerAccepted", "unknownAtClose", "sendFailed", "commentaryAppends", "bridge_closed",
  "delegations_drained", "ack", "timedOut", "childExited", "childClosed", "workerHello",
  "workerReady", "readyElapsedMs", "workerStage", "workerStages", "workerStageTimings",
  "failureCode", "playerStates", "sessionStopReason", "generatedOutputTranscriptFragments",
  "generatedOutputTranscriptDelivery", "deliveryEvidence", "runtimeWorkerShutdown",
  "outputSignalDeltas", "decodedOutputPcmBytes", "queuedOutputChunks",
  "queuedOutputPcmBytes", "localPlaybackMilliseconds", "localPlaybackDurationObserved",
  "localPlayerStates", "heardByParticipant", "providerErrorCode", "workerLaunches",
  "status", "outcome", "accepted", "requestNumber", "requestOrdinal", "attemptNumber",
  "freshTranscriptFragments", "relevantTranscriptFragments", "resultUsable", "resultBytes",
  "includedTranscriptFragments", "omittedContextFragments", "fragmentLimit", "bufferStage",
  "incomingBytes", "pendingBytes", "pendingChunks", "maxBytes", "maxChunks", "writableLength",
  "writableHighWaterMark", "pcmBytes", "incomingEncodedChars", "maxEncodedChars",
  "runtimeAudioQueue", "totalChunks", "totalBytes", "peakChunks", "peakBytes", "rolledChunks",
  "rolledBytes", "discardedChunks", "discardedBytes", "flushedChunks", "flushedBytes", "backpressureEvents",
  "transcriptWindow", "retainedEvents", "retainedFragments", "retainedTextBytes", "inputTranscriptFragmentsSeen",
  "outputTranscriptFragmentsSeen", "rolledTranscriptEvents", "rolledTranscriptFragments", "rolledTranscriptBytes",
  "overflowedInputTranscriptFragments", "overflowedInputTranscriptBytes",
  "droppedOutputTranscriptFragments", "droppedOutputTranscriptBytes", "pendingInputOverflow",
  "maxTranscriptEvents", "maxTranscriptTextBytes",
  "playbackTrace", "playbackTraceDropped", "droppedEvents", "rolledEvents", "totalEvents",
]);

function safeValue(value, depth = 0, key = null) {
  if (typeof value === "boolean") return value;
  if (typeof value === "number") return Number.isFinite(value) && Math.abs(value) <= Number.MAX_SAFE_INTEGER
    ? value : undefined;
  if (typeof value === "string") {
    if (key === "code" || key === "failureCode") {
      return /^(?:[A-Za-z][A-Za-z0-9_.:-]{0,79}|[0-9]{1,9})$/.test(value) ? value : undefined;
    }
    if (key === "name") return /^[A-Za-z_$][A-Za-z0-9_$.-]{0,59}$/.test(value) ? value : undefined;
    return /^[A-Za-z0-9_.:-]{1,120}$/.test(value) ? value : undefined;
  }
  if (Array.isArray(value)) {
    if (depth >= 4) return undefined;
    return value.slice(0, 96).map((item) => safeValue(item, depth + 1)).filter((item) => item !== undefined);
  }
  if (!value || typeof value !== "object" || depth >= 4) return undefined;
  const safe = {};
  for (const [key, item] of Object.entries(value)) {
    if (!DETAIL_KEYS.has(key)) continue;
    const cleaned = safeValue(item, depth + 1, key);
    if (cleaned !== undefined) safe[key] = cleaned;
  }
  return safe;
}

function pruneTelemetryFiles(directory, now = Date.now()) {
  let entries;
  try { entries = fs.readdirSync(directory); } catch { return; }
  const files = [];
  for (const name of entries) {
    if (!name.startsWith(FILE_PREFIX) || !name.endsWith(".jsonl")) continue;
    const fullPath = path.join(directory, name);
    try {
      const stat = fs.statSync(fullPath);
      if (!stat.isFile()) continue;
      files.push({ fullPath, mtimeMs: stat.mtimeMs });
      if (now - stat.mtimeMs > MAX_AGE_MS) fs.unlinkSync(fullPath);
    } catch {}
  }
  const retained = files.filter((file) => now - file.mtimeMs <= MAX_AGE_MS)
    .sort((a, b) => b.mtimeMs - a.mtimeMs);
  for (const file of retained.slice(MAX_FILES)) {
    try { fs.unlinkSync(file.fullPath); } catch {}
  }
}

function createVoiceSessionTelemetry({ homePath, now = () => new Date() } = {}) {
  const traceId = randomUUID();
  const startedAt = Date.now();
  let filePath = null;
  let eventCount = 0;
  let totalEvents = 0;
  let bytesWritten = 0;
  let droppedEvents = 0;
  let rolledEvents = 0;
  const retainedLines = [];
  let unavailable = false;
  let warned = false;
  let closed = false;

  try {
    if (typeof homePath !== "string" || !path.isAbsolute(homePath)) throw new Error("invalid_home_path");
    const directory = path.join(homePath, "traces", "voice_session_telemetry");
    fs.mkdirSync(directory, { recursive: true });
    pruneTelemetryFiles(directory);
    filePath = path.join(directory, `${FILE_PREFIX}${traceId}.jsonl`);
    const handle = fs.openSync(filePath, "wx", 0o600);
    fs.closeSync(handle);
    pruneTelemetryFiles(directory);
  } catch {
    filePath = null;
    unavailable = true;
  }
  if (unavailable) {
    warned = true;
    try { process.stderr.write("[voice-telemetry] persistence_unavailable\n"); } catch {}
  }

  function compact() {
    if (!filePath || unavailable) return false;
    const previousCount = retainedLines.length;
    const header = retainedLines.slice(0, Math.min(HEADER_EVENTS, retainedLines.length));
    let recent = retainedLines.slice(header.length);
    let retainedBytes = header.reduce((total, line) => total + Buffer.byteLength(line, "utf8"), 0) +
      recent.reduce((total, line) => total + Buffer.byteLength(line, "utf8"), 0);
    while (recent.length > COMPACT_TO_EVENTS || retainedBytes > COMPACT_TO_FILE_BYTES) {
      const removed = recent.shift();
      if (!removed) break;
      retainedBytes -= Buffer.byteLength(removed, "utf8");
    }
    const nextLines = [...header, ...recent];
    const removedCount = previousCount - nextLines.length;
    if (removedCount <= 0) return false;
    rolledEvents += removedCount;
    droppedEvents += removedCount;
    const temporaryPath = `${filePath}.${randomUUID()}.tmp`;
    try {
      fs.writeFileSync(temporaryPath, nextLines.join(""), { encoding: "utf8", mode: 0o600, flag: "wx" });
      fs.renameSync(temporaryPath, filePath);
      retainedLines.splice(0, retainedLines.length, ...nextLines);
      eventCount = retainedLines.length;
      bytesWritten = retainedBytes;
      return true;
    } catch {
      try { fs.unlinkSync(temporaryPath); } catch {}
      unavailable = true;
      if (!warned) {
        warned = true;
        try { process.stderr.write("[voice-telemetry] persistence_unavailable\n"); } catch {}
      }
      return false;
    }
  }

  function record(event, details = {}) {
    if (!filePath || unavailable || closed || typeof event !== "string" ||
        !/^[a-z][a-z0-9_]{0,63}$/.test(event)) return false;
    const finalSummary = event === "probe_finished";
    const sequence = ++totalEvents;
    const timestamp = now();
    const timestampText = timestamp instanceof Date ? timestamp.toISOString() : new Date().toISOString();
    const buildLine = () => `${JSON.stringify({
      schema: SCHEMA,
      traceId,
      sequence,
      timestamp: timestampText,
      elapsedMs: Math.max(0, Date.now() - startedAt),
      event,
      details: safeValue(finalSummary ? { ...details, droppedEvents, rolledEvents, totalEvents } : details) || {},
    })}\n`;
    let line = buildLine();
    let lineBytes = Buffer.byteLength(line, "utf8");
    const byteLimit = finalSummary ? MAX_FILE_BYTES : MAX_FILE_BYTES - FINAL_EVENT_RESERVE_BYTES;
    if (eventCount + 1 > MAX_EVENTS || bytesWritten + lineBytes > byteLimit) {
      compact();
      line = buildLine();
      lineBytes = Buffer.byteLength(line, "utf8");
    }
    if (eventCount + 1 > MAX_EVENTS || bytesWritten + lineBytes > byteLimit) {
      droppedEvents++;
      return false;
    }
    try {
      fs.appendFileSync(filePath, line, { encoding: "utf8", mode: 0o600 });
      retainedLines.push(line);
      bytesWritten += lineBytes;
      eventCount++;
      return true;
    } catch {
      unavailable = true;
      if (!warned) {
        warned = true;
        try { process.stderr.write("[voice-telemetry] persistence_unavailable\n"); } catch {}
      }
      return false;
    }
  }

  return Object.freeze({ traceId, record, close() { closed = true; } });
}

module.exports = { createVoiceSessionTelemetry };
