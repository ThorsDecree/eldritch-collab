"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { profileDigest } = require("../voice_profile.cjs");
const { prepareCanary, runPreparedCanary, parseOperatorArgs,
  buildRuntimeChannelOptions, createCanaryReviewer } = require("../runtime_canary_operator.cjs");

function fixture(t) {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "voice-canary-operator-"));
  t.after(() => {
    const resolved = path.resolve(root);
    const boundary = path.resolve(os.tmpdir()) + path.sep;
    assert.ok(resolved.toLowerCase().startsWith(boundary.toLowerCase()));
    assert.ok(path.basename(resolved).startsWith("voice-canary-operator-"));
    fs.rmSync(resolved, { recursive: true, force: true });
  });

  const installRoot = path.join(root, "runtime");
  const homePath = path.join(installRoot, "homes", "fixture");
  fs.mkdirSync(homePath, { recursive: true });
  const envFile = path.join(installRoot, ".env");
  fs.writeFileSync(envFile,
    "OPENAI_API_KEY=\"sk-proj-fixture_01234567890123456789\" # fixture only\n", "utf8");
  const botTokenFile = path.join(root, "discord-token.txt");
  fs.writeFileSync(botTokenFile, "discord-fixture-token-012345678901234567890123456789", "utf8");

  const profile = {
    schemaVersion: 1,
    profileId: "voice-profile-fixture",
    residentId: "fixture-resident",
    revision: 1,
    displayName: "Synthetic Fixture Voice",
    voiceDescription: "Synthetic adult voice for operator preflight tests.",
    scriptHint: "Synthetic opening line.",
    auditionPassage: null,
    promptAuthoring: { mode: "written", controls: null },
    authorship: { state: "resident_authored", authorId: "fixture-resident",
      authoredAt: "2026-12-11T00:00:00Z" },
    providerBindings: [],
  };
  profile.providerBindings.push({ bindingId: "fixture-binding", provider: "openai",
    apiFamily: "gpt-live", sessionModel: "gpt-live-1.1", voiceId: "voice_fixture",
    profileRevision: 1, profileSha256: profileDigest(profile), status: "active",
    boundAt: "2026-12-11T00:00:00Z" });
  const profileFile = path.join(root, "voice-profile.local.json");
  fs.writeFileSync(profileFile, JSON.stringify(profile), "utf8");

  const config = {
    schemaVersion: 1,
    discord: { guildId: "100000000000000001", channelId: "100000000000000002",
      inviteChannelId: "100000000000000004", participantId: "100000000000000003",
      residentBotId: "100000000000000005", botTokenFile },
    openai: { projectId: "proj_fixture_12345678" },
    voice: { profileFile, bindingId: "fixture-binding" },
    runtime: {
      pythonExecutable: process.execPath,
      installRoot,
      homePath,
      envFile,
      runtimeId: "fixture-runtime",
      residentId: "fixture-resident",
      roomId: "fixture-room",
      archiveFiles: [{ source: "snapshot", path: "Shared/fixture.md", sha256: "f".repeat(64) }],
      limits: { duration_seconds: 20, max_delegations: 2, max_model_calls: 2,
        model_calls_per_delegation: 1, allowance_microusd: 30000,
        voice_rate_microusd_per_minute: 50000, voice_finalization_reserve_seconds: 5,
        per_model_call_microusd: 1000 },
      leaseSeconds: 1,
      reviewTimeoutMs: 8000,
    },
    session: { seconds: 20, budgetCents: 3 },
  };
  const configPath = path.join(root, "runtime-canary.local.json");
  fs.writeFileSync(configPath, JSON.stringify(config), "utf8");
  return { root, config, configPath, envFile, profileFile };
}

test("preflight validates a private, profile-bound Runtime canary without connecting", (t) => {
  const item = fixture(t);
  const prepared = prepareCanary(item.configPath);
  assert.equal(prepared.liveSessionSettings.audio.output.voice.id, "voice_fixture");
  assert.equal(prepared.liveSessionSettings.model, "gpt-live-1.1");
  assert.match(prepared.liveSessionSettings.instructions, /Do not greet or speak when the session starts/);
  assert.match(prepared.liveSessionSettings.instructions, /first Runtime-backed reply/);
  assert.doesNotMatch(prepared.liveSessionSettings.instructions, /first spoken reply/);
  assert.equal(prepared.seconds, 20);
  assert.equal(prepared.budgetCents, 3);
  assert.equal(prepared.runtimeApprovalPolicy, "exact_digest");
  assert.equal(prepared.homePath, item.config.runtime.homePath);
});

