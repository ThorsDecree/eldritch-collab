"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const { EventEmitter } = require("node:events");
const { PassThrough } = require("node:stream");
const OpusScript = require("opusscript");
const voice = require("@discordjs/voice");
const { Readable } = require("node:stream");
const { parseArgs, participantsAreAllowed, makeGuard, makeTestTone, hasSignal } = require("../policy.cjs");
const { runProbe } = require("../probe.cjs");

const GUILD = "100000000000000001";
const CHANNEL = "100000000000000002";
const PERSON = "100000000000000003";
const BOT = "100000000000000004";
const OTHER = "100000000000000005";
const base = ["--mode", "receive", "--guild", GUILD, "--channel", CHANNEL,
  "--participant", PERSON, "--consent", "--test-bot"];

test("requires explicit consent, a dedicated bot assertion, IDs, and a bounded duration", () => {
  assert.equal(parseArgs(base).seconds, 20);
  assert.equal(parseArgs([...base, "--seconds", "60"]).seconds, 60);
  assert.equal(parseArgs([...base, "--seconds", "80"]).seconds, 80);
  assert.throws(() => parseArgs([...base, "--seconds", "81"]));
  assert.throws(() => parseArgs(base.filter((x) => x !== "--consent")));
  assert.throws(() => parseArgs(base.filter((x) => x !== "--test-bot")));
  assert.throws(() => parseArgs([...base, "--seconds", "81"]));
  assert.throws(() => parseArgs([...base, "--seconds", "1.5"]));
  assert.throws(() => parseArgs([...base, "--channel", CHANNEL]));
  assert.throws(() => parseArgs(base.map((x) => x === PERSON ? "not-an-id" : x)));
});

test("the channel must contain the participant and nobody except the test bot", () => {
  const state = (id, channelId = CHANNEL) => ({ id, channelId });
  assert.equal(participantsAreAllowed([], CHANNEL, PERSON, BOT), false);
  assert.equal(participantsAreAllowed([state(PERSON)], CHANNEL, PERSON, BOT), true);
  assert.equal(participantsAreAllowed([state(PERSON), state(BOT)], CHANNEL, PERSON, BOT), true);
  assert.equal(participantsAreAllowed([state(PERSON)], CHANNEL, PERSON, BOT, true), false);
  assert.equal(participantsAreAllowed([state(PERSON), state(BOT), state(OTHER)], CHANNEL, PERSON, BOT), false);
  assert.equal(participantsAreAllowed([state(OTHER)], CHANNEL, PERSON, BOT), false);
});

test("guard cleans up exactly once and stops at the deadline", async () => {
  let cleaned = 0;
  const guard = makeGuard(0.01, () => { cleaned++; });
  assert.equal(await guard.stopped, "duration_limit");
  guard.stop("later");
  assert.equal(cleaned, 1);
  assert.equal(guard.active, false);
});

test("locally generated tone survives a real in-memory Opus round trip", () => {
  const pcm = makeTestTone();
  assert.equal(pcm.length, 48000 * 0.6 * 4);
  assert.equal(hasSignal(Buffer.alloc(3840)), false);
  const encoder = new OpusScript(48000, 2, OpusScript.Application.AUDIO);
  const decoder = new OpusScript(48000, 2, OpusScript.Application.AUDIO);
  try {
    const packet = encoder.encode(pcm.subarray(3840, 7680), 960);
    const decoded = decoder.decode(packet);
    assert.ok(packet.length > 0);
    assert.equal(decoded.length, 3840);
    assert.equal(hasSignal(decoded), true);
  } finally { encoder.delete(); decoder.delete(); }
});

test("the Discord voice library encodes the test tone without FFmpeg", async () => {
  const resource = voice.createAudioResource(Readable.from([makeTestTone()]), { inputType: voice.StreamType.Raw });
  let packets = 0;
  for await (const packet of resource.playStream) {
    assert.ok(packet.length > 0);
    packets++;
  }
  assert.ok(packets >= 30);
});

test("a live PCM stream produces an Opus packet before the input stream ends", async () => {
  const input = new PassThrough();
  const resource = voice.createAudioResource(input, { inputType: voice.StreamType.Raw });
  const packet = new Promise((resolve, reject) => {
    resource.playStream.once("data", resolve);
    resource.playStream.once("error", reject);
  });
  input.write(makeTestTone());
  let timer;
  try {
    const first = await Promise.race([packet, new Promise((_, reject) => { timer = setTimeout(() => reject(new Error("stream did not produce Opus")), 2000); })]);
    assert.ok(first.length > 0);
  } finally { clearTimeout(timer); input.destroy(); resource.playStream.destroy(); }
});

function fakeEnvironment(extraParticipant = false) {
  const states = new Map([[PERSON, { id: PERSON, channelId: CHANNEL }]]);
  if (extraParticipant) states.set(OTHER, { id: OTHER, channelId: CHANNEL });
  const guild = { voiceStates: { cache: states }, channels: { fetch: async () => ({ type: 2 }) }, voiceAdapterCreator: {} };
  const record = { joined: 0, subscribed: [], deleted: false };
  class FakeClient extends EventEmitter {
    constructor() { super(); record.client = this; this.user = { id: BOT }; this.guilds = { fetch: async () => guild }; }
    async login() { return "fake"; }
    isReady() { return true; }
    destroy() { record.clientDestroyed = true; }
  }
  class FakeDecoder {
    static Application = { AUDIO: 1 };
    decode() { const b = Buffer.alloc(4); b.writeInt16LE(500, 0); return b; }
    delete() { record.deleted = true; }
  }
  const connection = new EventEmitter();
  connection.destroy = () => { record.connectionDestroyed = true; };
  connection.receiver = { subscribe: (id) => {
    record.subscribed.push(id);
    record.stream = new PassThrough({ objectMode: true });
    return record.stream;
  } };
  const transport = {
    VoiceConnectionStatus: { Ready: "ready", Disconnected: "disconnected", Destroyed: "destroyed" },
    EndBehaviorType: { Manual: 0 },
    joinVoiceChannel: (options) => {
      record.joined++; record.joinOptions = options;
      states.set(BOT, { id: BOT, channelId: CHANNEL });
      return connection;
    },
    entersState: async () => connection,
  };
  return { states, record, FakeClient, FakeDecoder, transport };
}

