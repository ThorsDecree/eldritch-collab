"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { LiveDelegationCoordinator } = require("../delegation.cjs");

const wait = (ms = 25) => new Promise((resolve) => setTimeout(resolve, ms));
const transcript = (id, text, start, end, kind = "input") => ({
  type: `session.${kind}_transcript.delta`, event_id: id, delta: text, start_ms: start, end_ms: end,
});
const delegation = (id = "del_1", offset = 2000) => ({
  type: "session.delegation.created", offset_ms: offset, delegation: { id, target: "client" },
});

function setup(overrides = {}) {
  const observed = { calls: [], sends: [] };
  const backend = overrides.backend || { readOnly: true, persistsTranscripts: false, async run(request, signal) {
    observed.calls.push({ request, signal }); return { text: "The fixture says hello." };
  } };
  const gate = { allowed: true };
  const coordinator = new LiveDelegationCoordinator({ sessionId: "session_1", guildId: "guild_1", channelId: "channel_1", participantId: "user_1", backend,
    send: (event) => observed.sends.push(event), isAuthorized: () => gate.allowed,
    settleMs: 5, ...overrides });
  return { coordinator, observed, gate };
}

test("closing an idle coordinator also closes its backend", () => {
  let closes = 0;
  const backend = { readOnly: true, persistsTranscripts: false, async run() {}, close() { closes++; } };
  const { coordinator } = setup({ backend });
  coordinator.close();
  coordinator.close();
  assert.equal(closes, 1);
});

test("failure to send the silent delegation update closes before backend work starts", async () => {
  let calls = 0;
  const coordinator = new LiveDelegationCoordinator({
    sessionId: "session_1", guildId: "guild_1", channelId: "channel_1", participantId: "user_1",
    backend: { readOnly: true, persistsTranscripts: false, async run() { calls++; return { text: "no" }; } },
    send() { throw new Error("transport closed"); },
    isAuthorized: () => true,
    settleMs: 0,
  });
  coordinator.handle(transcript("evt_1", "Find the fixture", 100, 300));
  coordinator.handle(delegation());
  await wait();
  assert.equal(coordinator.closed, true);
  assert.equal(coordinator.closeReason, "send_failed");
  assert.equal(calls, 0);
});

test("a delayed transcript is assembled in delivery order with uncertain spoken delivery", async () => {
  let runtimeResultAppend;
  const { coordinator, observed } = setup({ onRuntimeResult: (eventId, delegationId) => {
    runtimeResultAppend = { eventId, delegationId };
  } });
  coordinator.handle(transcript("evt_1", "Find ", 100, 300));
  coordinator.handle(transcript("evt_2", "one moment", 350, 500, "output"));
  coordinator.handle(delegation());
  coordinator.handle(transcript("evt_3", "the lantern", 500, 900));
  await wait();
  assert.equal(observed.calls.length, 1);
  const request = observed.calls[0].request;
  assert.equal(request.delegationId, "del_1");
  assert.equal(request.guildId, "guild_1");
  assert.equal(request.channelId, "channel_1");
  assert.equal(request.transcriptCompleteness, "provisional");
  assert.deepEqual(request.fragments.map((x) => x.eventId), ["evt_1", "evt_2", "evt_3"]);
  assert.equal(request.fragments.filter((x) => x.kind === "participant_transcript").map((x) => x.text).join(""), "Find the lantern");
  assert.equal(request.fragments.find((x) => x.kind === "generated_audio_transcript").delivery, "unknown");
  assert.equal(observed.sends.length, 2);
  const thinking = observed.sends.find((event) => event.type === "session.thinking.append");
  const commentary = observed.sends.find((event) => event.type === "session.commentary.append");
  assert.match(thinking.event_id, /^voice_thinking_/);
  assert.equal(thinking.delegation_id, "del_1");
  assert.equal(thinking.content, "");
  assert.match(commentary.event_id, /^voice_commentary_/);
  assert.equal(commentary.delegation_id, "del_1");
  assert.equal(commentary.content, "The fixture says hello.");
  assert.deepEqual(runtimeResultAppend, { eventId: commentary.event_id, delegationId: "del_1" });
  assert.ok(observed.sends.indexOf(thinking) < observed.sends.indexOf(commentary));
  const state = coordinator.delegations.get("del_1");
  assert.deepEqual(state.commentaryEvents.map((event) => event.status), ["sent_to_transport"]);
  assert.deepEqual(coordinator.deliverySummary(), {
    commentaryAppends: { sentToTransport: 1, providerAccepted: 0, unknownAtClose: 0, sendFailed: 0 },
    delegations: [{ delegationId: "del_1", requestOrdinal: 1, state: "completed", backendOutcome: "returned",
      reason: "completed", commentaryStatuses: ["sent_to_transport"] }],
    generatedOutputTranscriptFragments: 1,
    transcriptWindow: {
      retainedEvents: 3,
      retainedFragments: 3,
      retainedTextBytes: 26,
      inputTranscriptFragmentsSeen: 2,
      outputTranscriptFragmentsSeen: 1,
      rolledTranscriptEvents: 0,
      rolledTranscriptFragments: 0,
      rolledTranscriptBytes: 0,
      overflowedInputTranscriptFragments: 0,
      overflowedInputTranscriptBytes: 0,
      droppedOutputTranscriptFragments: 0,
      droppedOutputTranscriptBytes: 0,
      pendingInputOverflow: false,
      maxTranscriptEvents: 1024,
      maxTranscriptTextBytes: 32000,
    },
    generatedOutputTranscriptDelivery: "unknown",
    heardByParticipant: "unknown",
  });
  coordinator.handle({ type: "session.commentary.appended", client_event_id: commentary.event_id });
  assert.deepEqual(state.commentaryEvents.map((event) => event.status), ["provider_accepted"]);
  assert.deepEqual(coordinator.deliverySummary().delegations, [{ delegationId: "del_1", requestOrdinal: 1, state: "completed",
    backendOutcome: "returned", reason: "completed", commentaryStatuses: ["provider_accepted"] }]);
  assert.equal(coordinator.fragments.find((x) => x.kind === "generated_audio_transcript").delivery, "unknown");
  assert.equal(coordinator.deliverySummary().heardByParticipant, "unknown");
  coordinator.close();
  assert.equal(coordinator.fragments.length, 0);
});

