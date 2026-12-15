"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { EventEmitter } = require("node:events");
const { PassThrough } = require("node:stream");
const { RuntimeChannel } = require("../runtime_channel.cjs");
const { LiveDelegationCoordinator } = require("../delegation.cjs");

const identity = { sessionId: "session-1", guildId: "guild-1", channelId: "channel-1",
  participantId: "human-1", botId: "bot-1" };
const snapshot = { sessionId: "session-1", guildId: "guild-1", channelId: "channel-1",
  participantId: "human-1", delegationId: "request-1" };
const bootstrapDigest = "a".repeat(64);
const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
async function until(predicate) {
  const end = Date.now() + 2000;
  while (!predicate()) {
    if (Date.now() >= end) throw new Error("fixture did not reach the expected state");
    await wait(2);
  }
}

function setup({ respond = true, acknowledge = true, shutdownAck = true, delegationsDrained = true,
  shutdownMs = 1500, startupMs = 1500, sendHello = true, reviewMs = 800,
  reviewRequest = () => false, requiresReview = false, reviewCount = 1 } = {}) {
  const child = new EventEmitter();
  child.stdout = new PassThrough();
  child.stdin = new EventEmitter();
  child.kill = () => {
    child.killed = true;
    setImmediate(() => {
      child.emit("exit", null, "SIGTERM");
      child.stdout.end();
      child.emit("close", null, "SIGTERM");
    });
  };
  const seen = [], state = { allowed: true, members: ["human-1", "bot-1"], failures: 0,
    fatalFailureCode: null, request: null, reviewResults: [] };
  let initialized = false;
  const send = (frame) => { if (!child.stdout.destroyed) child.stdout.write(JSON.stringify(frame) + "\n"); };
  child.stdin.write = (raw) => {
    const frame = JSON.parse(raw.toString());
    seen.push(frame);
    if (frame.type === "lease" && acknowledge) setImmediate(() => {
      send({ type: "lease_ack", sequence: frame.sequence });
      if (!initialized) { initialized = true; send({ type: "ready" }); }
    });
    if (frame.type === "delegate") {
      state.request = frame;
      if (requiresReview) setImmediate(() => send({ type: "review_request", reviewId: 1, preview: exactPreview() }));
      else if (respond) setImmediate(() => send({ type: "result", requestId: frame.requestId,
        status: "completed", text: "Synthetic draft." }));
    }
    if (frame.type === "review_result") {
      state.reviewResult = frame;
      state.reviewResults.push(frame);
      if (respond && frame.approved && state.reviewResults.length < reviewCount) {
        const next = state.reviewResults.length + 1;
        setImmediate(() => send({ type: "review_request", reviewId: next,
          preview: exactPreview({ turnId: `turn-${next}`, sha256: "c".repeat(64), content: `Synthetic request ${next}.` }) }));
      } else if (respond && frame.approved) setImmediate(() => send({ type: "result", requestId: state.request.requestId,
        status: "completed", text: "Synthetic draft." }));
      else if (respond) setImmediate(() => send({ type: "result", requestId: state.request.requestId,
        status: "failed" }));
    }
    return true;
  };
  child.stdin.end = (raw) => {
    child.ended = true;
    assert.equal(JSON.parse(raw.toString()).type, "stop");
    if (shutdownAck) setImmediate(() => {
      send({ type: "shutdown_ack", bridge_closed: true, delegations_drained: delegationsDrained });
      if (delegationsDrained) setImmediate(() => {
        child.emit("exit", 0, null);
        child.stdout.end();
        child.emit("close", 0, null);
      });
    });
  };
  const channel = new RuntimeChannel({ child, identity, isAuthorized: () => state.allowed,
    readMembers: () => state.members, onFatal: (code) => {
      state.failures++;
      state.fatalFailureCode = code;
    },
    heartbeatMs: 100, leaseMs: 400, startupMs, requestMs: 2000, shutdownMs, reviewMs, reviewRequest,
    expectedBootstrapDigest: bootstrapDigest });
  if (sendHello) setImmediate(() => send({ type: "hello", bootstrap_digest: bootstrapDigest }));
  return { child, channel, seen, state, send };
}

