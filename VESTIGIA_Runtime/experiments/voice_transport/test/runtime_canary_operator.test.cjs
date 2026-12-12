"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { profileDigest } = require("../voice_profile.cjs");
const { prepareCanary, runPreparedCanary, parseOperatorArgs } = require("../runtime_canary_operator.cjs");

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
      participantId: "100000000000000003", botTokenFile },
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
  assert.equal(prepared.homePath, item.config.runtime.homePath);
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
  assert.deepEqual(result.voiceEvidence.playbackTrace,
    [{ event: "runtime_audio_suppressed", elapsedMs: 12, playbackGateOpen: false }]);
  assert.deepEqual(result.reviewOutcomes, []);
});

test("operator requires an explicit start or preflight mode", () => {
  assert.throws(() => parseOperatorArgs(["--config", "runtime-canary.local.json"]), /usage:/);
  assert.deepEqual(parseOperatorArgs(["--config", "runtime-canary.local.json", "--preflight"]),
    { configPath: "runtime-canary.local.json", mode: "--preflight" });
});
