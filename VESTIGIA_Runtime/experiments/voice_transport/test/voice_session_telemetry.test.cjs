"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { createVoiceSessionTelemetry } = require("../voice_session_telemetry.cjs");

test("voice telemetry preserves bounded output-buffer diagnostics without retaining content", (t) => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "vestigia-voice-telemetry-"));
  t.after(() => fs.rmSync(root, { recursive: true, force: true }));
  const telemetry = createVoiceSessionTelemetry({ homePath: root });
  assert.equal(telemetry.record("probe_event", {
    probeEvent: "output_buffer_limit",
    bufferStage: "transcript_preroll",
    incomingBytes: 100,
    pendingBytes: 6400,
    pendingChunks: 64,
    maxBytes: 256 * 1024,
    maxChunks: 64,
    transcriptText: "must never be retained",
  }), true);
  telemetry.close();

  const directory = path.join(root, "traces", "voice_session_telemetry");
  const trace = JSON.parse(fs.readFileSync(path.join(directory, fs.readdirSync(directory)[0]), "utf8"));
  assert.deepEqual(trace.details, {
    probeEvent: "output_buffer_limit",
    bufferStage: "transcript_preroll",
    incomingBytes: 100,
    pendingBytes: 6400,
    pendingChunks: 64,
    maxBytes: 256 * 1024,
    maxChunks: 64,
  });
});