function exactPreview({ turnId = "turn-1", sha256 = "b".repeat(64), content = "Synthetic request." } = {}) {
  return {
    cache_breakpoint: null,
    delegation_id: snapshot.delegationId,
    endpoint: "https://api.openai.com/v1/responses",
    messages: [{ role: "user", content }],
    metadata_json: "{}",
    model: "fixture-model",
    model_route: "fixture-route",
    provider: "openai",
    scope: {
      channel_id: identity.channelId,
      guild_id: identity.guildId,
      participant_id: identity.participantId,
      provider: "openai",
      resident_id: "resident-1",
      room_id: "room-1",
      session_id: identity.sessionId,
    },
    sha256,
    turn_id: turnId,
  };
}

test("a fresh observed audience can use a single private worker", async (t) => {
  const { channel, seen, state } = setup();
  t.after(() => channel.close());
  const result = await channel.run(snapshot, new AbortController().signal);
  assert.deepEqual(result, { text: "Synthetic draft." });
  assert.deepEqual(seen.find((frame) => frame.type === "lease").members, ["human-1", "bot-1"]);
  assert.deepEqual(state.request.snapshot, snapshot);
  assert.equal(state.failures, 0);
});

test("session hard-stop cancels pending Runtime work without marking the channel fatal", async (t) => {
  const env = setup({ respond: false });
  const sent = [];
  const coordinator = new LiveDelegationCoordinator({
    sessionId: identity.sessionId,
    guildId: identity.guildId,
    channelId: identity.channelId,
    participantId: identity.participantId,
    backend: env.channel,
    send: (event) => sent.push(event),
    isAuthorized: () => env.state.allowed,
    settleMs: 0,
  });
  t.after(() => coordinator.close("test_cleanup"));

  coordinator.handle({ type: "session.input_transcript.delta", event_id: "input-1",
    delta: "Say hello", start_ms: 10, end_ms: 100 });
  coordinator.handle({ type: "session.delegation.created", offset_ms: 110,
    delegation: { id: "request-1", target: "client" } });
  await until(() => env.state.request);

  const shutdown = coordinator.close("duration_limit");
  const result = await shutdown;

  assert.equal(env.channel.failureCode, null);
  assert.equal(env.state.failures, 0);
  assert.equal(sent.some((event) => event.type === "session.commentary.append"), false);
  assert.deepEqual(coordinator.deliverySummary().delegations, [{ delegationId: "request-1", requestOrdinal: 1,
    state: "cancelled", backendOutcome: "cancelled", reason: "duration_limit", commentaryStatuses: [] }]);
  assert.deepEqual(result.ack, { bridge_closed: true, delegations_drained: true });
  assert.equal(result.timedOut, false);
  assert.equal(result.childExited, true);
  assert.equal(result.childClosed, true);
});

test("an entrant while a result is pending closes the channel and suppresses it", async (t) => {
  const { channel, state, send } = setup({ respond: false });
  t.after(() => channel.close());
  const result = channel.run(snapshot, new AbortController().signal);
  await until(() => state.request);
  state.members = ["human-1", "bot-1", "entrant"];
  channel._heartbeat();
  await assert.rejects(result);
  send({ type: "result", requestId: state.request.requestId, status: "completed", text: "Do not relay." });
  assert.equal(state.failures, 1);
  assert.equal(channel.closed, true);
});

test("a changed member list suppresses a result even before the next heartbeat", async (t) => {
  const { channel, state, send } = setup({ respond: false });
  t.after(() => channel.close());
  const result = channel.run(snapshot, new AbortController().signal);
  await until(() => state.request);
  state.members.push("entrant");
  // The broad authorization callback still returns true in this fixture.
  send({ type: "result", requestId: state.request.requestId, status: "completed", text: "Do not relay." });
  await assert.rejects(result);
  assert.equal(channel.closed, true);
  assert.equal(state.failures, 1);
});