test("a settled participant turn reaches Runtime even when Live does not delegate", async () => {
  let runtimeResultAppend;
  const { coordinator, observed } = setup({ onRuntimeResult: (eventId, requestId) => {
    runtimeResultAppend = { eventId, requestId };
  } });
  coordinator.handle(transcript("evt_user", "Well, this is new.", 100, 700));
  assert.equal(coordinator.submitObservedTurn(), true);
  await wait();
  assert.equal(observed.calls.length, 1);
  assert.match(observed.calls[0].request.delegationId, /^app_/);
  assert.equal(observed.calls[0].request.transcriptCompleteness, "provisional");
  assert.equal(observed.calls[0].request.freshInputSequences.length, 1);
  const thinking = observed.sends.find((event) => event.type === "session.thinking.append");
  const commentary = observed.sends.find((event) => event.type === "session.commentary.append");
  assert.equal(thinking.delegation_id, null);
  assert.equal(commentary.delegation_id, null);
  assert.equal(commentary.content, "The fixture says hello.");
  assert.deepEqual(runtimeResultAppend, { eventId: commentary.event_id,
    requestId: observed.calls[0].request.delegationId });
  assert.equal(coordinator.submitObservedTurn(), false);
  assert.equal(coordinator.deliverySummary().delegations[0].source, "application");
  coordinator.close();
});

test("late transcript fragments extend the app-owned turn while it settles", async () => {
  const { coordinator, observed } = setup({ settleMs: 20 });
  coordinator.handle(transcript("evt_user_1", "Well, ", 100, 300));
  assert.equal(coordinator.submitObservedTurn(), true);
  coordinator.handle(transcript("evt_user_2", "this is new.", 320, 700));
  await wait(35);
  assert.equal(observed.calls.length, 1);
  assert.deepEqual(observed.calls[0].request.freshInputSequences, [1, 2]);
  assert.equal(observed.calls[0].request.fragments
    .filter((fragment) => fragment.kind === "participant_transcript")
    .map((fragment) => fragment.text).join(""), "Well, this is new.");
  coordinator.close();
});

test("Runtime snapshots keep all fresh speech while rolling older context under the evidence limit", async () => {
  const { coordinator, observed } = setup({ settleMs: 0 });
  for (let index = 1; index <= 100; index++) {
    const start = index * 10;
    coordinator.handle(transcript(`old_${index}`, `Old ${index}.`, start, start + 5));
  }
  coordinator.handle(delegation("del_first", 1100));
  await wait();
  assert.equal(observed.calls.length, 1);
  assert.equal(observed.calls[0].request.fragments.length, 100);

  coordinator.handle(transcript("new_1", "New first.", 1100, 1110));
  coordinator.handle(transcript("new_2", "New second.", 1120, 1130));
  coordinator.handle(delegation("del_second", 1200));
  await wait();

  assert.equal(observed.calls.length, 2);
  const request = observed.calls[1].request;
  assert.equal(request.fragments.length, 100);
  assert.equal(request.freshInputSequences.length, 2);
  assert.deepEqual(request.fragments.filter((fragment) => request.freshInputSequences.includes(fragment.sequence))
    .map((fragment) => fragment.text), ["New first.", "New second."]);
  assert.equal(request.fragments.some((fragment) => fragment.text === "Old 1."), false);
  assert.ok(request.fragments.some((fragment) => fragment.text === "Old 3."));
  assert.ok(request.fragments.some((fragment) => fragment.text === "Old 100."));
  coordinator.close();
});