test("preflight accepts the authorized 40-second, four-cent session ceiling", (t) => {
  const item = fixture(t);
  item.config.session = { seconds: 40, budgetCents: 4,
    runtimeApprovalPolicy: "one_request_per_session" };
  item.config.runtime.limits = { ...item.config.runtime.limits,
    duration_seconds: 40, max_delegations: 1, max_model_calls: 1,
    allowance_microusd: 40000 };
  fs.writeFileSync(item.configPath, JSON.stringify(item.config), "utf8");
  const prepared = prepareCanary(item.configPath);
  assert.equal(prepared.seconds, 40);
  assert.equal(prepared.budgetCents, 4);
  assert.equal(prepared.runtimeApprovalPolicy, "one_request_per_session");
});

test("preflight accepts the 20-minute, 110-cent bounded session ceiling", (t) => {
  const item = fixture(t);
  item.config.session = { seconds: 1200, budgetCents: 110,
    runtimeApprovalPolicy: "bounded_session" };
  item.config.runtime.limits = { ...item.config.runtime.limits,
    duration_seconds: 1200, max_delegations: 90, max_model_calls: 90,
    model_calls_per_delegation: 1, allowance_microusd: 1100000,
    voice_finalization_reserve_seconds: 5 };
  fs.writeFileSync(item.configPath, JSON.stringify(item.config), "utf8");
  const prepared = prepareCanary(item.configPath);
  assert.equal(prepared.seconds, 1200);
  assert.equal(prepared.budgetCents, 110);
  assert.equal(prepared.runtimeApprovalPolicy, "bounded_session");
  assert.equal(prepared.sessionGrantLimit, 90);

  item.config.runtime.limits.max_model_calls = 89;
  fs.writeFileSync(item.configPath, JSON.stringify(item.config), "utf8");
  assert.throws(() => prepareCanary(item.configPath), /session_grant_requires_bounded_runtime_requests/);
});

test("preflight rejects an explicit null approval policy instead of treating it as the default", (t) => {
  const item = fixture(t);
  item.config.session.runtimeApprovalPolicy = null;
  fs.writeFileSync(item.configPath, JSON.stringify(item.config), "utf8");
  assert.throws(() => prepareCanary(item.configPath), /invalid_runtime_approval_policy/);
});

test("session-scoped approval requires exactly one Runtime delegation and model call", (t) => {
  const item = fixture(t);
  item.config.session.runtimeApprovalPolicy = "one_request_per_session";
  fs.writeFileSync(item.configPath, JSON.stringify(item.config), "utf8");
  assert.throws(() => prepareCanary(item.configPath), /session_grant_requires_single_runtime_request/);
});

test("one-request session grant approves one matching target without printing or prompting on the preview", async (t) => {
  const runtime = fixture(t).config.runtime;
  const output = [];
  let prompted = 0;
  const reviewer = createCanaryReviewer({
    policy: "one_request_per_session",
    runtime,
    rl: { async question() { prompted++; return ""; } },
    write: (chunk) => output.push(chunk),
  });
  const preview = { sha256: "a".repeat(64), delegation_id: "delegation-1", turn_id: "turn-1",
    scope: { resident_id: runtime.residentId, room_id: runtime.roomId },
    messages: [{ role: "user", content: "private turn content" }] };
  const signal = new AbortController().signal;
  assert.equal(await reviewer.reviewRequest(preview, { signal }), true);
  assert.equal(await reviewer.reviewRequest({ ...preview, delegation_id: "delegation-2" }, { signal }), false);
  assert.equal(prompted, 0);
  assert.equal(output.join(""), "");
  assert.deepEqual(reviewer.stats().reviewOutcomes.map((entry) => entry.decision),
    ["approved_session_grant", "session_grant_exhausted"]);
  assert.equal(reviewer.stats().approvedRequests, 1);
});

test("two-request session grant approves exactly two matching turns without exposing previews", async (t) => {
  const runtime = fixture(t).config.runtime;
  const output = [];
  let prompted = 0;
  const reviewer = createCanaryReviewer({
    policy: "two_requests_per_session",
    runtime,
    rl: { async question() { prompted++; return ""; } },
    write: (chunk) => output.push(chunk),
  });
  const signal = new AbortController().signal;
  const request = (index) => ({ sha256: String(index).repeat(64),
    delegation_id: `delegation-${index}`, turn_id: `turn-${index}`,
    scope: { resident_id: runtime.residentId, room_id: runtime.roomId },
    messages: [{ role: "user", content: `private turn ${index}` }] });
  assert.equal(await reviewer.reviewRequest(request(1), { signal }), true);
  assert.equal(await reviewer.reviewRequest(request(2), { signal }), true);
  assert.equal(await reviewer.reviewRequest(request(3), { signal }), false);
  assert.equal(prompted, 0);
  assert.equal(output.join(""), "");
  assert.deepEqual(reviewer.stats().reviewOutcomes.map((entry) => entry.decision),
    ["approved_session_grant", "approved_session_grant", "session_grant_exhausted"]);
  assert.equal(reviewer.stats().approvedRequests, 2);
});