test("stale acknowledgements, worker exit and malformed frames fail closed", async (t) => {
  const first = setup({ acknowledge: false });
  t.after(() => first.channel.close());
  await assert.rejects(first.channel.run(snapshot, new AbortController().signal));
  assert.equal(first.state.failures, 1);

  const second = setup({ respond: false });
  t.after(() => second.channel.close());
  const pending = second.channel.run(snapshot, new AbortController().signal);
  await until(() => second.state.request);
  second.child.emit("exit", 23);
  await assert.rejects(pending);
  assert.equal(second.state.failures, 1);

  const third = setup();
  t.after(() => third.channel.close());
  await third.channel.readyPromise;
  third.send({ type: "result", requestId: 999, status: "completed", text: "wrong" });
  assert.equal(third.channel.closed, true);
  assert.equal(third.state.failures, 1);
});

test("scope mismatch and cancellation never dispatch to the worker", async (t) => {
  const first = setup();
  t.after(() => first.channel.close());
  await assert.rejects(first.channel.run({ ...snapshot, channelId: "wrong" }, new AbortController().signal));
  assert.equal(first.state.request, null);
  assert.equal(first.state.failures, 1);

  const second = setup();
  t.after(() => second.channel.close());
  const controller = new AbortController();
  controller.abort();
  await assert.rejects(second.channel.run(snapshot, controller.signal));
  assert.equal(second.state.request, null);
  assert.equal(second.state.failures, 1);
});

test("a timed-out exact-request review aborts the reviewer and sends a denial", async (t) => {
  let captureSignal;
  const capturedSignal = new Promise((resolve) => { captureSignal = resolve; });
  const env = setup({ respond: false, reviewMs: 100,
    reviewRequest(_preview, { signal }) { captureSignal(signal); return new Promise(() => {}); },
  });
  t.after(() => env.channel.close());
  const request = env.channel.run(snapshot, new AbortController().signal);
  await until(() => env.state.request);
  env.send({ type: "review_request", reviewId: 1, preview: exactPreview() });
  const signal = await capturedSignal;
  await until(() => signal.aborted);
  assert.equal(env.seen.some((frame) => frame.type === "review_result" && frame.approved === false), true);
  const closing = env.channel.close();
  await assert.rejects(request);
  await closing;
});

test("an approved exact-request review gates and releases a Runtime result", async (t) => {
  let reviewed;
  const env = setup({ requiresReview: true, reviewRequest(preview, context) {
    reviewed = { preview, identity: context.identity, signal: context.signal };
    return true;
  } });
  t.after(() => env.channel.close());

  const result = await env.channel.run(snapshot, new AbortController().signal);

  assert.deepEqual(reviewed.preview, exactPreview());
  assert.deepEqual(reviewed.identity, identity);
  assert.equal(reviewed.signal.aborted, false);
  assert.deepEqual(env.state.reviewResult, {
    type: "review_result", reviewId: 1, approved: true, sha256: exactPreview().sha256,
  });
  assert.deepEqual(result, { text: "Synthetic draft." });
  assert.equal(env.state.failures, 0);
});

test("each provider turn requires its own exact-request approval", async (t) => {
  const reviewed = [];
  const env = setup({ requiresReview: true, reviewCount: 2, reviewRequest(preview, context) {
    reviewed.push({ preview, identity: context.identity });
    return true;
  } });
  t.after(() => env.channel.close());

  const result = await env.channel.run(snapshot, new AbortController().signal);

  assert.deepEqual(reviewed.map(({ preview }) => [preview.turn_id, preview.sha256, preview.messages[0].content]), [
    ["turn-1", "b".repeat(64), "Synthetic request."],
    ["turn-2", "c".repeat(64), "Synthetic request 2."],
  ]);
  assert.deepEqual(reviewed.map(({ identity: reviewedIdentity }) => reviewedIdentity), [identity, identity]);
  assert.deepEqual(env.state.reviewResults.map(({ reviewId, approved, sha256 }) => [reviewId, approved, sha256]), [
    [1, true, "b".repeat(64)],
    [2, true, "c".repeat(64)],
  ]);
  assert.deepEqual(result, { text: "Synthetic draft." });
  assert.equal(env.state.failures, 0);
});

