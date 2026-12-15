"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { EventEmitter } = require("node:events");
const { spawnSync } = require("node:child_process");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { PassThrough } = require("node:stream");
const { runLiveProbe } = require("../live_probe.cjs");
const { LiveDelegationCoordinator } = require("../delegation.cjs");
const { buildLiveVoiceInstructions } = require("../live_policy.cjs");
const { createRuntimeDelegationFactory } = require("../runtime_delegation.cjs");
const { createRuntimeWorkerLauncher } = require("../runtime_worker_launcher.cjs");
const { buildLiveVoiceSessionSettings, profileDigest } = require("../voice_profile.cjs");
const { launchSyntheticWorker } = require("./fixture_worker_launcher.cjs");

const GUILD = "100000000000000001", CHANNEL = "100000000000000002";
const PERSON = "100000000000000003", BOT = "100000000000000004", OTHER = "100000000000000005";
const options = { guild: GUILD, channel: CHANNEL, participant: PERSON, seconds: 0.08, budgetCents: 5 };

function fakeEnvironment({ noFinal = false, intruder = false } = {}) {
  const states = new Map([[PERSON, { id: PERSON, channelId: CHANNEL }]]);
  const record = { messages: [], subscribed: [], logs: [], providerAcks: [], outputStreams: [], audioResources: [] };
  record.states = states;
  const guild = { voiceStates: { cache: states }, channels: { fetch: async () => ({ type: 2 }) }, voiceAdapterCreator: {} };
  class FakeClient extends EventEmitter {
    constructor() { super(); record.client = this; this.user = { id: BOT }; this.guilds = { fetch: async () => guild }; }
    isReady() { return true; }
    async login() { return "fake"; }
    destroy() { record.clientDestroyed = true; }
  }
  class FakeDecoder {
    static Application = { AUDIO: 1 };
    decode() { return Buffer.alloc(3840, 2); }
    delete() { record.decoderDeleted = true; }
  }
  const connection = new EventEmitter();
  record.connection = connection;
  connection.destroy = () => { record.connectionDestroyed = true; };
  connection.subscribe = () => { record.playerSubscribed = true; };
  connection.receiver = { speaking: new EventEmitter(), subscribe: (id) => {
    record.subscribed.push(id);
    record.inputStream = new PassThrough({ objectMode: true });
    return record.inputStream;
  } };
  const transport = {
    VoiceConnectionStatus: { Ready: "ready", Disconnected: "disconnected", Destroyed: "destroyed" },
    EndBehaviorType: { Manual: 0 }, StreamType: { Raw: "raw" },
    joinVoiceChannel: (joinOptions) => {
      record.joinOptions = joinOptions;
      states.set(BOT, { id: BOT, channelId: CHANNEL });
      return connection;
    },
    entersState: async () => connection,
    createAudioResource: (output) => {
      const resource = { playStream: output };
      record.output = output;
      record.outputStreams.push(output);
      record.audioResources.push(resource);
      return resource;
    },
    createAudioPlayer: () => {
      const p = new EventEmitter();
      p.state = { status: "idle" };
      record.player = p;
      p.play = (resource) => {
        const old = p.state;
        p.state = { status: "buffering", resource };
        p.emit("stateChange", old, p.state);
        resource.playStream.once("readable", () => {
          if (p.state.status !== "buffering" || p.state.resource !== resource) return;
          const buffering = p.state;
          p.state = { status: "playing", resource };
          p.emit("stateChange", buffering, p.state);
        });
      };
      p.stop = () => {
        record.playerStopped = true;
        if (p.state.status === "idle") return;
        const old = p.state;
        p.state = { status: "idle" };
        p.emit("stateChange", old, p.state);
      };
      return p;
    },
  };
  record.retirePlayerResource = () => {
    const old = record.player.state;
    if (old.status !== "playing" || !old.resource) throw new Error("fake_player_not_playing");
    record.player.state = { status: "idle" };
    record.player.emit("stateChange", old, record.player.state);
    const error = Object.assign(new Error("fake stream retirement"), { code: "ERR_STREAM_PREMATURE_CLOSE" });
    old.resource.playStream.destroy(error);
  };
  class FakeSocket extends EventEmitter {
    static OPEN = 1;
    constructor(url, args) {
      super(); record.socket = this; record.url = url; record.headers = args.headers;
      this.readyState = 1; this.bufferedAmount = 0;
      setImmediate(() => this.emit("open"));
    }
    send(raw) {
      const event = JSON.parse(raw); record.messages.push(event);
      if (event.type === "session.start") setImmediate(() => this.emit("message", Buffer.from(JSON.stringify({ type: "session.started", session: { id: "session_fake" } }))));
      if (event.type === "session.commentary.append" && record.autoCommentaryAck) {
        if (record.startSpeechOnCommentaryAppend) {
          record.startSpeechOnCommentaryAppend = false;
          record.connection.receiver.speaking.emit("start", PERSON);
          if (record.participantTranscriptOnCommentaryAppend) {
            const transcript = record.participantTranscriptOnCommentaryAppend;
            setImmediate(() => this.emit("message", Buffer.from(JSON.stringify(transcript))));
          }
          setTimeout(() => record.connection.receiver.speaking.emit("end", PERSON),
            record.speechDuringCommentaryMs ?? 20);
        }
        setImmediate(() => {
          if (record.autoTranscriptBeforeCommentaryAck) {
            this.emit("message", Buffer.from(JSON.stringify({ type: "session.output_transcript.delta",
              event_id: "evt_output_before_runtime_ack", delta: "The fixture result.",
              start_ms: record.outputTranscriptStartMs ?? 200, end_ms: 300 })));
          }
          const ack = {
          type: "session.commentary.appended", client_event_id: event.event_id,
          start_ms: 120, end_ms: 150,
          };
          record.providerAcks.push(ack);
          this.emit("message", Buffer.from(JSON.stringify(ack)));
          if (record.autoAudioAfterCommentaryAck) {
            if (!record.autoTranscriptBeforeCommentaryAck) {
              this.emit("message", Buffer.from(JSON.stringify({ type: "session.output_transcript.delta",
                event_id: "evt_output_after_runtime", delta: "The fixture result.",
                start_ms: record.outputTranscriptStartMs ?? 200, end_ms: 300 })));
            }
            const deltaCount = record.outputAudioDeltaCount ?? 1;
            const deltaBytes = record.outputAudioDeltaBytes ?? 100;
            for (let index = 0; index < deltaCount; index++) {
              this.emit("message", Buffer.from(JSON.stringify({ type: "session.output_audio.delta",
                delta: Buffer.alloc(deltaBytes, 1).toString("base64") })));
            }
          }
        });
      }
      if (event.type === "session.thinking.append" && record.autoReplyPrompt &&
          typeof event.content === "string" && event.content.includes("Reply aloud now")) {
        setImmediate(() => {
          const ack = { type: "session.thinking.appended", client_event_id: event.event_id,
            start_ms: 160, end_ms: 180 };
          record.providerAcks.push(ack);
          this.emit("message", Buffer.from(JSON.stringify(ack)));
          this.emit("message", Buffer.from(JSON.stringify({ type: "session.output_audio.delta",
            delta: Buffer.alloc(100, 1).toString("base64") })));
          this.emit("message", Buffer.from(JSON.stringify({ type: "session.output_transcript.delta",
            event_id: "evt_output_after_reply_prompt", delta: "The fixture result.", start_ms: 200, end_ms: 300 })));
          if (record.retireOutputAfterReply) setTimeout(() => {
            record.retirePlayerResource();
            setImmediate(() => this.emit("message", Buffer.from(JSON.stringify({
              type: "session.output_audio.delta", delta: Buffer.alloc(100, 2).toString("base64"),
            }))));
          }, 25);
        });
      }
      if (event.type === "session.close" && !noFinal) setImmediate(() => this.emit("message", Buffer.from(JSON.stringify({ type: "session.closed", usage: { seconds: 1 } }))));
    }
    close() { this.readyState = 3; record.socketClosed = true; this.emit("close"); }
    terminate() { this.readyState = 3; record.socketTerminated = true; this.emit("close"); }
  }
  function log(message) {
    record.logs.push(message);
    setImmediate(() => {
      for (const debugMessage of record.voiceDebugMessages || []) record.connection.emit("debug", debugMessage);
      record.inputStream.write(Buffer.from([1]));
      record.socket.emit("message", Buffer.from(JSON.stringify({ type: "session.output_audio.delta", delta: Buffer.alloc(100, 1).toString("base64") })));
      if (intruder) record.client.emit("voiceStateUpdate", { id: OTHER, channelId: null }, { id: OTHER, channelId: CHANNEL });
    });
  }
  return { record, deps: { Client: FakeClient, OpusScript: FakeDecoder, voice: transport,
    WebSocket: FakeSocket, ChannelType: { GuildVoice: 2 }, log, closeTimeoutMs: 15 } };
}