test("a target mismatch revokes the remaining two-request session grant", async (t) => {
  const runtime = fixture(t).config.runtime;
  const reviewer = createCanaryReviewer({ policy: "two_requests_per_session", runtime,
    rl: { async question() { throw new Error("must not prompt"); } }, write() {} });
  const preview = { sha256: "d".repeat(64), delegation_id: "delegation-1", turn_id: "turn-1",
    scope: { resident_id: "other-resident", room_id: runtime.roomId } };
  const signal = new AbortController().signal;
  assert.equal(await reviewer.reviewRequest(preview, { signal }), false);
  assert.equal(reviewer.stats().reviewOutcomes[0].decision, "session_grant_target_mismatch");
  assert.equal(await reviewer.reviewRequest({ ...preview, scope: {
    resident_id: runtime.residentId, room_id: runtime.roomId,
  } }, { signal }), false);
  assert.equal(reviewer.stats().reviewOutcomes[1].decision, "session_grant_exhausted");
});

test("session-scoped approval is consumed and denied when the Runtime target differs", async (t) => {
  const runtime = fixture(t).config.runtime;
  const reviewer = createCanaryReviewer({ policy: "one_request_per_session", runtime,
    rl: { async question() { throw new Error("must not prompt"); } }, write() {} });
  const preview = { sha256: "b".repeat(64), delegation_id: "delegation-1", turn_id: "turn-1",
    scope: { resident_id: "other-resident", room_id: runtime.roomId } };
  assert.equal(await reviewer.reviewRequest(preview, { signal: new AbortController().signal }), false);
  assert.equal(reviewer.stats().reviewOutcomes[0].decision, "session_grant_target_mismatch");
  assert.equal(await reviewer.reviewRequest({ ...preview, scope: {
    resident_id: runtime.residentId, room_id: runtime.roomId,
  } }, { signal: new AbortController().signal }), false);
  assert.equal(reviewer.stats().reviewOutcomes[1].decision, "session_grant_exhausted");
});

test("exact-digest review remains the default policy", async (t) => {
  const runtime = fixture(t).config.runtime;
  const digest = "c".repeat(64), prompts = [], output = [];
  const reviewer = createCanaryReviewer({ policy: "exact_digest", runtime,
    rl: { async question(prompt) { prompts.push(prompt); return `APPROVE ${digest}`; } },
    write: (chunk) => output.push(chunk) });
  assert.equal(await reviewer.reviewRequest({ sha256: digest, delegation_id: "delegation-1",
    turn_id: "turn-1", messages: [{ role: "user", content: "private" }] },
  { signal: new AbortController().signal }), true);
  assert.match(prompts[0], new RegExp(digest));
  assert.match(output.join(""), /private/);
  assert.equal(reviewer.stats().reviewOutcomes[0].decision, "approved");
});

test("Runtime request timeout leaves five seconds beyond the reviewer timeout", () => {
  assert.deepEqual(buildRuntimeChannelOptions(8000), { startupMs: 12000, requestMs: 13000 });
  assert.deepEqual(buildRuntimeChannelOptions(15000), { startupMs: 12000, requestMs: 20000 });
  assert.throws(() => buildRuntimeChannelOptions(30000), /invalid_runtime_worker_bounds/);
});

test("preflight rejects an env file outside the selected Runtime installation root", (t) => {
  const item = fixture(t);
  const externalEnv = path.join(item.root, "outside.env");
  fs.writeFileSync(externalEnv, "OPENAI_API_KEY=sk-proj-fixture_01234567890123456789\n", "utf8");
  item.config.runtime.envFile = externalEnv;
  fs.writeFileSync(item.configPath, JSON.stringify(item.config), "utf8");
  assert.throws(() => prepareCanary(item.configPath), /runtime_paths_outside_install_root/);
});

test("declining current consent does not call the Live runner", async (t) => {
  const prepared = prepareCanary(fixture(t).configPath);
  let liveCalls = 0;
  const result = await runPreparedCanary(prepared, {
    createInterface: () => ({ question: async () => "no", close() {} }),
    write() {},
    async runLive() { liveCalls++; throw new Error("must not start"); },
  });
  assert.deepEqual(result, { started: false, reason: "consent_not_given" });
  assert.equal(liveCalls, 0);
});

