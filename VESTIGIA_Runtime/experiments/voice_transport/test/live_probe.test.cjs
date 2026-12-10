"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { EventEmitter } = require("node:events");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { PassThrough } = require("node:stream");
const { runLiveProbe } = require("../live_probe.cjs");
const { LiveDelegationCoordinator } = require("../delegation.cjs");
const { createRuntimeDelegationFactory } = require("../runtime_delegation.cjs");
const { launchSyntheticWorker } = require("./fixture_worker_launcher.cjs");

const GUILD = "100000000000000001", CHANNEL = "100000000000000002";
const PERSON = "100000000000000003", BOT = "100000000000000004", OTHER = "100000000000000005";
const options = { guild: GUILD, channel: CHANNEL, participant: PERSON, seconds: 0.08, budgetCents: 5 };

function fakeEnvironment({ noFinal = false, intruder = false } = {}) {
  const states = new Map([[PERSON, { id: PERSON, channelId: CHANNEL }]]);
  const record = { messages: [], subscribed: [], logs: [] };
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
  connection.destroy = () => { record.connectionDestroyed = true; };
  connection.subscribe = () => { record.playerSubscribed = true; };
  connection.receiver = { subscribe: (id) => {
    record.subscribed.push(id);
    record.inputStream = new PassThrough({ objectMode: true });
    return record.inputStream;
  } };
  const transport = {
    VoiceConnectionStatus: { Ready: "ready", Disconnected: "disconnected", Destroyed: "destroyed" },
    EndBehaviorType: { Manual: 0 }, StreamType: { Raw: "raw" },
    joinVoiceChannel: () => { states.set(BOT, { id: BOT, channelId: CHANNEL }); return connection; },
    entersState: async () => connection,
    createAudioResource: (output) => { record.output = output; return {}; },
    createAudioPlayer: () => { const p = new EventEmitter(); p.play = () => {}; p.stop = () => { record.playerStopped = true; }; return p; },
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
        setImmediate(() => this.emit("message", Buffer.from(JSON.stringify({
          type: "session.commentary.appended", client_event_id: event.event_id,
        }))));
      }
      if (event.type === "session.close" && !noFinal) setImmediate(() => this.emit("message", Buffer.from(JSON.stringify({ type: "session.closed", usage: { seconds: 1 } }))));
    }
    close() { this.readyState = 3; record.socketClosed = true; this.emit("close"); }
    terminate() { this.readyState = 3; record.socketTerminated = true; this.emit("close"); }
  }
  function log(message) {
    record.logs.push(message);
    setImmediate(() => {
      record.inputStream.write(Buffer.from([1]));
      record.socket.emit("message", Buffer.from(JSON.stringify({ type: "session.output_audio.delta", delta: Buffer.alloc(100, 1).toString("base64") })));
      if (intruder) record.client.emit("voiceStateUpdate", { id: OTHER, channelId: null }, { id: OTHER, channelId: CHANNEL });
    });
  }
  return { record, deps: { Client: FakeClient, OpusScript: FakeDecoder, voice: transport,
    WebSocket: FakeSocket, ChannelType: { GuildVoice: 2 }, log, closeTimeoutMs: 15 } };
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
  const calls = [];
  env.deps.createDelegation = (args) => new LiveDelegationCoordinator({ ...args, settleMs: 1,
    backend: { readOnly: true, persistsTranscripts: false, async run(request) { calls.push(request); return { text: "Fixture result." }; } } });
  env.deps.log = () => setImmediate(() => {
    const emit = (event) => env.record.socket.emit("message", Buffer.from(JSON.stringify(event)));
    emit({ type: "session.input_transcript.delta", event_id: "evt_1", delta: "Find the fixture", start_ms: 10, end_ms: 100 });
    emit({ type: "session.delegation.created", offset_ms: 150, delegation: { id: "del_1", target: "client" } });
    setTimeout(() => {
      emit({ type: "session.output_transcript.delta", event_id: "evt_out_1", delta: "Here is the fixture result.", start_ms: 160, end_ms: 240 });
      emit({ type: "session.output_audio.delta", delta: Buffer.alloc(100, 1).toString("base64") });
    }, 10);
  });
  const result = await runLiveProbe({ ...options, seconds: 0.12 }, "discord-fake", "openai-fake", env.deps);
  assert.equal(result.finalized, true);
  assert.equal(calls.length, 1);
  assert.equal(calls[0].fragments[0].text, "Find the fixture");
  assert.ok(env.record.messages.some((event) => event.type === "session.commentary.append" &&
    event.delegation_id === "del_1" && event.content === "Fixture result."));
  assert.deepEqual(result.deliveryEvidence.commentaryAppends,
    { sentToTransport: 0, providerAccepted: 1, unknownAtClose: 0, sendFailed: 0 });
  assert.equal(result.deliveryEvidence.generatedOutputTranscriptFragments, 1);
  assert.equal(result.deliveryEvidence.generatedOutputTranscriptDelivery, "unknown");
  assert.equal(result.deliveryEvidence.queuedOutputChunks, 1);
  assert.equal(result.deliveryEvidence.heardByParticipant, "unknown");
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

test("the injected seam receives observed membership and can stop the transport on worker failure", async () => {
  const env = fakeEnvironment();
  let observed, closed = false;
  env.deps.createDelegation = (args) => {
    observed = { botId: args.botId, members: args.readMembers(), authorized: args.isAuthorized() };
    return { handle() {}, close() { closed = true; } };
  };
  env.deps.log = () => setImmediate(() => {
    // Simulate an injected bridge reporting worker/IPC failure.
    env.record.failBridge();
  });
  const factory = env.deps.createDelegation;
  env.deps.createDelegation = (args) => { env.record.failBridge = args.onFailure; return factory(args); };
  const result = await runLiveProbe({ ...options, seconds: 1 }, "discord-fake", "openai-fake", env.deps);
  assert.equal(observed.botId, BOT);
  assert.deepEqual(new Set(observed.members), new Set([PERSON, BOT]));
  assert.equal(observed.authorized, true);
  assert.equal(result.reason, "delegation_error");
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