function disposableRuntimeWorkerFixture() {
  const temporaryRoot = fs.realpathSync(os.tmpdir());
  const root = fs.mkdtempSync(path.join(temporaryRoot, "voice-live-runtime-"));
  const home = path.join(root, "homes", "fixture");
  fs.mkdirSync(path.dirname(home), { recursive: true });
  const envFile = path.join(root, ".env");
  const runtimeSource = path.resolve(__dirname, "..", "..", "..", "src");
  const python = process.env.VOICE_BRIDGE_TEST_PYTHON || "python";
  const pythonProbe = spawnSync(python, ["-c", "import sys; print(sys.executable)"], {
    env: process.env, encoding: "utf8", timeout: 10000,
  });
  assert.equal(pythonProbe.status, 0, "could not resolve the test Python executable");
  const pythonExecutable = pythonProbe.stdout.trim();
  assert.ok(path.isAbsolute(pythonExecutable), "Runtime worker launcher requires an absolute Python executable");
  const initialized = spawnSync(pythonExecutable, ["-c",
    "import sys; sys.path.insert(0, sys.argv[1]); from vestigia.home import initialize_home; " +
    "initialize_home(sys.argv[2], name='Voice Live Fixture', resident_id='fixture-resident', room_id='voice-fixture')",
    runtimeSource, home], { env: process.env, encoding: "utf8", timeout: 15000 });
  assert.equal(initialized.status, 0, `could not initialize the disposable Runtime home: ${initialized.stderr}`);
  fs.writeFileSync(envFile,
    "VESTIGIA_PROVIDER=fake\nVESTIGIA_MODEL_DEFAULT=voice-fixture-model\n" +
    "VESTIGIA_CURATION_ENABLED=false\nVESTIGIA_CONTEXT_MCP_ENABLED=false\n", "utf8");

  const target = {
    runtime_id: "voice-live-fixture",
    home_path: home,
    resident_id: "fixture-resident",
    room_id: "voice-fixture",
  };
  const launchWorker = createRuntimeWorkerLauncher({
    pythonExecutable,
    runtimeTarget: target,
    runtimeRoot: root,
    envFile,
    consent: {
      participation: true,
      external_audio_processing: true,
      backend_inference: true,
      audit_retention: true,
      transcript_retention: false,
      room_history: false,
    },
    limits: {
      duration_seconds: 30,
      max_delegations: 2,
      max_model_calls: 4,
      model_calls_per_delegation: 2,
      allowance_microusd: 5000,
      voice_rate_microusd_per_minute: 1200,
      voice_finalization_reserve_seconds: 10,
      per_model_call_microusd: 1000,
    },
    archiveFiles: [{ source: "snapshot", path: "Shared/unused-fixture.md", sha256: "f".repeat(64) }],
    leaseSeconds: 1,
    reviewTimeoutMs: 4000,
  });
  return { temporaryRoot, root, home, target, launchWorker };
}