test("a single oversized fresh turn is rejected clearly instead of sending an invalid snapshot", async () => {
  const { coordinator, observed } = setup({ settleMs: 0 });
  for (let index = 1; index <= 101; index++) {
    const start = index * 10;
    coordinator.handle(transcript(`fresh_${index}`, `Part ${index}.`, start, start + 5));
  }
  assert.equal(coordinator.submitObservedTurn(), true);
  await wait();
  assert.equal(observed.calls.length, 0);
  const reply = observed.sends.find((event) => event.type === "session.commentary.append");
  assert.match(reply.content, /too many transcript fragments/i);
  assert.equal(coordinator.lastInputSequence, 101);
  coordinator.close();
});

test("a late provider delegation joins the pending app-owned Runtime request", async () => {
  let finish;
  const calls = [];
  const backend = { readOnly: true, persistsTranscripts: false,
    run(request) { calls.push(request); return new Promise((resolve) => { finish = () => resolve({ text: "Runtime reply." }); }); } };
  const { coordinator, observed } = setup({ backend, settleMs: 0 });
  coordinator.handle(transcript("evt_user", "Well, this is new.", 100, 700));
  assert.equal(coordinator.submitObservedTurn(), true);
  await wait();
  assert.equal(calls.length, 1);
  coordinator.handle(delegation("del_late", 900));
  assert.equal(coordinator.delegations.get("del_late"), coordinator.requests.values().next().value);
  finish();
  await wait();
  assert.equal(calls.length, 1);
  const commentary = observed.sends.find((event) => event.type === "session.commentary.append");
  assert.equal(commentary.delegation_id, "del_late");
  coordinator.close();
});

test("an unacknowledged commentary append stays unknown after close and ignores a late ack", async () => {
  const { coordinator, observed } = setup();
  coordinator.handle(transcript("evt_1", "Find the fixture", 100, 300));
  coordinator.handle(delegation());
  await wait();
  const request = coordinator.delegations.get("del_1");
  const eventId = observed.sends.find((event) => event.type === "session.commentary.append").event_id;
  coordinator.close("interrupted");
  assert.deepEqual(request.commentaryEvents.map((event) => event.status), ["unknown_at_close"]);
  coordinator.handle({ type: "session.commentary.appended", client_event_id: eventId });
  assert.deepEqual(coordinator.deliverySummary().commentaryAppends,
    { sentToTransport: 0, providerAccepted: 0, unknownAtClose: 1, sendFailed: 0 });
  assert.equal(coordinator.deliverySummary().heardByParticipant, "unknown");
});

test("duplicate event and delegation IDs never repeat backend inference", async () => {
  const { coordinator, observed } = setup();
  const part = transcript("evt_1", "Look it up", 100, 300);
  coordinator.handle(part); coordinator.handle(part);
  coordinator.handle(delegation()); coordinator.handle(delegation());
  await wait();
  coordinator.handle(delegation());
  assert.equal(observed.calls.length, 1);
  assert.equal(observed.sends.filter((event) => event.type === "session.thinking.append").length, 1);
  assert.equal(observed.calls[0].request.fragments.length, 1);
  coordinator.close();
});

test("fresh input keeps whitespace fragments but silence alone cannot delegate", async () => {
  const a = setup();
  a.coordinator.handle(transcript("space-only", " ", 1, 2));
  a.coordinator.handle(delegation("del_silent", 10));
  await wait();
  assert.equal(a.observed.calls.length, 0);
  assert.equal(a.observed.sends.some((event) => event.type === "session.thinking.append"), true);
  assert.equal(a.observed.sends.some((event) => event.type === "session.commentary.append"), true);
  a.coordinator.close();

  const b = setup();
  b.coordinator.handle(transcript("word-1", "Find", 1, 2));
  b.coordinator.handle(transcript("space", " ", 2, 3));
  b.coordinator.handle(transcript("word-2", "lantern", 3, 4));
  b.coordinator.handle(delegation());
  await wait();
  const request = b.observed.calls[0].request;
  assert.deepEqual(request.freshInputSequences, [1, 2, 3]);
  assert.equal(request.fragments.filter((f) => request.freshInputSequences.includes(f.sequence))
    .map((f) => f.text).join(""), "Find lantern");
  b.coordinator.close();
});

