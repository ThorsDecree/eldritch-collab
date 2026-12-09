"use strict";
// Run separately from the Node-only suite; this requires the Runtime Python dependencies.
const test = require("node:test");
const assert = require("node:assert/strict");
const { spawnSync } = require("node:child_process");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { LiveDelegationCoordinator } = require("../delegation.cjs");
const { RuntimeChannel } = require("../runtime_channel.cjs");
const { launchSyntheticWorker } = require("./fixture_worker_launcher.cjs");

const python = process.env.VOICE_BRIDGE_TEST_PYTHON || "python";
const identity = { sessionId: "session-1", guildId: "guild-1", channelId: "channel-1",
  participantId: "human-1", botId: "bot-1" };
const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const env = Object.fromEntries(["SYSTEMROOT", "WINDIR", "TEMP", "TMP", "PATH"]
  .filter((key) => process.env[key]).map((key) => [key, process.env[key]]));
env.PYTHONUNBUFFERED = "1";

async function until(predicate, description, timeout = 12000) {
  const end = Date.now() + timeout;
  while (!predicate()) {
    if (Date.now() >= end) throw new Error(`Timed out waiting for ${description}`);
    await wait(20);
  }
}

function inspect(root) {
  const script = `import json,pathlib,sqlite3,sys
p=pathlib.Path(sys.argv[1])/'home'/'memory'/'continuity.db'
c=sqlite3.connect(p)
tables={row[0] for row in c.execute("select name from sqlite_master where type='table'")}
turns=c.execute('select interface,content,metadata_json from turns').fetchall()
evidence=next((row for row in turns if row[0]=='voice_evidence'),None)
context=(pathlib.Path(sys.argv[1])/'provider-context.json').read_text(encoding='utf-8') if (pathlib.Path(sys.argv[1])/'provider-context.json').exists() else ''
print(json.dumps({'claims':c.execute('select status from voice_delegation_claims').fetchall(),
'turns':len(turns), 'evidence_content':evidence[1] if evidence else None,
'evidence_metadata':json.loads(evidence[2]) if evidence else None,
'has_evidence_index':'voice_evidence_events' in tables,
'evidence_events':c.execute('select count(*) from voice_evidence_events').fetchone()[0] if 'voice_evidence_events' in tables else 0,
'current_input_occurrences':context.count('Find the lantern'),
'reserved':c.execute('select reserved_model_calls from voice_session_governor').fetchone()[0],
'receipts':c.execute('select count(*) from house_receipts').fetchone()[0]}))`;
  const result = spawnSync(python, ["-c", script, root], { env, encoding: "utf8", timeout: 10000 });
  assert.equal(result.status, 0, "could not inspect the disposable fixture database");
  return JSON.parse(result.stdout);
}

function setup(t, mode = "normal", consent) {
  const tmp = fs.realpathSync(os.tmpdir());
  const root = fs.mkdtempSync(path.join(tmp, "voice-bridge-fixture-"));
  const child = launchSyntheticWorker({ root, mode, identity, pythonPath: python, consent });
  const state = { active: true, members: ["human-1", "bot-1"], sends: [], failures: 0 };
  let coordinator;
  const isAuthorized = () => state.active && state.members.length === 2 &&
    state.members.includes("human-1") && state.members.includes("bot-1");
  const channel = new RuntimeChannel({ child, identity, isAuthorized, readMembers: () => state.members,
    onFatal: () => { state.failures++; state.active = false; coordinator?.close("bridge_failure"); },
    startupMs: 12000, requestMs: 10000, expectedBootstrapDigest: child.voiceBootstrapDigest });
  coordinator = new LiveDelegationCoordinator({ ...identity, backend: channel, isAuthorized,
    send: (event) => state.sends.push(event), settleMs: 1 });
  t.after(async () => {
    state.active = false;
    coordinator.close("test_complete");
    if (child.exitCode === null && child.signalCode === null) {
      await until(() => child.exitCode !== null || child.signalCode !== null, "fixture exit", 3000);
    }
    const resolved = path.resolve(root), boundary = path.resolve(tmp) + path.sep;
    assert.ok(resolved.toLowerCase().startsWith(boundary.toLowerCase()));
    assert.ok(path.basename(resolved).startsWith("voice-bridge-fixture-"));
    fs.rmSync(resolved, { recursive: true, force: true });
  });
  return { child, root, state, channel, coordinator };
}