test("Runtime worker launcher refuses an env file outside its selected root", (t) => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "voice-worker-boundary-"));
  const home = path.join(root, "home");
  const envFile = path.join(root, ".env");
  fs.mkdirSync(home);
  fs.writeFileSync(envFile, "VESTIGIA_PROVIDER=fake\n", "utf8");
  t.after(() => {
    const resolved = path.resolve(root);
    const boundary = path.resolve(os.tmpdir()) + path.sep;
    assert.ok(resolved.toLowerCase().startsWith(boundary.toLowerCase()));
    assert.ok(path.basename(resolved).startsWith("voice-worker-boundary-"));
    fs.rmSync(resolved, { recursive: true, force: true });
  });

  const options = {
    pythonExecutable: process.execPath,
    runtimeTarget: { runtime_id: "voice-live-fixture", home_path: home,
      resident_id: "fixture-resident", room_id: "voice-fixture" },
    envFile,
    consent: { participation: true, external_audio_processing: true, backend_inference: true,
      audit_retention: true, transcript_retention: false, room_history: false },
    limits: { duration_seconds: 30, max_delegations: 1, max_model_calls: 1,
      model_calls_per_delegation: 1, allowance_microusd: 1000,
      voice_rate_microusd_per_minute: 100, voice_finalization_reserve_seconds: 1,
      per_model_call_microusd: 100 },
    archiveFiles: [{ source: "snapshot", path: "Shared/fixture.md", sha256: "f".repeat(64) }],
  };
  assert.throws(() => createRuntimeWorkerLauncher({ ...options, runtimeRoot: home }),
    /runtime_paths_outside_root/);
  assert.throws(() => createRuntimeWorkerLauncher(options), /runtime_paths_outside_root/);
});

function fixtureLiveVoiceSettings() {
  const profile = {
    schemaVersion: 1,
    profileId: "voice-profile-fixture",
    residentId: "fixture-resident",
    revision: 1,
    displayName: "Fixture Voice",
    voiceDescription: "A synthetic adult voice for integration testing.",
    scriptHint: null,
    auditionPassage: null,
    promptAuthoring: { mode: "written", controls: null },
    authorship: {
      state: "resident_authored",
      authorId: "fixture-resident",
      authoredAt: "2026-12-11T00:00:00Z",
    },
    providerBindings: [],
  };
  const digest = profileDigest(profile);
  profile.providerBindings.push({
    bindingId: "fixture-live-binding",
    provider: "openai",
    apiFamily: "gpt-live",
    sessionModel: "gpt-live-1.1",
    voiceId: "voice_fixture",
    profileRevision: 1,
    profileSha256: digest,
    status: "active",
    boundAt: "2026-12-11T00:00:00Z",
  });
  return buildLiveVoiceSessionSettings(profile, "fixture-live-binding",
    buildLiveVoiceInstructions("Speak warmly and playfully."));
}

test("Live streams only after session.started and closes with confirmed usage", async () => {
  const env = fakeEnvironment();
  const result = await runLiveProbe(options, "discord-fake", "openai-fake", env.deps);
  assert.equal(result.reason, "duration_limit");
  assert.equal(result.started, true);
  assert.equal(result.finalized, true);
  assert.equal(result.latestUsageSeconds, 1);
  assert.equal(result.inputPackets, 1);
  assert.equal(result.outputChunks, 1);
  assert.equal(result.deliveryEvidence.outputAudioDeltas, 1);
  assert.equal(result.deliveryEvidence.queuedOutputChunks, 1);
  assert.equal(result.deliveryEvidence.queuedOutputPcmBytes, result.deliveryEvidence.decodedOutputPcmBytes);
  assert.equal(result.deliveryEvidence.heardByParticipant, "unknown");
  assert.deepEqual(env.record.subscribed, [PERSON]);
  assert.equal(env.record.messages[0].type, "session.start");
  assert.equal(env.record.messages[0].session.store, false);
  assert.ok(env.record.messages.some((event) => event.type === "session.input_audio.append"));
  assert.equal(env.record.messages.at(-1).type, "session.close");
  assert.equal(env.record.socketClosed, true);
  assert.equal(env.record.connectionDestroyed, true);
  assert.equal(env.record.decoderDeleted, true);
  assert.equal(env.record.clientDestroyed, true);
  assert.equal(env.record.joinOptions.debug, true);
});

test("voice debug is reduced to aggregate DAVE counters", async () => {
  const env = fakeEnvironment();
  env.record.voiceDebugMessages = [
    "[DAVE] Session initialized for protocol version 1",
    "[DAVE] Set MLS external sender",
    "[DAVE] Failed to decrypt a packet (25 consecutive fails)",
    "[UDP] Received packet from 203.0.113.4:12345",
  ];

  const result = await runLiveProbe(options, "discord-fake", "openai-fake", env.deps);

  assert.deepEqual(result.diagnostics.voiceTransport, {
    daveSessionInitialized: 1,
    daveSessionReinitialized: 0,
    daveExternalSenderSet: 1,
    daveSessionReset: 0,
    daveEpochPrepared: 0,
    daveTransitionPrepared: 0,
    daveTransitionExecuted: 0,
    daveDecryptFailures: 1,
    daveMlsControlErrors: 0,
  });
  assert.equal(JSON.stringify(result).includes("25 consecutive fails"), false);
  assert.equal(JSON.stringify(result).includes("203.0.113.4"), false);
});

test("setup failures expose only a bounded stage, error name, and safe code", async () => {
  const env = fakeEnvironment();
  const FakeClient = env.deps.Client;
  env.deps.Client = class extends FakeClient {
    constructor(args) {
      super(args);
      this.guilds.fetch = async () => {
        const error = new Error("private transport details are not logged");
        error.code = "ECONNRESET";
        throw error;
      };
    }
  };

  const result = await runLiveProbe(options, "discord-fake", "openai-fake", env.deps);

  assert.equal(result.reason, "setup_or_transport_error");
  assert.equal(result.started, false);
  assert.deepEqual(result.localErrors, [{ stage: "guild_fetch", name: "Error", code: "ECONNRESET" }]);
  assert.equal(JSON.stringify(result.localErrors).includes("private transport details"), false);
  assert.equal(env.record.socket, undefined);
  assert.equal(env.record.clientDestroyed, true);
});

test("a new entrant stops audio and requests provider close", async () => {
  const env = fakeEnvironment({ intruder: true });
  const result = await runLiveProbe(options, "discord-fake", "openai-fake", env.deps);
  assert.equal(result.reason, "membership_changed");
  assert.equal(result.finalized, true);
  assert.equal(env.record.inputStream.destroyed, true);
  assert.equal(env.record.playerStopped, true);
  assert.equal(env.record.connectionDestroyed, true);
  assert.equal(env.record.messages.at(-1).type, "session.close");
});

