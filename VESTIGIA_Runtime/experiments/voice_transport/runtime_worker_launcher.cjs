"use strict";

const { spawn } = require("node:child_process");
const { createHash } = require("node:crypto");
const fs = require("node:fs");
const path = require("node:path");

const MAX_FRAME = 128 * 1024;
const ID = /^[A-Za-z0-9_.:-]{1,200}$/;
const CONSENT_KEYS = ["participation", "external_audio_processing", "backend_inference",
  "audit_retention", "transcript_retention", "room_history"];
const LIMIT_KEYS = ["duration_seconds", "max_delegations", "max_model_calls",
  "model_calls_per_delegation", "allowance_microusd", "voice_rate_microusd_per_minute",
  "voice_finalization_reserve_seconds", "per_model_call_microusd"];
const TARGET_KEYS = ["runtime_id", "home_path", "resident_id", "room_id"];

function isRecord(value) {
  return value !== null && typeof value === "object" && !Array.isArray(value) &&
    (Object.getPrototypeOf(value) === Object.prototype || Object.getPrototypeOf(value) === null);
}

function exactKeys(value, keys) {
  return isRecord(value) && Object.keys(value).sort().join(",") === [...keys].sort().join(",");
}

function copyJson(value, name) {
  let encoded;
  try { encoded = JSON.stringify(value); } catch { throw new Error(`invalid_${name}`); }
  if (typeof encoded !== "string") throw new Error(`invalid_${name}`);
  try { return JSON.parse(encoded); } catch { throw new Error(`invalid_${name}`); }
}

function inside(home, selected) {
  const relative = path.relative(home, selected);
  return relative === "" || (relative !== ".." && !relative.startsWith(`..${path.sep}`) && !path.isAbsolute(relative));
}

function validateLimits(limits) {
  if (!exactKeys(limits, LIMIT_KEYS) || Object.values(limits).some((value) =>
    !Number.isSafeInteger(value) || value < 1)) throw new Error("invalid_voice_limits");
  if (!(limits.duration_seconds <= 7200 && limits.max_delegations <= 100 &&
      limits.model_calls_per_delegation <= 4 && limits.model_calls_per_delegation <= limits.max_model_calls &&
      limits.max_model_calls <= 400 && limits.allowance_microusd <= 1_000_000_000 &&
      limits.voice_rate_microusd_per_minute <= 1_000_000_000 &&
      limits.voice_finalization_reserve_seconds <= 60 &&
      limits.per_model_call_microusd <= limits.allowance_microusd)) {
    throw new Error("invalid_voice_limits");
  }
  const voiceReserve = Math.ceil(limits.voice_rate_microusd_per_minute *
    (limits.duration_seconds + limits.voice_finalization_reserve_seconds) / 60);
  if (voiceReserve + limits.model_calls_per_delegation * limits.per_model_call_microusd >
      limits.allowance_microusd) throw new Error("voice_allowance_too_small");
}

function validateArchiveFiles(files) {
  if (!Array.isArray(files) || files.length < 1 || files.length > 32) {
    throw new Error("explicit_archive_file_grants_required");
  }
  const seen = new Set();
  for (const file of files) {
    if (!exactKeys(file, ["source", "path", "sha256"]) ||
        !["live", "snapshot"].includes(file.source) || typeof file.path !== "string" ||
        !file.path || file.path.length > 500 || file.path.includes("\\") || file.path.startsWith("/") ||
        file.path.split("/").some((part) => !part || part === "." || part === ".." || part.endsWith(" ") || part.endsWith(".")) ||
        typeof file.sha256 !== "string" || !/^[0-9a-f]{64}$/.test(file.sha256)) {
      throw new Error("invalid_archive_file_grant");
    }
    const key = `${file.source}\0${file.path}`;
    if (seen.has(key)) throw new Error("duplicate_archive_file_grant");
    seen.add(key);
  }
}

function minimalEnvironment(pythonExecutable) {
  const env = { PYTHONUTF8: "1", PYTHONIOENCODING: "utf-8" };
  const executableDirectory = path.dirname(pythonExecutable);
  if (process.platform === "win32") {
    const systemRoot = process.env.SystemRoot || process.env.SYSTEMROOT || "C:\\Windows";
    env.SYSTEMROOT = systemRoot;
    env.WINDIR = systemRoot;
    env.PATH = [executableDirectory, path.join(systemRoot, "System32")].join(path.delimiter);
    for (const key of ["TEMP", "TMP"]) {
      if (typeof process.env[key] === "string" && process.env[key]) env[key] = process.env[key];
    }
  } else {
    env.PATH = [executableDirectory, "/usr/bin", "/bin"].join(path.delimiter);
    if (typeof process.env.TMPDIR === "string" && process.env.TMPDIR) env.TMPDIR = process.env.TMPDIR;
  }
  return env;
}

function canonicalDirectory(value, name) {
  try {
    const resolved = fs.realpathSync(value);
    if (!fs.statSync(resolved).isDirectory()) throw new Error("not_directory");
    return resolved;
  } catch {
    throw new Error(`invalid_${name}`);
  }
}