function delegate(coordinator) {
  coordinator.handle({ type: "session.input_transcript.delta", event_id: "event-1",
    delta: "Find the lantern", start_ms: 10, end_ms: 100 });
  coordinator.handle({ type: "session.output_transcript.delta", event_id: "event-out-1",
    delta: "The synthetic light is blue.", start_ms: 110, end_ms: 140 });
  coordinator.handle({ type: "session.delegation.created", offset_ms: 150,
    delegation: { id: "delegation-1", target: "client" } });
}

test("private pipes carry a synthetic delegation through the actual Runtime tool loop", async (t) => {
  const { child, root, state, channel, coordinator } = setup(t);
  delegate(coordinator);
  await until(() => state.sends.length > 0 || !state.active, "fixture result");
  assert.equal(state.active, true);
  assert.equal(state.sends.length, 1);
  assert.equal(state.sends[0].type, "session.commentary.append");
  assert.equal(state.sends[0].content, "The synthetic lantern is blue.");
  delegate(coordinator);
  await wait(100);
  const db = inspect(root);
  assert.deepEqual(db.claims, [["completed"]]);
  assert.equal(db.reserved, 2);
  assert.equal(db.turns, 1);
  assert.equal(db.has_evidence_index, true);
  assert.equal(db.evidence_events, 2);
  assert.equal(db.current_input_occurrences, 1);
  assert.match(db.evidence_content, /automatically transcribed and provisional/);
  assert.match(db.evidence_content, /provider-generated speech transcript; audience delivery unknown/);
  assert.equal(db.evidence_metadata.delivery, "unknown");
  assert.equal(db.evidence_metadata.audio_retained, false);
  assert.ok(db.receipts >= 1);
  assert.equal(state.sends.length, 1);
  coordinator.close("test_complete");
  await until(() => channel.shutdownAck !== null, "worker shutdown acknowledgement");
  assert.deepEqual(channel.shutdownAck, { bridge_closed: true, delegations_drained: true });
  await until(() => child.exitCode !== null || child.signalCode !== null, "orderly worker exit");
});

test("transcript persistence remains off unless both optional consents are present", async (t) => {
  for (const consent of [
    { transcript_retention: false, room_history: true },
    { transcript_retention: true, room_history: false },
  ]) {
    await t.test(JSON.stringify(consent), async (subtest) => {
      const { root, state, coordinator } = setup(subtest, "normal", consent);
      delegate(coordinator);
      await until(() => state.sends.length > 0 || !state.active, "fixture result");
      assert.equal(state.active, true);
      const db = inspect(root);
      assert.equal(db.turns, 0);
      assert.equal(db.has_evidence_index, false);
      assert.equal(db.evidence_events, 0);
    });
  }
});

test("an observed entrant suppresses an in-flight result and leaves an uncertain claim", async (t) => {
  const { child, root, state, coordinator, channel } = setup(t, "hold");
  delegate(coordinator);
  await until(() => fs.existsSync(path.join(root, "provider-entered")) || !state.active, "fixture provider entry");
  assert.equal(state.active, true);
  state.members.push("entrant");
  state.active = false;
  coordinator.close("membership_changed");
  await until(() => child.exitCode !== null || child.signalCode !== null, "worker exit", 3000);
  assert.equal(channel.closed, true);
  assert.deepEqual(state.sends, []);
  assert.deepEqual(channel.shutdownAck, { bridge_closed: true, delegations_drained: false });
  const db = inspect(root);
  assert.deepEqual(db.claims, [["claimed"]]);
  assert.equal(db.turns, 0);
});

test("worker loss stops the channel and never replays its in-flight claim", async (t) => {
  const { child, root, state, coordinator, channel } = setup(t, "hold");
  delegate(coordinator);
  await until(() => fs.existsSync(path.join(root, "provider-entered")) || !state.active, "fixture provider entry");
  assert.equal(state.active, true);
  child.kill();
  await until(() => channel.closed, "worker-loss shutdown", 3000);
  assert.equal(state.active, false);
  assert.deepEqual(state.sends, []);
  assert.deepEqual(inspect(root).claims, [["claimed"]]);
});

test("loss of the parent-to-worker pipe closes an active session", async (t) => {
  const { child, root, state, coordinator, channel } = setup(t, "hold");
  delegate(coordinator);
  await until(() => fs.existsSync(path.join(root, "provider-entered")) || !state.active, "fixture provider entry");
  assert.equal(state.active, true);
  child.stdin.destroy();
  await until(() => channel.closed, "pipe-loss shutdown", 3000);
  assert.equal(state.active, false);
  assert.deepEqual(state.sends, []);
  await until(() => child.exitCode !== null || child.signalCode !== null, "worker exit", 3000);
  assert.deepEqual(inspect(root).claims, [["claimed"]]);
});