test("missing fresh words and late old fragments cannot trigger a second request", async () => {
  let runtimeResultAppend;
  const { coordinator, observed } = setup({ onRuntimeResult: (eventId) => { runtimeResultAppend = eventId; } });
  coordinator.handle(delegation());
  await wait();
  assert.equal(observed.calls.length, 0);
  assert.equal(runtimeResultAppend, undefined);
  assert.match(observed.sends.find((event) => event.type === "session.commentary.append").content, /missed/);
  coordinator.handle(transcript("evt_old", "delayed first request", 100, 300));
  coordinator.handle(delegation("del_2", 2500));
  await wait();
  assert.equal(observed.calls.length, 0);
  coordinator.handle(transcript("evt_1", "new request", 2600, 2700));
  coordinator.handle(delegation("del_3", 3000));
  await wait();
  assert.equal(observed.calls.length, 1);
  coordinator.handle(transcript("evt_late", " late fragment", 2700, 2800));
  coordinator.handle(delegation("del_4", 4000));
  await wait();
  assert.equal(observed.calls.length, 1);
  assert.match(observed.sends.filter((event) => event.type === "session.commentary.append").at(-1).content, /missed/);
  coordinator.close();
});

test("busy and out-of-order delegations do not reuse speech", async () => {
  let finish;
  const calls = [];
  const backend = { readOnly: true, persistsTranscripts: false, run(request) {
    calls.push(request); return new Promise((resolve) => { finish = resolve; });
  } };
  const { coordinator, observed } = setup({ backend });
  coordinator.handle(transcript("evt_1", "first", 100, 200));
  coordinator.handle(delegation("del_1", 1000));
  await wait();
  coordinator.handle(transcript("evt_2", "second", 1100, 1200));
  coordinator.handle(delegation("del_2", 1500));
  assert.match(observed.sends.find((event) => event.type === "session.commentary.append").content, /still working/);
  finish({ text: "first result" });
  await wait();
  coordinator.handle(delegation("del_3", 2000));
  await wait();
  assert.equal(calls.length, 1);
  assert.match(observed.sends.filter((event) => event.type === "session.commentary.append").at(-1).content, /missed/);
  coordinator.handle(delegation("del_4", 1900));
  assert.equal(coordinator.closeReason, "out_of_order_delegation");
});

test("a backend that persists transcripts requires separate retention consent", async () => {
  let calls = 0;
  const backend = { readOnly: true, persistsTranscripts: true, async run() { calls++; return { text: "ok" }; } };
  const { coordinator, observed } = setup({ backend });
  coordinator.handle(transcript("evt_1", "Hello", 100, 300)); coordinator.handle(delegation());
  await wait();
  assert.equal(calls, 0);
  assert.match(observed.sends.find((event) => event.type === "session.commentary.append").content, /retention/);
  coordinator.close();
});

test("closing the session aborts a pending backend and suppresses its late result", async () => {
  let finish, signal;
  const backend = { readOnly: true, persistsTranscripts: false, run(_request, abortSignal) {
    signal = abortSignal; return new Promise((resolve) => { finish = resolve; });
  } };
  const { coordinator, observed } = setup({ backend });
  coordinator.handle(transcript("evt_1", "Look it up", 100, 300)); coordinator.handle(delegation());
  await wait();
  coordinator.close("participant_left");
  assert.equal(signal.aborted, true);
  finish({ text: "Late result" });
  await wait();
  assert.equal(observed.sends.some((event) => event.type === "session.commentary.append"), false);
});

test("loss of authorization suppresses a backend result", async () => {
  let finish;
  const backend = { readOnly: true, persistsTranscripts: false, run() { return new Promise((resolve) => { finish = resolve; }); } };
  const { coordinator, observed, gate } = setup({ backend });
  coordinator.handle(transcript("evt_1", "Look it up", 100, 300)); coordinator.handle(delegation());
  await wait();
  gate.allowed = false;
  finish({ text: "A private result" });
  await wait();
  assert.equal(observed.sends.some((event) => event.type === "session.commentary.append"), false);
  coordinator.close();
});

test("conflicting event IDs fail closed and oversized results are never partially relayed", async () => {
  const a = setup();
  a.coordinator.handle(transcript("evt_1", "A", 1, 2));
  a.coordinator.handle(transcript("evt_1", "B", 1, 2));
  assert.equal(a.coordinator.closed, true);
  assert.equal(a.coordinator.closeReason, "conflicting_transcript_event");
  const b = setup({ backend: { readOnly: true, persistsTranscripts: false, async run() { return { text: "x".repeat(481) }; } } });
  b.coordinator.handle(transcript("evt_1", "read", 1, 2)); b.coordinator.handle(delegation());
  await wait();
  const commentary = b.observed.sends.find((event) => event.type === "session.commentary.append");
  assert.match(commentary.content, /too long/);
  assert.equal(commentary.content.includes("x".repeat(40)), false);
  b.coordinator.close();
});