function canonicalFile(value, name) {
  try {
    const resolved = fs.realpathSync(value);
    if (!fs.statSync(resolved).isFile()) throw new Error("not_file");
    return resolved;
  } catch {
    throw new Error(`invalid_${name}`);
  }
}

function createRuntimeWorkerLauncher({ pythonExecutable, runtimeTarget, runtimeRoot, envFile, consent, limits,
  archiveFiles, leaseSeconds = 2, reviewTimeoutMs = 8000 } = {}) {
  if (typeof pythonExecutable !== "string" || !path.isAbsolute(pythonExecutable) ||
      (runtimeRoot !== undefined && (typeof runtimeRoot !== "string" || !path.isAbsolute(runtimeRoot))) ||
      !exactKeys(runtimeTarget, TARGET_KEYS) ||
      ![runtimeTarget.runtime_id, runtimeTarget.resident_id, runtimeTarget.room_id].every((value) =>
        typeof value === "string" && ID.test(value)) ||
      typeof runtimeTarget.home_path !== "string" || !path.isAbsolute(runtimeTarget.home_path) ||
      typeof envFile !== "string" || !path.isAbsolute(envFile)) {
    throw new Error("explicit_runtime_worker_paths_required");
  }
  const target = copyJson(runtimeTarget, "runtime_target");
  target.home_path = canonicalDirectory(target.home_path, "runtime_home");
  const selectedRoot = canonicalDirectory(runtimeRoot === undefined ? target.home_path : runtimeRoot,
    "runtime_root");
  const selectedEnv = canonicalFile(envFile, "runtime_env_file");
  if (!inside(selectedRoot, target.home_path) || !inside(selectedRoot, selectedEnv)) {
    throw new Error("runtime_paths_outside_root");
  }
  if (!exactKeys(consent, CONSENT_KEYS) || Object.values(consent).some((value) => typeof value !== "boolean") ||
      consent.participation !== true || consent.external_audio_processing !== true ||
      consent.backend_inference !== true || consent.audit_retention !== true) {
    throw new Error("explicit_voice_consent_required");
  }
  const copiedConsent = copyJson(consent, "voice_consent");
  validateLimits(limits);
  validateArchiveFiles(archiveFiles);
  if ((typeof leaseSeconds !== "number" || !Number.isFinite(leaseSeconds) || leaseSeconds < 0.2 || leaseSeconds > 5) ||
      !Number.isInteger(reviewTimeoutMs) || reviewTimeoutMs < 100 || reviewTimeoutMs > 30000) {
    throw new Error("invalid_runtime_worker_bounds");
  }
  if (!fs.existsSync(path.join(__dirname, "runtime_worker.py"))) {
    throw new Error("runtime_worker_unavailable");
  }
  const workerPath = path.join(__dirname, "runtime_worker.py");
  const copiedLimits = copyJson(limits, "voice_limits");
  const copiedFiles = copyJson(archiveFiles, "archive_file_grants");
  const childEnv = minimalEnvironment(path.resolve(pythonExecutable));

  return function launchRuntimeWorker({ identity } = {}) {
    const identityKeys = ["sessionId", "guildId", "channelId", "participantId", "botId"];
    if (!exactKeys(identity, identityKeys) ||
        !identityKeys.every((key) => typeof identity[key] === "string" && ID.test(identity[key])) ||
        identity.participantId === identity.botId) throw new Error("invalid_runtime_worker_identity");
    const bootstrap = {
      type: "bootstrap",
      identity: copyJson(identity, "runtime_worker_identity"),
      runtime_target: target,
      runtime_root: selectedRoot,
      env_file: selectedEnv,
      consent: copiedConsent,
      limits: copiedLimits,
      archive_files: copiedFiles,
      lease_seconds: leaseSeconds,
      review_timeout_ms: reviewTimeoutMs,
    };
    const json = JSON.stringify(bootstrap);
    const frame = Buffer.from(`${json}\n`, "utf8");
    if (frame.length > MAX_FRAME) throw new Error("runtime_worker_bootstrap_too_large");
    const digest = createHash("sha256").update(frame.subarray(0, frame.length - 1)).digest("hex");
    const child = spawn(path.resolve(pythonExecutable), ["-I", "-B", "-u", workerPath], {
      cwd: target.home_path,
      env: childEnv,
      stdio: ["pipe", "pipe", "ignore"],
      windowsHide: true,
    });
    child.voiceBootstrapDigest = digest;
    child.voiceReviewTimeoutMs = reviewTimeoutMs;
    // Attach early listeners so a fast spawn failure cannot become an unhandled event.
    child.on("error", () => {});
    child.stdin.on("error", () => {});
    try { child.stdin.write(frame); }
    catch {
      try { child.kill(); } catch {}
      throw new Error("runtime_worker_bootstrap_failed");
    }
    return child;
  };
}

module.exports = { createRuntimeWorkerLauncher };
