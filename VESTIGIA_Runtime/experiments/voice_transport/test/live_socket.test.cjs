"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { EventEmitter } = require("node:events");
const { PassThrough } = require("node:stream");
const { WebSocket, WebSocketServer } = require("ws");
const { runLiveProbe } = require("../live_probe.cjs");

test("Live protocol exchanges paced synthetic audio over a real loopback websocket", async () => {
  const guildId = "100000000000000001", channelId = "100000000000000002";
  const personId = "100000000000000003", botId = "100000000000000004";
  const states = new Map([[personId, { id: personId, channelId }]]);
  const record = { messages: [], outputBytes: 0 };
  const server = new WebSocketServer({ host: "127.0.0.1", port: 0 });
  await new Promise((resolve) => server.once("listening", resolve));
  const port = server.address().port;
  server.on("connection", (ws) => ws.on("message", (raw) => {
    const event = JSON.parse(raw.toString());
    record.messages.push(event.type);
    if (event.type === "session.start") {
      assert.equal(event.session.store, false);
      ws.send(JSON.stringify({ type: "session.started", session: {} }));
      ws.send(JSON.stringify({ type: "session.output_audio.delta", delta: Buffer.alloc(960, 1).toString("base64") }));
    } else if (event.type === "session.input_audio.append") {
      assert.equal(Buffer.from(event.audio, "base64").length, 960);
    } else if (event.type === "session.close") {
      ws.send(JSON.stringify({ type: "session.closed", usage: { seconds: 0.1 } }));
    }
  }));
  class LocalSocket extends WebSocket {
    constructor(_url, options) { super(`ws://127.0.0.1:${port}`, options); }
  }
  const guild = { voiceStates: { cache: states }, channels: { fetch: async () => ({ type: 2 }) }, voiceAdapterCreator: {} };
  class FakeClient extends EventEmitter {
    constructor() { super(); this.user = { id: botId }; this.guilds = { fetch: async () => guild }; }
    isReady() { return true; }
    async login() { return "fake"; }
    destroy() {}
  }
  class FakeDecoder {
    static Application = { AUDIO: 1 };
    decode() { return Buffer.alloc(3840, 2); }
    delete() {}
  }
  const connection = new EventEmitter();
  connection.destroy = () => {};
  connection.subscribe = () => {};
  connection.receiver = { subscribe: () => { record.input = new PassThrough({ objectMode: true }); return record.input; } };
  const transport = {
    VoiceConnectionStatus: { Ready: "ready", Disconnected: "disconnected", Destroyed: "destroyed" },
    EndBehaviorType: { Manual: 0 }, StreamType: { Raw: "raw" },
    joinVoiceChannel: () => { states.set(botId, { id: botId, channelId }); return connection; },
    entersState: async () => connection,
    createAudioResource: (output) => { output.on("data", (chunk) => { record.outputBytes += chunk.length; }); return {}; },
    createAudioPlayer: () => { const p = new EventEmitter(); p.play = () => {}; p.stop = () => {}; return p; },
  };
  try {
    const result = await runLiveProbe({ guild: guildId, channel: channelId, participant: personId, seconds: 0.2, budgetCents: 5 }, "fake", "fake", {
      Client: FakeClient, OpusScript: FakeDecoder, voice: transport, WebSocket: LocalSocket,
      ChannelType: { GuildVoice: 2 }, closeTimeoutMs: 1000,
      log: () => { record.input.write(Buffer.from([1])); },
    });
    assert.equal(result.reason, "duration_limit");
    assert.equal(result.finalized, true);
    assert.equal(result.latestUsageSeconds, 0.1);
    assert.equal(result.inputPackets, 1);
    assert.equal(result.outputChunks, 1);
    assert.ok(record.outputBytes > 0);
    assert.ok(result.inputFramesSent >= 5);
    assert.equal(record.messages[0], "session.start");
    assert.equal(record.messages.at(-1), "session.close");
  } finally {
    for (const client of server.clients) client.terminate();
    await new Promise((resolve) => server.close(resolve));
  }
});
