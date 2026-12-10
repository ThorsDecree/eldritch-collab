"use strict";

// Test-only launcher for the synthetic Python worker. It does not start a
// resident Runtime, provider, Discord connection, or Live session.
const { spawn } = require("node:child_process");
const crypto = require("node:crypto");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const ID = /^[A-Za-z0-9_.:-]{1,200}$/;
const MAX_BOOTSTRAP = 8 * 1024;
const IDENTITY_KEYS = ["sessionId", "guildId", "channelId", "participantId", "botId"];
const ENV_KEYS = ["SYSTEMROOT", "WINDIR", "TEMP", "TMP", "PATH"];
const SYNTHETIC_SESSION_POLICY = {
  consent: {
    participation: true,
    external_audio_processing: true,
    backend_inference: true,
    audit_retention: true,
    transcript_retention: true,
    room_history: true,
  },
  limits: {
    duration_seconds: 15,
    max_delegations: 2,
    max_model_calls: 4,
    model_calls_per_delegation: 2,
    allowance_microusd: 5000,
    voice_rate_microusd_per_minute: 1200,
    voice_finalization_reserve_seconds: 20,
    per_model_call_microusd: 1000,
  },
  archive_files: [{
    source: "live",
    path: "Shared/lantern.md",
    sha256: "5ca7bd890ea89477f903b4aae7a1c6a6e4be4009e779e058c1b894a54eb8f740",
  }],
};

function canonicalJson(value) {
  if (Array.isArray(value)) return `[${value.map(canonicalJson).join(",")}]`;
  if (value && typeof value === "object") {
    return `{${Object.keys(value).sort().map((key) =>
      `${JSON.stringify(key)}:${canonicalJson(value[key])}`).join(",")}}`;
  }
  return JSON.stringify(value);
}

function launchSyntheticWorker({ root, mode = "normal", identity, consent = {}, pythonPath =
  process.env.VOICE_BRIDGE_TEST_PYTHON || "python" } = {}) {
  if (typeof root !== "string" || !["normal", "hold"].includes(mode) ||
      typeof pythonPath !== "string" || !pythonPath.trim() || pythonPath.length > 1024 ||
      /[\0\r\n]/.test(pythonPath)) {
    throw new Error("invalid_synthetic_worker_configuration");
  }
  if (!identity || Object.keys(identity).length !== IDENTITY_KEYS.length ||
      !IDENTITY_KEYS.every((key) => typeof identity[key] === "string" && ID.test(identity[key])) ||
      identity.participantId === identity.botId) {
    throw new Error("invalid_synthetic_worker_identity");
  }
  const consentKeys = Object.keys(SYNTHETIC_SESSION_POLICY.consent);
  if (!consent || typeof consent !== "object" || Array.isArray(consent) ||
      Object.keys(consent).some((key) => !consentKeys.includes(key))) {
    throw new Error("invalid_synthetic_worker_consent");
  }
  const consentPayload = { ...SYNTHETIC_SESSION_POLICY.consent, ...consent };
  if (consentKeys.some((key) => typeof consentPayload[key] !== "boolean") ||
      ["participation", "external_audio_processing", "backend_inference", "audit_retention"]
        .some((key) => consentPayload[key] !== true)) {
    throw new Error("invalid_synthetic_worker_consent");
  }

  let temporaryRoot;
  let fixtureRoot;
  let worker;
  try {
    temporaryRoot = fs.realpathSync(os.tmpdir());
    fixtureRoot = fs.realpathSync(root);
    worker = fs.realpathSync(path.join(__dirname, "fixtures", "voice_bridge_worker.py"));
    const relative = path.relative(temporaryRoot, fixtureRoot);
    if (!fs.statSync(fixtureRoot).isDirectory() || path.isAbsolute(relative) ||
        relative.startsWith(`..${path.sep}`) || relative === ".." ||
        path.dirname(fixtureRoot).toLowerCase() !== temporaryRoot.toLowerCase() ||
        !path.basename(fixtureRoot).startsWith("voice-bridge-fixture-") ||
        !worker.toLowerCase().startsWith(`${path.resolve(__dirname).toLowerCase()}${path.sep}`)) {
      throw new Error("fixture_path_outside_boundary");
    }
  } catch {
    throw new Error("invalid_synthetic_worker_paths");
  }

  const descriptor = {
    type: "initialize",
    root: fixtureRoot,
    mode,
    identity,
    runtime_target: {
      runtime_id: "synthetic-fixture",
      home_path: path.join(fixtureRoot, "home"),
      resident_id: "fixture-resident",
      room_id: "voice-fixture",
    },
    session_policy: { ...SYNTHETIC_SESSION_POLICY, consent: consentPayload },
  };
  const bootstrapDigest = crypto.createHash("sha256").update(canonicalJson(descriptor), "utf8").digest("hex");
  const bootstrap = Buffer.from(JSON.stringify({ ...descriptor, bootstrap_digest: bootstrapDigest }) + "\n", "utf8");
  if (bootstrap.length > MAX_BOOTSTRAP) throw new Error("synthetic_worker_bootstrap_too_large");

  const env = Object.fromEntries(ENV_KEYS.filter((key) => process.env[key])
    .map((key) => [key, process.env[key]]));
  const child = spawn(pythonPath, ["-u", worker], {
    cwd: temporaryRoot,
    env,
    shell: false,
    windowsHide: true,
    stdio: ["pipe", "pipe", "ignore"],
  });
  child.voiceBootstrapDigest = bootstrapDigest;
  // The channel attaches its own failure handlers immediately after this
  // function returns. Keep early spawn/pipe errors handled if bootstrap fails.
  child.on("error", () => {});
  child.stdin.on("error", () => {});
  try {
    if (!child.stdin.write(bootstrap)) throw new Error("synthetic_worker_bootstrap_backpressure");
  } catch {
    try { child.kill(); } catch {}
    throw new Error("synthetic_worker_bootstrap_failed");
  }
  return child;
}

module.exports = { launchSyntheticWorker };