test("a worker acknowledges shutdown after its session drains", async () => {
  const { channel, child } = setup({ shutdownMs: 300 });
  await channel.readyPromise;
  const shutdown = channel.close();
  assert.equal(child.ended, true);
  assert.equal(channel.closed, true);
  await until(() => channel.shutdownAck !== null);
  assert.deepEqual(channel.shutdownAck, { bridge_closed: true, delegations_drained: true });
  const result = await shutdown;
  assert.deepEqual(result.ack, { bridge_closed: true, delegations_drained: true });
  assert.equal(result.timedOut, false);
  assert.equal(result.childExited, true);
  assert.equal(result.childClosed, true);
  assert.equal(result.workerHello, true);
  assert.equal(result.workerReady, true);
  assert.equal(Number.isInteger(result.readyElapsedMs), true);
  assert.equal(result.workerStage, null);
  assert.deepEqual(result.workerStages, []);
  assert.deepEqual(result.workerStageTimings, []);
  assert.equal(result.failureCode, null);
  await wait(10);
  assert.equal(channel.shutdownTimedOut, false);
  assert.equal(child.killed, undefined);
});

test("shutdown evidence and fatal callback retain a bounded worker stop code", async () => {
  const { channel, send, state } = setup({ shutdownMs: 300 });
  await channel.readyPromise;
  send({ type: "stop", reason: "budget_limit" });
  const shutdown = await channel.shutdownPromise;
  assert.equal(shutdown.workerHello, true);
  assert.equal(shutdown.workerReady, true);
  assert.equal(shutdown.failureCode, "worker_stop:budget_limit");
  assert.equal(shutdown.timedOut, false);
  assert.equal(state.failures, 1);
  assert.equal(state.fatalFailureCode, "worker_stop:budget_limit");
});

test("startup timeout retains the last bounded worker bootstrap stage", async () => {
  const env = setup({ startupMs: 500, sendHello: false, shutdownMs: 300 });
  env.send({ type: "worker_stage", stage: "module_ready" });
  env.send({ type: "worker_stage", stage: "bootstrap_received" });
  env.send({ type: "worker_stage", stage: "bootstrap_parsed" });
  env.send({ type: "worker_stage", stage: "runtime_initializing" });
  env.send({ type: "worker_stage", stage: "runtime_home_initializing" });

  await until(() => env.channel.closed);
  const result = await env.channel.shutdownPromise;
  assert.equal(result.failureCode, "worker_startup_timeout");
  assert.equal(result.workerHello, false);
  assert.equal(result.workerReady, false);
  assert.equal(result.workerStage, "runtime_home_initializing");
  assert.deepEqual(result.workerStages, [
    "module_ready", "bootstrap_received", "bootstrap_parsed", "runtime_initializing",
    "runtime_home_initializing",
  ]);
  assert.equal(result.readyElapsedMs, null);
  assert.deepEqual(result.workerStageTimings.map(({ stage }) => stage), result.workerStages);
  assert.equal(result.workerStageTimings.every(({ elapsedMs }) => Number.isInteger(elapsedMs) && elapsedMs >= 0), true);
  assert.equal(result.workerStageTimings.every((entry, index, entries) => index === 0 ||
    entry.elapsedMs >= entries[index - 1].elapsedMs), true);
});

test("the parent enforces its kill deadline when shutdown is unacknowledged or undrained", async () => {
  const missing = setup({ shutdownAck: false, shutdownMs: 100 });
  await missing.channel.readyPromise;
  const missingShutdown = missing.channel.close();
  await until(() => missing.child.killed === true);
  assert.equal(missing.channel.shutdownAck, null);
  assert.equal(missing.channel.shutdownTimedOut, true);
  missing.send({ type: "shutdown_ack", bridge_closed: true, delegations_drained: true });
  await wait(10);
  assert.equal(missing.channel.shutdownAck, null);
  assert.equal((await missingShutdown).timedOut, true);

  const undrained = setup({ delegationsDrained: false, shutdownMs: 100 });
  await undrained.channel.readyPromise;
  const undrainedShutdown = undrained.channel.close();
  await until(() => undrained.channel.shutdownAck !== null);
  assert.deepEqual(undrained.channel.shutdownAck, { bridge_closed: true, delegations_drained: false });
  await until(() => undrained.child.killed === true);
  assert.equal(undrained.channel.shutdownTimedOut, true);
  const result = await undrainedShutdown;
  assert.equal(result.ack.delegations_drained, false);
  assert.equal(result.timedOut, true);
});