test("observed audience changes stop output before the next audio chunk is queued", async () => {
  const env = fakeEnvironment();
  env.deps.log = () => setImmediate(() => {
    env.record.states.set(OTHER, { id: OTHER, channelId: CHANNEL });
    env.record.socket.emit("message", Buffer.from(JSON.stringify({
      type: "session.output_audio.delta", delta: Buffer.alloc(100, 1).toString("base64"),
    })));
  });
  const result = await runLiveProbe({ ...options, seconds: 1 }, "discord-fake", "openai-fake", env.deps);
  assert.equal(result.reason, "membership_changed");
  assert.equal(result.outputChunks, 0);
  assert.equal(result.deliveryEvidence.queuedOutputChunks, 0);
  assert.equal(result.deliveryEvidence.heardByParticipant, "unknown");
  assert.equal(env.record.connectionDestroyed, true);
});

test("missing provider finalization is reported as unconfirmed", async () => {
  const env = fakeEnvironment({ noFinal: true });
  const result = await runLiveProbe(options, "discord-fake", "openai-fake", env.deps);
  assert.equal(result.reason, "duration_limit");
  assert.equal(result.finalized, false);
  assert.equal(env.record.socketTerminated, true);
});

test("an explicitly injected coordinator receives Live events and returns a fixture result", async () => {
  const env = fakeEnvironment();
  env.record.autoCommentaryAck = true;
  env.deps.liveSessionSettings = fixtureLiveVoiceSettings();
  const calls = [];
  env.deps.createDelegation = (args) => new LiveDelegationCoordinator({ ...args, settleMs: 1,
    backend: { readOnly: true, persistsTranscripts: false, async run(request) { calls.push(request); return { text: "Fixture result." }; } } });
  env.deps.log = () => setImmediate(() => {
    const emit = (event) => env.record.socket.emit("message", Buffer.from(JSON.stringify(event)));
    emit({ type: "session.input_transcript.delta", event_id: "evt_1", delta: "Find the fixture", start_ms: 10, end_ms: 100 });
    emit({ type: "session.delegation.created", offset_ms: 150, delegation: { id: "del_1", target: "client" } });
    emit({ type: "session.output_transcript.delta", event_id: "evt_unrelated_output",
      delta: "I am here.", start_ms: 20, end_ms: 60 });
    emit({ type: "session.output_audio.delta", delta: Buffer.alloc(100, 1).toString("base64") });
    const outputAfterRuntimeResult = setInterval(() => {
      const commentary = env.record.messages.find((event) => event.type === "session.commentary.append");
      if (!commentary || !env.record.providerAcks.some((event) => event.client_event_id === commentary.event_id)) return;
      clearInterval(outputAfterRuntimeResult);
      emit({ type: "session.output_transcript.delta", event_id: "evt_out_1", delta: "Here is the fixture result.", start_ms: 160, end_ms: 240 });
      emit({ type: "session.output_audio.delta", delta: Buffer.alloc(100, 1).toString("base64") });
    }, 1);
    outputAfterRuntimeResult.unref?.();
  });
  const result = await runLiveProbe({ ...options, seconds: 0.12 }, "discord-fake", "openai-fake", env.deps);
  assert.equal(result.finalized, true);
  assert.equal(calls.length, 1);
  assert.equal(calls[0].fragments[0].text, "Find the fixture");
  const quietProgress = env.record.messages.find((event) => event.type === "session.thinking.append" &&
    event.delegation_id === "del_1");
  const commentary = env.record.messages.find((event) => event.type === "session.commentary.append" &&
    event.delegation_id === "del_1");
  assert.ok(quietProgress);
  assert.equal(quietProgress.content, "");
  assert.ok(env.record.messages.indexOf(quietProgress) < env.record.messages.indexOf(commentary));
  assert.equal(commentary.content, "Fixture result.");
  assert.deepEqual(result.deliveryEvidence.commentaryAppends,
    { sentToTransport: 0, providerAccepted: 1, unknownAtClose: 0, sendFailed: 0 });
  assert.equal(result.deliveryEvidence.generatedOutputTranscriptFragments, 2);
  assert.equal(result.deliveryEvidence.generatedOutputTranscriptDelivery, "unknown");
  assert.equal(result.deliveryEvidence.queuedOutputChunks, 1);
  assert.equal(result.diagnostics.providerEventCounts.clientDelegations, 1);
  assert.equal(result.diagnostics.providerEventCounts.outputAudioDeltas, 2);
  assert.equal(result.diagnostics.suppressedOutputChunks, 1);
  assert.equal(result.diagnostics.runtimePlaybackGateOpen, true);
  const runtimeAck = result.diagnostics.playbackTrace.find((event) => event.event === "runtime_result_context_ack");
  assert.ok(runtimeAck);
  assert.equal(runtimeAck.participantTurnPending, false);
  assert.equal(runtimeAck.transcriptReady, false);
  assert.equal(runtimeAck.awaitingTranscript, true);
  assert.equal(runtimeAck.resultAckEndMs, 150);
  assert.equal(runtimeAck.latestOutputTranscriptStartMs, 20);
  assert.equal(result.deliveryEvidence.heardByParticipant, "unknown");
  const startEvent = env.record.messages.find((event) => event.type === "session.start");
  assert.match(startEvent.session.instructions, /For every participant turn/);
  assert.match(startEvent.session.instructions, /Speak warmly and playfully\./);
  assert.equal(startEvent.session.delegation.acknowledgement_delay_ms, 800);
});

