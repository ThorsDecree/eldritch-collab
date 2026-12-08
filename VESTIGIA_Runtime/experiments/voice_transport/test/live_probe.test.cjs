"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { EventEmitter } = require("node:events");
const { PassThrough } = require("node:stream");
const { runLiveProbe } = require("../live_probe.cjs");
const { LiveDelegationCoordinator } = require("../delegation.cjs");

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
  const calls = [];
  env.deps.createDelegation = (args) => new LiveDelegationCoordinator({ ...args, settleMs: 1,
    backend: { readOnly: true, persistsTranscripts: false, async run(request) { calls.push(request); return { text: "Fixture result." }; } } });
  env.deps.log = () => setImmediate(() => {
    const emit = (event) => env.record.socket.emit("message", Buffer.from(JSON.stringify(event)));
    emit({ type: "session.input_transcript.delta", event_id: "evt_1", delta: "Find the fixture", start_ms: 10, end_ms: 100 });
    emit({ type: "session.delegation.created", offset_ms: 150, delegation: { id: "del_1", target: "client" } });
  });
  const result = await runLiveProbe({ ...options, seconds: 0.12 }, "discord-fake", "openai-fake", env.deps);
  assert.equal(result.finalized, true);
  assert.equal(calls.length, 1);
  assert.equal(calls[0].fragments[0].text, "Find the fixture");
  assert.ok(env.record.messages.some((event) => event.type === "session.commentary.append" &&
    event.delegation_id === "del_1" && event.content === "Fixture result."));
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