test("session-grant mode requires its distinct consent phrase before starting Live", async (t) => {
  const item = fixture(t);
  item.config.session.runtimeApprovalPolicy = "one_request_per_session";
  item.config.runtime.limits.max_delegations = 1;
  item.config.runtime.limits.max_model_calls = 1;
  fs.writeFileSync(item.configPath, JSON.stringify(item.config), "utf8");
  const prepared = prepareCanary(item.configPath);
  const output = [];
  let liveCalls = 0;
  const result = await runPreparedCanary(prepared, {
    createInterface: () => ({ question: async () => "I CONSENT TO LIVE VOICE TEST", close() {} }),
    write: (chunk) => output.push(chunk),
    async runLive() { liveCalls++; throw new Error("must not start"); },
  });
  assert.deepEqual(result, { started: false, reason: "consent_not_given" });
  assert.equal(liveCalls, 0);
  assert.match(output.join(""), /APPROVE ONE RUNTIME REQUEST/);
  assert.match(output.join(""), /fixture-runtime \/ fixture-resident \/ fixture-room/);
});

test("bounded session grant requires its explicit consent phrase", async (t) => {
  const item = fixture(t);
  item.config.session = { seconds: 1200, budgetCents: 110, idleSeconds: 120,
    runtimeApprovalPolicy: "bounded_session" };
  item.config.runtime.limits = { ...item.config.runtime.limits, duration_seconds: 1200,
    max_delegations: 90, max_model_calls: 90, allowance_microusd: 1100000 };
  fs.writeFileSync(item.configPath, JSON.stringify(item.config), "utf8");
  const prepared = prepareCanary(item.configPath);
  const output = [];
  let liveCalls = 0;
  const result = await runPreparedCanary(prepared, {
    createInterface: () => ({ question: async () => "I CONSENT TO LIVE VOICE TEST", close() {} }),
    write: (chunk) => output.push(chunk),
    async runLive() { liveCalls++; throw new Error("must not start"); },
  });
  assert.deepEqual(result, { started: false, reason: "consent_not_given" });
  assert.equal(liveCalls, 0);
  assert.match(output.join(""), /APPROVE UP TO 90 RUNTIME REQUESTS/);
  assert.match(output.join(""), /no per-request preview or digest prompt will be shown/);
  assert.match(output.join(""), /at most 90 Runtime requests/);
});

test("canary summary preserves bounded transport and provider error codes", async (t) => {
  const prepared = prepareCanary(fixture(t).configPath);
  const localErrors = [
    { stage: "discord_receive_stream", name: "Error", code: "ERR_STREAM_PREMATURE_CLOSE" },
  ];
  const result = await runPreparedCanary(prepared, {
    createInterface: () => ({
      question: async () => "I CONSENT TO LIVE VOICE TEST",
      close() {},
    }),
    write() {},
    async runLive() {
      return {
        started: true,
        reason: "receive_error",
        finalized: true,
        latestUsageSeconds: 6,
        errorCode: null,
        localErrors,
        deliveryEvidence: { heardByParticipant: "unknown" },
        diagnostics: {
          providerEventCounts: { clientDelegations: 1, inputTranscriptFragments: 1 },
          runtimePlaybackGateOpen: false,
          suppressedOutputChunks: 2,
          playbackTrace: [{ event: "runtime_audio_suppressed", elapsedMs: 12, playbackGateOpen: false }],
        },
        runtimeWorkerShutdown: { ack: null, timedOut: true, childExited: false, childClosed: false },
      };
    },
  });
  assert.equal(result.providerErrorCode, null);
  assert.deepEqual(result.localErrors, localErrors);
  assert.deepEqual(result.voiceEvidence.delegations, []);
  assert.equal(result.voiceEvidence.clientDelegationsObserved, 1);
  assert.equal(result.voiceEvidence.providerEventCounts.inputTranscriptFragments, 1);
  assert.equal(result.voiceEvidence.runtimePlaybackGateOpen, false);
  assert.equal(result.voiceEvidence.suppressedOutputChunks, 2);
  assert.deepEqual(result.voiceEvidence.voiceTransport, {});
  assert.deepEqual(result.voiceEvidence.playbackTrace,
    [{ event: "runtime_audio_suppressed", elapsedMs: 12, playbackGateOpen: false }]);
  assert.deepEqual(result.reviewOutcomes, []);
});

test("operator requires an explicit start or preflight mode", () => {
  assert.throws(() => parseOperatorArgs(["--config", "runtime-canary.local.json"]), /usage:/);
  assert.deepEqual(parseOperatorArgs(["--config", "runtime-canary.local.json", "--preflight"]),
    { configPath: "runtime-canary.local.json", mode: "--preflight" });
});