test("transcript-gated preroll rolls older chunks and records bounded queue telemetry", async () => {
  const env = fakeEnvironment();
  env.record.autoCommentaryAck = true;
  env.record.autoTranscriptBeforeCommentaryAck = true;
  env.record.outputTranscriptStartMs = 140; // The commentary acknowledgement ends at 150 ms.
  env.record.autoAudioAfterCommentaryAck = true;
  env.record.outputAudioDeltaCount = 16_385;
  env.deps.liveSessionSettings = fixtureLiveVoiceSettings();
  env.deps.createDelegation = (args) => new LiveDelegationCoordinator({ ...args, settleMs: 1,
    backend: { readOnly: true, persistsTranscripts: false, async run() { return { text: "Fixture result." }; } } });
  env.deps.log = () => setImmediate(() => {
    const emit = (event) => env.record.socket.emit("message", Buffer.from(JSON.stringify(event)));
    emit({ type: "session.input_transcript.delta", event_id: "evt_preroll_input",
      delta: "Find the fixture", start_ms: 10, end_ms: 100 });
    emit({ type: "session.delegation.created", offset_ms: 120,
      delegation: { id: "del_preroll", target: "client" } });
  });

  const result = await runLiveProbe({ ...options, seconds: 1 }, "discord-fake", "openai-fake", env.deps);
  assert.equal(result.reason, "duration_limit");
  assert.equal(result.outputChunks, 0);
  const rolled = result.diagnostics.playbackTrace.find((event) => event.event === "runtime_audio_queue_rolled");
  assert.deepEqual({ stage: rolled.bufferStage, rolledChunks: rolled.rolledChunks,
    rolledBytes: rolled.rolledBytes, pendingChunks: rolled.pendingChunks,
    pendingBytes: rolled.pendingBytes, maxChunks: rolled.maxChunks, maxBytes: rolled.maxBytes }, {
    stage: "transcript_preroll", rolledChunks: 1, rolledBytes: 100,
    pendingChunks: 16_384, pendingBytes: 16_384 * 100,
    maxChunks: 16_384, maxBytes: 64 * 1024 * 1024,
  });
  assert.deepEqual({ totalChunks: result.diagnostics.runtimeAudioQueue.totalChunks,
    rolledChunks: result.diagnostics.runtimeAudioQueue.rolledChunks,
    discardedChunks: result.diagnostics.runtimeAudioQueue.discardedChunks,
    pendingChunks: result.diagnostics.runtimeAudioQueue.pendingChunks }, {
    totalChunks: 16_385, rolledChunks: 1, discardedChunks: 16_384, pendingChunks: 0,
  });
});

test("a participant speech-end boundary triggers one app-owned Runtime turn", async () => {
  const env = fakeEnvironment();
  env.record.autoCommentaryAck = true;
  env.record.autoReplyPrompt = true;
  env.record.retireOutputAfterReply = true;
  env.deps.participantTurnSettleMs = 100;
  const calls = [];
  env.deps.createDelegation = (args) => new LiveDelegationCoordinator({ ...args, settleMs: 1,
    backend: { readOnly: true, persistsTranscripts: false, async run(request) {
      calls.push(request);
      return { text: "Fixture result." };
    } } });
  env.deps.log = () => setImmediate(() => {
    const emit = (event) => env.record.socket.emit("message", Buffer.from(JSON.stringify(event)));
    env.record.connection.receiver.speaking.emit("start", PERSON);
    env.record.quietContextBeforeTranscript = env.record.messages.find((event) =>
      event.type === "session.thinking.append" && event.event_id.startsWith("voice_turn_quiet_"));
    emit({ type: "session.input_transcript.delta", event_id: "evt_app_user",
      delta: "Well, this is new.", start_ms: 10, end_ms: 100 });
    env.record.connection.receiver.speaking.emit("end", PERSON);
    emit({ type: "session.output_audio.delta", delta: Buffer.alloc(100, 1).toString("base64") });
  });
  const result = await runLiveProbe({ ...options, seconds: 0.45 }, "discord-fake", "openai-fake", env.deps);
  assert.equal(calls.length, 1);
  assert.match(calls[0].delegationId, /^app_/);
  assert.equal(calls[0].freshInputSequences.length, 1);
  const commentary = env.record.messages.find((event) => event.type === "session.commentary.append");
  const quietContext = env.record.messages.find((event) => event.type === "session.thinking.append" &&
    event.event_id.startsWith("voice_turn_quiet_"));
  const replyPrompt = env.record.messages.find((event) => event.type === "session.thinking.append" &&
    event.event_id.startsWith("voice_reply_prompt_"));
  assert.ok(quietContext);
  assert.equal(env.record.quietContextBeforeTranscript.event_id, quietContext.event_id);
  assert.equal(quietContext.delegation_id, null);
  assert.equal(quietContext.content, "");
  assert.equal(commentary.delegation_id, null);
  assert.equal(commentary.content, "Fixture result.");
  assert.ok(replyPrompt);
  assert.equal(replyPrompt.delegation_id, null);
  assert.match(replyPrompt.content, /Reply aloud now/);
  assert.ok(env.record.messages.indexOf(replyPrompt) > env.record.messages.indexOf(commentary));
  assert.ok(result.diagnostics.playbackTrace.some((event) =>
    event.event === "runtime_audio_buffered_until_transcript"));
  assert.ok(result.diagnostics.playbackTrace.some((event) =>
    event.event === "runtime_output_transcript_authorized"));
  assert.ok(result.diagnostics.playbackTrace.some((event) =>
    event.event === "audio_resource_retired_by_player"));
  assert.ok(result.diagnostics.playbackTrace.some((event) =>
    event.event === "audio_resource_retired_cleanly"));
  assert.ok(result.diagnostics.playbackTrace.some((event) =>
    event.event === "audio_resource_restarted"));
  assert.equal(env.record.outputStreams.length, 2);
  assert.equal(result.reason, "duration_limit");
  assert.deepEqual(result.localErrors, []);
  assert.equal(result.diagnostics.providerEventCounts.clientDelegations, 0);
  assert.equal(result.diagnostics.runtimePlaybackGateOpen, true);
  assert.equal(result.diagnostics.suppressedOutputChunks, 1);
  assert.equal(result.deliveryEvidence.queuedOutputChunks, 2);
  assert.deepEqual(result.deliveryEvidence.commentaryAppends,
    { sentToTransport: 0, providerAccepted: 1, unknownAtClose: 0, sendFailed: 0 });
  assert.equal(result.diagnostics.runtimePlaybackGateAwaitingTranscript, false);
});