test("refuses a channel with another participant before joining", async () => {
  const env = fakeEnvironment(true);
  const result = await runProbe(parseArgs(base), "fake", {
    Client: env.FakeClient, OpusScript: env.FakeDecoder, voice: env.transport,
    ChannelType: { GuildVoice: 2 }, log: () => {},
  });
  assert.equal(result.reason, "participant_not_alone");
  assert.equal(env.record.joined, 0);
  assert.equal(env.record.clientDestroyed, true);
});

test("does not move a bot already connected to voice in the same server", async () => {
  const env = fakeEnvironment();
  env.states.set(BOT, { id: BOT, channelId: "100000000000000099" });
  const result = await runProbe(parseArgs(base), "fake", {
    Client: env.FakeClient, OpusScript: env.FakeDecoder, voice: env.transport,
    ChannelType: { GuildVoice: 2 }, log: () => {},
  });
  assert.equal(result.reason, "bot_already_in_voice");
  assert.equal(env.record.joined, 0);
  assert.equal(env.record.clientDestroyed, true);
});

test("receive subscribes only to the consenting participant and tears down when another arrives", async () => {
  const env = fakeEnvironment();
  const result = await runProbe(parseArgs(base), "fake", {
    Client: env.FakeClient, OpusScript: env.FakeDecoder, voice: env.transport,
    ChannelType: { GuildVoice: 2 }, log: () => setImmediate(() => {
      env.record.stream.write(Buffer.from([1]));
      env.states.set(OTHER, { id: OTHER, channelId: CHANNEL });
      env.record.client.emit("voiceStateUpdate");
    }),
  });
  assert.equal(result.reason, "membership_changed");
  assert.equal(result.packets, 1);
  assert.deepEqual(env.record.subscribed, [PERSON]);
  assert.equal(env.record.joinOptions.selfMute, true);
  assert.equal(env.record.joinOptions.selfDeaf, false);
  assert.equal(env.record.stream.destroyed, true);
  assert.equal(env.record.deleted, true);
  assert.equal(env.record.connectionDestroyed, true);
  assert.equal(env.record.clientDestroyed, true);
});

test("a stalled voice connection is closed when the deadline expires", async () => {
  const env = fakeEnvironment();
  env.transport.entersState = () => new Promise(() => {});
  const result = await runProbe({ ...parseArgs(base), seconds: 0.02 }, "fake", {
    Client: env.FakeClient, OpusScript: env.FakeDecoder, voice: env.transport,
    ChannelType: { GuildVoice: 2 }, log: () => {},
  });
  assert.equal(result.reason, "duration_limit");
  assert.equal(result.wasReady, false);
  assert.equal(env.record.connectionDestroyed, true);
  assert.equal(env.record.clientDestroyed, true);
});

test("a join event stops reception even before the cache reflects the entrant", async () => {
  const env = fakeEnvironment();
  const result = await runProbe(parseArgs(base), "fake", {
    Client: env.FakeClient, OpusScript: env.FakeDecoder, voice: env.transport,
    ChannelType: { GuildVoice: 2 }, log: () => setImmediate(() => {
      env.record.client.emit("voiceStateUpdate", { id: OTHER, channelId: null }, { id: OTHER, channelId: CHANNEL });
    }),
  });
  assert.equal(result.reason, "membership_changed");
  assert.equal(env.record.stream.destroyed, true);
});

test("send mode stays deafened, plays one tone, and disconnects", async () => {
  const env = fakeEnvironment();
  const originalJoin = env.transport.joinVoiceChannel;
  env.transport.joinVoiceChannel = (opts) => {
    const connection = originalJoin(opts);
    connection.subscribe = () => { env.record.playerSubscribed = true; };
    return connection;
  };
  env.transport.AudioPlayerStatus = { Playing: "playing", Idle: "idle" };
  env.transport.StreamType = { Raw: "raw" };
  env.transport.createAudioResource = (_input, opts) => { env.record.resourceOptions = opts; return {}; };
  env.transport.createAudioPlayer = () => {
    const player = new EventEmitter();
    player.play = () => { env.record.played = true; };
    player.stop = () => { env.record.playerStopped = true; };
    return player;
  };
  const result = await runProbe({ ...parseArgs(base), mode: "send" }, "fake", {
    Client: env.FakeClient, OpusScript: env.FakeDecoder, voice: env.transport,
    ChannelType: { GuildVoice: 2 }, log: () => {},
  });
  assert.equal(result.reason, "playback_complete");
  assert.equal(env.record.joinOptions.selfDeaf, true);
  assert.equal(env.record.joinOptions.selfMute, false);
  assert.equal(env.record.playerSubscribed, true);
  assert.equal(env.record.played, true);
  assert.equal(env.record.playerStopped, true);
  assert.equal(env.record.resourceOptions.inputType, "raw");
  assert.deepEqual(env.record.subscribed, []);
  assert.equal(env.record.connectionDestroyed, true);
});
