"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { EventEmitter } = require("node:events");
const { ParticipantTurnWatcher } = require("../participant_turns.cjs");

function fakeTimers() {
  let nextId = 0;
  const timers = new Map();
  return {
    timers,
    setTimer(fn, delay) { const id = ++nextId; timers.set(id, { fn, delay }); return id; },
    clearTimer(id) { timers.delete(id); },
    fire(id) { const timer = timers.get(id); if (!timer) return false; timers.delete(id); timer.fn(); return true; },
  };
}

test("participant speaking boundaries debounce pauses and ignore other members", () => {
  const timers = fakeTimers();
  const events = [];
  const speaking = new EventEmitter();
  const watcher = new ParticipantTurnWatcher({ participantId: "user_1", settleMs: 1200,
    setTimer: timers.setTimer, clearTimer: timers.clearTimer,
    onStart: () => events.push("start"), onTurn: () => events.push("turn") }).attach(speaking);

  speaking.emit("start", "other_user");
  speaking.emit("end", "other_user");
  assert.deepEqual(events, []);
  assert.equal(timers.timers.size, 0);

  speaking.emit("start", "user_1");
  speaking.emit("end", "user_1");
  const firstTimer = [...timers.timers.keys()][0];
  assert.equal(timers.timers.get(firstTimer).delay, 1200);
  assert.equal(watcher.hasPendingTurn, true);

  speaking.emit("start", "user_1");
  assert.equal(timers.timers.size, 0);
  assert.equal(watcher.hasPendingTurn, true);
  speaking.emit("end", "user_1");
  const secondTimer = [...timers.timers.keys()][0];
  assert.equal(timers.fire(secondTimer), true);
  assert.deepEqual(events, ["start", "start", "turn"]);
  assert.equal(watcher.hasPendingTurn, false);

  watcher.close();
  speaking.emit("start", "user_1");
  assert.deepEqual(events, ["start", "start", "turn"]);
});

test("closing the watcher cancels a pending turn and removes listeners", () => {
  const timers = fakeTimers();
  const events = [];
  const speaking = new EventEmitter();
  const watcher = new ParticipantTurnWatcher({ participantId: "user_1", settleMs: 500,
    setTimer: timers.setTimer, clearTimer: timers.clearTimer,
    onStart: () => events.push("start"), onTurn: () => events.push("turn") }).attach(speaking);
  speaking.emit("start", "user_1");
  speaking.emit("end", "user_1");
  watcher.close();
  assert.equal(timers.timers.size, 0);
  assert.equal(watcher.hasPendingTurn, false);
  assert.equal(speaking.listenerCount("start"), 0);
  assert.equal(speaking.listenerCount("end"), 0);
  assert.deepEqual(events, ["start"]);
});