test("a fresh participant turn replaces an unspoken app-owned Runtime reply", async () => {
  const env = fakeEnvironment();
  env.record.autoCommentaryAck = true;
  env.record.autoReplyPrompt = true;
  env.record.startSpeechOnCommentaryAppend = true;
  env.record.speechDuringCommentaryMs = 20;
  env.record.participantTranscriptOnCommentaryAppend = { type: "session.input_transcript.delta",
    event_id: "evt_fresh_participant_turn", delta: "Ask about the next turn.", start_ms: 160, end_ms: 220 };
  env.deps.participantTurnSettleMs = 100;
  const calls = [];
  env.deps.createDelegation = (args) => new LiveDelegationCoordinator({ ...args, settleMs: 1,
    backend: { readOnly: true, persistsTranscripts: false, async run(request) {
      calls.push(request);
      return { text: "Fixture result." };
    } } });
  env.deps.log = () => setImmediate(() => {
    const emit = (event) => env.record.socket.emit("message", Buffer.from(JSON.stringify(event)));
    env.record.connection.receiver.speaking.emit("start", PERSON);
    emit({ type: "session.input_transcript.delta", event_id: "evt_deferred_user",
      delta: "Check the fixture.", start_ms: 10, end_ms: 100 });
    env.record.connection.receiver.speaking.emit("end", PERSON);
  });

  const result = await runLiveProbe({ ...options, seconds: 0.6 }, "discord-fake", "openai-fake", env.deps);
  const trace = result.diagnostics.playbackTrace;
  const deferred = trace.find((event) => event.event === "runtime_reply_deferred_until_participant_quiet");
  const abandoned = trace.find((event) => event.event === "runtime_reply_abandoned_after_participant");
  const settled = trace.find((event) => event.event === "participant_speech_settled");
  assert.equal(calls.length, 2, "the fresh participant turn must reach Runtime");
  assert.ok(deferred);
  assert.equal(deferred.participantTurnPending, true);
  assert.ok(settled);
  assert.ok(abandoned);
  assert.ok(trace.indexOf(abandoned) > trace.indexOf(deferred));
  assert.ok(calls[1].fragments.some((fragment) => fragment.kind === "participant_transcript" &&
    fragment.text === "Ask about the next turn."));
  assert.equal(env.record.messages.filter((event) => event.type === "session.thinking.append" &&
    event.event_id.startsWith("voice_reply_prompt_")).length, 1);
  assert.ok(trace.some((event) => event.event === "runtime_output_transcript_authorized"));
  assert.equal(result.diagnostics.runtimePlaybackGateOpen, true);
  assert.equal(result.reason, "duration_limit");
});

test("consent withdrawal stops Live and waits for Runtime worker drain", async () => {
  const env = fakeEnvironment();
  const consent = new AbortController();
  let signalShutdownStarted, resolveWorkerShutdown;
  const shutdownStarted = new Promise((resolve) => { signalShutdownStarted = resolve; });
  const workerShutdown = new Promise((resolve) => { resolveWorkerShutdown = resolve; });
  env.deps.createDelegation = (args) => new LiveDelegationCoordinator({ ...args, settleMs: 1,
    backend: {
      readOnly: true,
      persistsTranscripts: false,
      async run() { return { text: "Unused fixture result." }; },
      close() { signalShutdownStarted(); return workerShutdown; },
    },
  });
  env.deps.log = () => setImmediate(() => consent.abort());
  env.deps.consentSignal = consent.signal;
  let finished = false;
  const running = runLiveProbe({ ...options, seconds: 1 }, "discord-fake", "openai-fake", env.deps)
    .finally(() => { finished = true; });

  await shutdownStarted;
  await new Promise((resolve) => setTimeout(resolve, 25));
  assert.equal(finished, false, "Live returned before the Runtime worker drain completed");
  resolveWorkerShutdown({
    ack: { bridge_closed: true, delegations_drained: true },
    timedOut: false,
    childExited: true,
    childClosed: true,
  });
  const result = await running;

  assert.equal(result.reason, "consent_withdrawn");
  assert.equal(result.started, true);
  assert.equal(result.finalized, true);
  assert.deepEqual(result.runtimeWorkerShutdown, {
    ack: { bridge_closed: true, delegations_drained: true },
    timedOut: false,
    childExited: true,
    childClosed: true,
  });
  assert.deepEqual(result.deliveryEvidence.runtimeWorkerShutdown, result.runtimeWorkerShutdown);
  assert.equal(env.record.messages.at(-1).type, "session.close");
  assert.equal(env.record.connectionDestroyed, true);
});

test("the injected seam classifies a Runtime budget stop separately from transport failure", async () => {
  const env = fakeEnvironment();
  let observed, closed = false;
  env.deps.createDelegation = (args) => {
    observed = { botId: args.botId, members: args.readMembers(), authorized: args.isAuthorized() };
    return { handle() {}, close() { closed = true; } };
  };
  env.deps.log = () => setImmediate(() => {
    // Simulate the worker reaching its one-request session budget.
    env.record.failBridge("worker_stop:budget_limit");
  });
  const factory = env.deps.createDelegation;
  env.deps.createDelegation = (args) => {
    env.record.failBridge = args.onFailure;
    return factory(args);
  };
  const result = await runLiveProbe({ ...options, seconds: 1 }, "discord-fake", "openai-fake", env.deps);
  assert.equal(observed.botId, BOT);
  assert.deepEqual(new Set(observed.members), new Set([PERSON, BOT]));
  assert.equal(observed.authorized, true);
  assert.equal(result.reason, "runtime_budget_limit");
  assert.equal(closed, true);
  assert.equal(env.record.connectionDestroyed, true);
});

