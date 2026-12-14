"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { parseLiveArgs, InputQueue, AudioPacer, sessionStart, buildLiveVoiceInstructions } = require("../live_policy.cjs");
const base = ["--guild", "100000000000000001", "--channel", "100000000000000002", "--participant", "100000000000000003", "--consent", "--test-bot", "--external-consent"];

test("Live requires separate external consent and a duration within the allowance", () => {
  const opts = parseLiveArgs([...base, "--seconds", "20", "--budget-cents", "3"]);
  assert.equal(opts.seconds, 20);
  assert.ok(opts.estimatedMaximumCents < 3);
  const extended = parseLiveArgs([...base, "--seconds", "40", "--budget-cents", "4"]);
  assert.equal(extended.seconds, 40);
  assert.equal(extended.estimatedMaximumCents, 3.75);
  const conversation = parseLiveArgs([...base, "--seconds", "1200", "--budget-cents", "110"]);
  assert.equal(conversation.seconds, 1200);
  assert.equal(conversation.estimatedMaximumCents, 100.41666666666667);
  assert.throws(() => parseLiveArgs(base.filter((v) => v !== "--external-consent")));
  assert.throws(() => parseLiveArgs([...base, "--seconds", "1201", "--budget-cents", "110"]));
  assert.throws(() => parseLiveArgs([...base, "--seconds", "1200", "--budget-cents", "100"]));
  assert.throws(() => parseLiveArgs([...base, "--seconds", "40", "--budget-cents", "3"]));
  assert.throws(() => parseLiveArgs([...base, "--seconds", "20", "--budget-cents", "2"]));
  assert.throws(() => parseLiveArgs([...base, "--budget-cents", "111"]));
  assert.throws(() => parseLiveArgs([...base, "--mode", "send"]));
});

test("session configuration disables storage and routes speech through client delegation", () => {
  const event = sessionStart();
  assert.equal(event.type, "session.start");
  assert.equal(event.session.store, false);
  assert.deepEqual(event.session.delegation, { type: "client", acknowledgement_delay_ms: 800 });
  assert.equal(event.session.model, "gpt-live-1.1");
  assert.match(event.session.instructions, /For every participant turn/);
  assert.match(event.session.instructions, /delegate to the connected Runtime/);
  assert.match(event.session.instructions, /Do not greet, speak, or produce audible backchannels when the session starts/);
  assert.match(event.session.instructions, /Remain silent until a participant has spoken/);
  assert.match(event.session.instructions, /first Runtime-backed reply/);
  assert.doesNotMatch(event.session.instructions, /first spoken reply/);
  assert.match(event.session.instructions, /AI-generated voice/);
});

test("resident voice guidance cannot replace delegation policy", () => {
  const instructions = buildLiveVoiceInstructions("Speak playfully and warmly.");
  assert.ok(instructions.startsWith("You are the spoken voice frontend for a VESTIGIA Runtime."));
  assert.match(instructions, /delegation policy above takes priority/);
  assert.match(instructions, /Speak playfully and warmly\./);
});

test("input queue pads silence, preserves order, and refuses an overflow", () => {
  assert.equal(new InputQueue().maxBytes, 96000);
  const queue = new InputQueue(1200);
  assert.equal(queue.push(Buffer.alloc(800, 7)), true);
  assert.equal(queue.push(Buffer.alloc(402)), false);
  const frame = queue.take();
  assert.equal(frame.length, 960);
  assert.equal(frame[0], 7);
  assert.equal(frame[799], 7);
  assert.equal(frame[800], 0);
  assert.equal(queue.data.length, 0);
});

test("audio pacing catches up in bounded batches and refuses a long stall", () => {
  const pacer = new AudioPacer(1000);
  assert.deepEqual(pacer.poll(1019), { frames: 0, stalled: false });
  assert.deepEqual(pacer.poll(1020), { frames: 1, stalled: false });
  assert.deepEqual(pacer.poll(1140), { frames: 4, stalled: false });
  assert.deepEqual(pacer.poll(1140), { frames: 2, stalled: false });
  assert.deepEqual(pacer.poll(3000), { frames: 0, stalled: true });
});