test("an entrant stops an injected pending backend before a stale cache can relay its result", async () => {
  const env = fakeEnvironment();
  let resolveBackend, signal, closed = false, enter;
  const entered = new Promise((resolve) => { enter = resolve; });
  env.deps.createDelegation = (args) => new LiveDelegationCoordinator({ ...args, settleMs: 1,
    backend: { readOnly: true, persistsTranscripts: false,
      run(_request, abortSignal) {
        signal = abortSignal;
        enter();
        return new Promise((resolve) => { resolveBackend = resolve; });
      },
      close() { closed = true; },
    } });
  env.deps.log = () => setImmediate(() => {
    const emit = (event) => env.record.socket.emit("message", Buffer.from(JSON.stringify(event)));
    emit({ type: "session.input_transcript.delta", event_id: "evt_1", delta: "Find the fixture", start_ms: 10, end_ms: 100 });
    emit({ type: "session.delegation.created", offset_ms: 150, delegation: { id: "del_1", target: "client" } });
  });
  const running = runLiveProbe({ ...options, seconds: 2 }, "discord-fake", "openai-fake", env.deps);
  await Promise.race([entered, new Promise((_, reject) => setTimeout(() => reject(new Error("backend was not called")), 1000))]);
  // The event arrives before the fixture cache is updated.
  env.record.client.emit("voiceStateUpdate", { id: OTHER, channelId: null }, { id: OTHER, channelId: CHANNEL });
  resolveBackend({ text: "Do not relay." });
  const result = await running;
  assert.equal(result.reason, "membership_changed");
  assert.equal(signal.aborted, true);
  assert.equal(closed, true);
  assert.equal(env.record.messages.some((event) => event.type === "session.commentary.append"), false);
});

test("Runtime delegation factory refuses an unobserved audience before launching a worker", () => {
  let launches = 0;
  const createDelegation = createRuntimeDelegationFactory({ launchWorker() { launches += 1; } });
  assert.throws(() => createDelegation({
    sessionId: "session_fixture",
    guildId: GUILD,
    channelId: CHANNEL,
    participantId: PERSON,
    botId: BOT,
    send() {},
    isAuthorized: () => true,
    readMembers: () => [PERSON, BOT, OTHER],
    onFailure() {},
  }), /runtime_delegation_session_not_private/);
  assert.equal(launches, 0);
});

test("Live delegation crosses RuntimeChannel into a disposable Runtime and returns its reply", async (t) => {
  const env = fakeEnvironment();
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "voice-bridge-fixture-"));
  let child;
  t.after(async () => {
    if (child && child.exitCode === null && child.signalCode === null) {
      child.kill();
      await Promise.race([
        new Promise((resolve) => child.once("exit", resolve)),
        new Promise((resolve) => setTimeout(resolve, 2000)),
      ]);
    }
    const resolved = path.resolve(root);
    const boundary = path.resolve(os.tmpdir()) + path.sep;
    assert.ok(resolved.toLowerCase().startsWith(boundary.toLowerCase()));
    assert.ok(path.basename(resolved).startsWith("voice-bridge-fixture-"));
    fs.rmSync(resolved, { recursive: true, force: true });
  });

  env.deps.createDelegation = createRuntimeDelegationFactory({
    settleMs: 1,
    channelOptions: { startupMs: 12000, requestMs: 10000 },
    reviewRequest: async (preview) => preview?.scope?.provider === "openai_live" &&
      preview.scope.resident_id === "fixture-resident" && preview.scope.room_id === "voice-fixture",
    launchWorker: ({ identity }) => {
      child = launchSyntheticWorker({
        root,
        identity,
        pythonPath: process.env.VOICE_BRIDGE_TEST_PYTHON || "python",
      });
      return child;
    },
  });
  env.deps.log = () => setImmediate(() => {
    const emit = (event) => env.record.socket.emit("message", Buffer.from(JSON.stringify(event)));
    emit({ type: "session.input_transcript.delta", event_id: "evt_runtime_1",
      delta: "Find the lantern", start_ms: 10, end_ms: 100 });
    emit({ type: "session.delegation.created", offset_ms: 150,
      delegation: { id: "del_runtime_1", target: "client" } });
  });

  const running = runLiveProbe({ ...options, seconds: 10 }, "discord-fake", "openai-fake", env.deps);
  const deadline = Date.now() + 12000;
  while (!env.record.messages.some((event) => event.type === "session.commentary.append")) {
    if (Date.now() >= deadline) throw new Error("Runtime reply did not return to the Live session");
    await new Promise((resolve) => setTimeout(resolve, 20));
  }
  const commentary = env.record.messages.find((event) => event.type === "session.commentary.append");
  const quietProgress = env.record.messages.find((event) => event.type === "session.thinking.append" &&
    event.delegation_id === "del_runtime_1");
  assert.ok(quietProgress, "Live should suppress its automatic acknowledgment before Runtime replies");
  assert.equal(quietProgress.content, "");
  assert.ok(env.record.messages.indexOf(quietProgress) < env.record.messages.indexOf(commentary));
  assert.equal(commentary.delegation_id, "del_runtime_1");
  assert.equal(commentary.content, "The synthetic lantern is blue.");

  env.record.client.emit("voiceStateUpdate", { id: PERSON, channelId: CHANNEL },
    { id: PERSON, channelId: null });
  const result = await running;
  assert.equal(result.reason, "membership_changed");
  assert.equal(result.finalized, true);
  const exitDeadline = Date.now() + 3000;
  while (child.exitCode === null && child.signalCode === null && Date.now() < exitDeadline) {
    await new Promise((resolve) => setTimeout(resolve, 20));
  }
  assert.ok(child.exitCode !== null || child.signalCode !== null, "synthetic Runtime worker did not stop");
});

test("Live carries a saved-voice binding through the production Runtime worker and drains on consent withdrawal", async (t) => {
  const env = fakeEnvironment();
  const fixture = disposableRuntimeWorkerFixture();
  const consent = new AbortController();
  let child, coordinator, workerFailed = false, sentInput = false;
  const reviewed = [];
  const expectedIdentity = {
    sessionId: "session_fake",
    guildId: GUILD,
    channelId: CHANNEL,
    participantId: PERSON,
    botId: BOT,
  };
  t.after(async () => {
    if (coordinator) {
      coordinator.close("test_cleanup");
      try { await coordinator.backend?.close(); } catch {}
    }
    if (child && child.exitCode === null && child.signalCode === null) {
      child.kill();
      await Promise.race([
        new Promise((resolve) => child.once("close", resolve)),
        new Promise((resolve) => setTimeout(resolve, 3000)),
      ]);
    }
    const resolved = path.resolve(fixture.root);
    const boundary = path.resolve(fixture.temporaryRoot) + path.sep;
    assert.ok(resolved.toLowerCase().startsWith(boundary.toLowerCase()));
    assert.ok(path.basename(resolved).startsWith("voice-live-runtime-"));
    fs.rmSync(resolved, { recursive: true, force: true });
  });

  const createDelegation = createRuntimeDelegationFactory({
    launchWorker(args) { child = fixture.launchWorker(args); return child; },
    reviewRequest(preview, context) {
      reviewed.push({ preview, identity: context.identity });
      return preview?.scope?.provider === "openai_live" &&
        preview.scope.resident_id === fixture.target.resident_id &&
        preview.scope.room_id === fixture.target.room_id &&
        preview.messages.some((message) => message.content.includes("Find the lantern"));
    },
    settleMs: 1,
    channelOptions: { startupMs: 12000, requestMs: 10000 },
  });
  env.deps.createDelegation = (args) => {
    coordinator = createDelegation({
      ...args,
      onFailure() { workerFailed = true; args.onFailure(); },
    });
    return coordinator;
  };
  env.deps.liveSessionSettings = fixtureLiveVoiceSettings();
  env.deps.openaiProjectId = "project_fixture";
  env.deps.consentSignal = consent.signal;
  env.record.autoCommentaryAck = true;
  env.deps.log = (message) => {
    env.record.logs.push(message);
    if (sentInput) return;
    sentInput = true;
    setImmediate(() => {
      const emit = (event) => env.record.socket.emit("message", Buffer.from(JSON.stringify(event)));
      emit({ type: "session.output_audio.delta", delta: Buffer.alloc(100, 1).toString("base64") });
      env.record.preRuntimeOutputBufferedBytes = env.record.output.writableLength;
      env.record.inputStream.write(Buffer.from([1]));
      emit({ type: "session.input_transcript.delta", event_id: "live-runtime-input",
        delta: "Find the lantern", start_ms: 10, end_ms: 100 });
      emit({ type: "session.delegation.created", offset_ms: 110,
        delegation: { id: "live-runtime-delegation", target: "client" } });
    });
  };

  const running = runLiveProbe({ ...options, seconds: 30 }, "discord-fake", "openai-fake", env.deps);
  const replyDeadline = Date.now() + 15000;
  let commentary;
  while (!commentary) {
    commentary = env.record.messages.find((event) => event.type === "session.commentary.append");
    if (commentary) break;
    if (workerFailed) throw new Error("production Runtime worker failed before replying");
    if (Date.now() >= replyDeadline) throw new Error("production Runtime worker reply did not reach Live");
    await new Promise((resolve) => setTimeout(resolve, 20));
  }
  assert.equal(commentary.delegation_id, "live-runtime-delegation");
  assert.match(commentary.content, /^\[fake-provider\] Received:/);
  assert.match(commentary.content, /Find the lantern/);
  const startEvent = env.record.messages.find((event) => event.type === "session.start");
  assert.equal(startEvent.session.model, "gpt-live-1.1");
  assert.equal(startEvent.session.delegation.acknowledgement_delay_ms, 800);
  assert.equal(startEvent.session.audio.output.voice.id, "voice_fixture");
  assert.equal(env.record.headers["OpenAI-Project"], "project_fixture");
  assert.equal(reviewed.length, 1);
  assert.equal(reviewed[0].preview.delegation_id, "live-runtime-delegation");
  assert.equal(reviewed[0].preview.scope.resident_id, fixture.target.resident_id);
  assert.equal(reviewed[0].preview.scope.room_id, fixture.target.room_id);
  assert.equal(reviewed[0].preview.messages.some((message) => message.content.includes("Find the lantern")), true);
  assert.deepEqual(reviewed[0].identity, expectedIdentity);

  await new Promise((resolve) => setImmediate(resolve));
  const ackDeadline = Date.now() + 1000;
  while (!env.record.providerAcks.some((ack) => ack.client_event_id === commentary.event_id) && Date.now() < ackDeadline) {
    await new Promise((resolve) => setTimeout(resolve, 5));
  }
  assert.ok(env.record.providerAcks.some((ack) => ack.client_event_id === commentary.event_id));
  env.record.socket.emit("message", Buffer.from(JSON.stringify({
    type: "session.output_transcript.delta", event_id: "runtime_answer_text",
    delta: "The Runtime result is ready.", start_ms: 200, end_ms: 300,
  })));
  env.record.socket.emit("message", Buffer.from(JSON.stringify({
    type: "session.output_audio.delta",
    delta: Buffer.alloc(100, 1).toString("base64"),
  })));
  await new Promise((resolve) => setTimeout(resolve, 20));
  consent.abort();
  const result = await running;

  assert.equal(workerFailed, false);
  assert.equal(result.reason, "consent_withdrawn");
  assert.equal(result.started, true);
  assert.equal(result.finalized, true);
  assert.equal(result.outputChunks, 1);
  assert.equal(result.deliveryEvidence.heardByParticipant, "unknown");
  assert.equal(env.record.preRuntimeOutputBufferedBytes, 0);
  assert.equal(result.diagnostics.providerEventCounts.inputTranscriptFragments, 1);
  assert.equal(result.diagnostics.providerEventCounts.clientDelegations, 1);
  assert.equal(result.diagnostics.providerEventCounts.outputAudioDeltas, 2);
  assert.equal(result.diagnostics.runtimePlaybackGateOpen, true);
  assert.equal(result.diagnostics.runtimePlaybackGateAwaitingTranscript, false);
  assert.equal(result.diagnostics.suppressedOutputChunks, 1);
  assert.equal(result.diagnostics.playbackTrace.some((event) => event.event === "runtime_result_context_ack"), true);
  assert.equal(result.diagnostics.playbackTrace.some((event) => event.event === "player_state"), true);
  assert.equal(JSON.stringify(result.diagnostics).includes("Find the lantern"), false);
  assert.deepEqual(result.runtimeWorkerShutdown.ack, {
    bridge_closed: true,
    delegations_drained: true,
  });
  assert.equal(result.runtimeWorkerShutdown.timedOut, false);
  assert.equal(result.runtimeWorkerShutdown.childExited, true);
  assert.equal(result.runtimeWorkerShutdown.childClosed, true);
  assert.deepEqual(result.deliveryEvidence.runtimeWorkerShutdown, result.runtimeWorkerShutdown);
  assert.equal(env.record.messages.at(-1).type, "session.close");
  assert.equal(env.record.connectionDestroyed, true);
  assert.equal(child.exitCode, 0);
});
