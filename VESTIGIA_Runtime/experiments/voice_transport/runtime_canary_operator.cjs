"use strict";

const fs = require("node:fs");
const path = require("node:path");
const readline = require("node:readline/promises");
const { stdin, stdout } = require("node:process");
const { runLiveProbe } = require("./live_probe.cjs");
const { parseLiveArgs } = require("./live_policy.cjs");
const { buildLiveVoiceSessionSettings, validateVoiceProfile } = require("./voice_profile.cjs");
const { createRuntimeDelegationFactory } = require("./runtime_delegation.cjs");
const { createRuntimeWorkerLauncher } = require("./runtime_worker_launcher.cjs");

const CONFIG_KEYS = ["schemaVersion", "discord", "openai", "voice", "runtime", "session"];
const DISCORD_KEYS = ["guildId", "channelId", "inviteChannelId", "participantId", "residentBotId"];
const LEGACY_DISCORD_KEYS = ["botTokenFile"];
const OPENAI_KEYS = ["projectId"];
const VOICE_KEYS = ["profileFile", "bindingId"];
const RUNTIME_KEYS = ["pythonExecutable", "installRoot", "homePath", "envFile", "runtimeId",
  "residentId", "roomId", "archiveFiles", "limits", "leaseSeconds", "reviewTimeoutMs"];
const SESSION_KEYS = ["seconds", "budgetCents"];
const OPTIONAL_SESSION_KEYS = ["runtimeApprovalPolicy", "idleSeconds"];
const APPROVAL_POLICIES = new Set(["exact_digest", "one_request_per_session",
  "two_requests_per_session", "bounded_session"]);
const REVIEW_TIMEOUT_MARGIN_MS = 5000;
const MAX_RUNTIME_REQUEST_MS = 30000;
const MAX_REVIEW_TIMEOUT_MS = MAX_RUNTIME_REQUEST_MS - REVIEW_TIMEOUT_MARGIN_MS;
const IDLE_DEFAULT_SECONDS = 30;
const IDLE_MIN_SECONDS = 5;
const IDLE_MAX_SECONDS = 120;
const MAX_CANARY_SECONDS = 1200;
const MAX_CANARY_BUDGET_CENTS = 110;
const MAX_SESSION_REQUESTS = 90;
const LIMIT_KEYS = ["duration_seconds", "max_delegations", "max_model_calls",
  "model_calls_per_delegation", "allowance_microusd", "voice_rate_microusd_per_minute",
  "voice_finalization_reserve_seconds", "per_model_call_microusd"];
const ARCHIVE_KEYS = ["source", "path", "sha256"];
const DISCORD_ID = /^[0-9]{17,20}$/;
const RUNTIME_ID = /^[A-Za-z0-9_.:-]{1,200}$/;
const MAX_CONFIG_BYTES = 64 * 1024;
const RUNTIME_INSTRUCTIONS = "You are the spoken interface to the selected VESTIGIA Runtime for this private, one-participant session. Do not greet or speak when the session starts; remain silent until a participant speaks and the connected Runtime returns a result. For each user request, use the client delegation and wait for that Runtime result before speaking. In the first Runtime-backed reply, briefly identify the speech as AI-generated. Speak the Runtime result faithfully and naturally; do not add facts, claim personal experiences, or imply that human delivery has been verified. If the Runtime reports that the resident withdrew consent or stopped the session, do not speak again.";

function sessionGrantRequestLimit(policy, limits = null) {
  if (policy === "one_request_per_session") return 1;
  if (policy === "two_requests_per_session") return 2;
  if (policy === "bounded_session" && Number.isSafeInteger(limits?.max_delegations) &&
      limits.max_delegations >= 1 && limits.max_delegations <= MAX_SESSION_REQUESTS) {
    return limits.max_delegations;
  }
  return 0;
}

function fail(code) {
  const error = new Error(code);
  error.code = code;
  throw error;
}

function isRecord(value) {
  return value !== null && typeof value === "object" && !Array.isArray(value) &&
    (Object.getPrototypeOf(value) === Object.prototype || Object.getPrototypeOf(value) === null);
}

function exactKeys(value, keys, code) {
  if (!isRecord(value) || Object.keys(value).sort().join(",") !== [...keys].sort().join(",")) fail(code);
}

function exactKeysWithOptional(value, requiredKeys, optionalKeys, code) {
  if (!isRecord(value)) fail(code);
  const allowed = new Set([...requiredKeys, ...optionalKeys]);
  const actual = Object.keys(value);
  if (requiredKeys.some((key) => !Object.hasOwn(value, key)) || actual.some((key) => !allowed.has(key))) fail(code);
}

function requireText(value, code, max = 4096) {
  if (typeof value !== "string" || !value.trim() || value.length > max || value.includes("\0")) fail(code);
  return value.trim();
}

function readUtf8(filePath, maxBytes, code) {
  let bytes;
  try { bytes = fs.readFileSync(filePath); } catch { fail(code); }
  if (bytes.length > maxBytes) fail(code);
  try { return new TextDecoder("utf-8", { fatal: true }).decode(bytes).replace(/^\uFEFF/, ""); }
  catch { fail(code); }
}

function resolveConfiguredPath(configDir, value, code, kind) {
  const selected = requireText(value, code);
  let resolved;
  try {
    resolved = fs.realpathSync(path.resolve(configDir, selected));
    const stat = fs.statSync(resolved);
    if (kind === "directory" ? !stat.isDirectory() : !stat.isFile()) fail(code);
  } catch { fail(code); }
  return resolved;
}

function inside(root, selected) {
  const relative = path.relative(root, selected);
  return relative === "" || (relative !== ".." && !relative.startsWith(`..${path.sep}`) && !path.isAbsolute(relative));
}

function readRuntimeEnvSecret(envPath, key, code, pattern) {
  const text = readUtf8(envPath, 2 * 1024 * 1024, "runtime_env_unreadable");
  const values = [];
  for (const line of text.split(/\r?\n/)) {
    const match = line.match(/^\s*(?:export\s+)?([A-Z0-9_]+)\s*=\s*(.*?)\s*$/);
    if (!match || match[1] !== key) continue;
    let value = match[2];
    if (value.startsWith("\"") || value.startsWith("'")) {
      const quote = value[0];
      const end = value.indexOf(quote, 1);
      if (end < 0 || !/^(?:\s+#.*)?$/.test(value.slice(end + 1))) fail(code);
      value = value.slice(1, end);
    } else value = value.replace(/\s+#.*$/, "").trim();
    values.push(value);
  }
  if (values.length !== 1 || !pattern.test(values[0])) fail(code);
  return values[0];
}

function validateArchiveFiles(files) {
  if (!Array.isArray(files) || files.length < 1 || files.length > 32) fail("explicit_archive_file_grants_required");
  const seen = new Set();
  for (const item of files) {
    exactKeys(item, ARCHIVE_KEYS, "invalid_archive_file_grant");
    if (!["live", "snapshot"].includes(item.source) || typeof item.path !== "string" || !item.path ||
        item.path.length > 500 || item.path.includes("\\") || item.path.startsWith("/") ||
        item.path.split("/").some((part) => !part || part === "." || part === ".." ||
          part.endsWith(" ") || part.endsWith(".")) || !/^[0-9a-f]{64}$/.test(item.sha256)) {
      fail("invalid_archive_file_grant");
    }
    const key = `${item.source}\0${item.path}`;
    if (seen.has(key)) fail("duplicate_archive_file_grant");
    seen.add(key);
  }
}

function validateSessionLimits(limits, seconds, budgetCents, runtimeApprovalPolicy) {
  exactKeys(limits, LIMIT_KEYS, "invalid_voice_limits");
  if (Object.values(limits).some((value) => !Number.isSafeInteger(value) || value < 1) ||
      limits.duration_seconds !== seconds || seconds > MAX_CANARY_SECONDS ||
      limits.max_delegations > MAX_SESSION_REQUESTS || limits.max_model_calls > MAX_SESSION_REQUESTS ||
      limits.model_calls_per_delegation > 2 ||
      limits.model_calls_per_delegation > limits.max_model_calls ||
      limits.allowance_microusd > budgetCents * 10_000 ||
      limits.voice_rate_microusd_per_minute > 50_000 ||
      limits.voice_finalization_reserve_seconds > 10 || limits.per_model_call_microusd > 2_000) {
    fail("voice_limits_exceed_canary_bounds");
  }
  const sessionGrantLimit = sessionGrantRequestLimit(runtimeApprovalPolicy, limits);
  if (sessionGrantLimit > 0 &&
      (limits.max_delegations !== sessionGrantLimit || limits.max_model_calls !== sessionGrantLimit ||
       limits.model_calls_per_delegation !== 1)) {
    fail(sessionGrantLimit === 1 ? "session_grant_requires_single_runtime_request" :
      sessionGrantLimit === 2 ? "session_grant_requires_two_runtime_requests" :
        "session_grant_requires_bounded_runtime_requests");
  }
  const reservedVoice = Math.ceil(limits.voice_rate_microusd_per_minute *
    (seconds + limits.voice_finalization_reserve_seconds) / 60);
  if (reservedVoice + limits.max_model_calls * limits.per_model_call_microusd >
      limits.allowance_microusd) fail("voice_allowance_too_small");
}

function buildRuntimeVoiceSettings(profilePath, bindingId, residentId) {
  let profile;
  try { profile = JSON.parse(readUtf8(profilePath, 65536, "voice_profile_unreadable")); }
  catch (error) { if (error?.code) throw error; fail("invalid_voice_profile_json"); }
  try { validateVoiceProfile(profile); } catch { fail("invalid_voice_profile"); }
  if (profile.residentId !== residentId || profile.authorship.state === "awaiting_resident") {
    fail("voice_profile_resident_or_authorship_mismatch");
  }
  let settings;
  try { settings = buildLiveVoiceSessionSettings(profile, bindingId, RUNTIME_INSTRUCTIONS); }
  catch { fail("voice_profile_binding_unavailable"); }
  if (settings.model !== "gpt-live-1.1") fail("unsupported_canary_live_model");
  return settings;
}

function prepareCanary(configPath) {
  let configFile;
  try { configFile = fs.realpathSync(path.resolve(requireText(configPath, "operator_config_unreadable"))); }
  catch { fail("operator_config_unreadable"); }
  const configDir = path.dirname(configFile);
  let config;
  try { config = JSON.parse(readUtf8(configFile, MAX_CONFIG_BYTES, "operator_config_unreadable")); }
  catch (error) { if (error?.code) throw error; fail("invalid_operator_config_json"); }
  exactKeys(config, CONFIG_KEYS, "invalid_operator_config_shape");
  if (config.schemaVersion !== 1) fail("unsupported_operator_config_version");
  exactKeysWithOptional(config.discord, DISCORD_KEYS, LEGACY_DISCORD_KEYS, "invalid_discord_config");
  exactKeys(config.openai, OPENAI_KEYS, "invalid_openai_config");
  exactKeys(config.voice, VOICE_KEYS, "invalid_voice_config");
  exactKeys(config.runtime, RUNTIME_KEYS, "invalid_runtime_config");
  exactKeysWithOptional(config.session, SESSION_KEYS, OPTIONAL_SESSION_KEYS, "invalid_session_config");

  for (const key of ["guildId", "channelId", "inviteChannelId", "participantId", "residentBotId"]) {
    if (!DISCORD_ID.test(config.discord[key] || "")) fail("invalid_discord_identity");
  }
  const projectId = requireText(config.openai.projectId, "invalid_openai_project_id", 256);
  if (!/^proj_[A-Za-z0-9_-]{8,128}$/.test(projectId)) fail("invalid_openai_project_id");
  const seconds = config.session.seconds, budgetCents = config.session.budgetCents;
  const runtimeApprovalPolicy = Object.hasOwn(config.session, "runtimeApprovalPolicy")
    ? config.session.runtimeApprovalPolicy
    : "exact_digest";
  const idleSeconds = Object.hasOwn(config.session, "idleSeconds")
    ? config.session.idleSeconds
    : Math.max(IDLE_MIN_SECONDS, Math.min(IDLE_DEFAULT_SECONDS, seconds));
  if (!APPROVAL_POLICIES.has(runtimeApprovalPolicy)) fail("invalid_runtime_approval_policy");
  if (!Number.isSafeInteger(seconds) || seconds < 1 || seconds > MAX_CANARY_SECONDS ||
      !Number.isSafeInteger(budgetCents) || budgetCents < 1 || budgetCents > MAX_CANARY_BUDGET_CENTS ||
      !Number.isSafeInteger(idleSeconds) || idleSeconds < IDLE_MIN_SECONDS || idleSeconds > IDLE_MAX_SECONDS ||
      (seconds + 5) * 5 / 60 > budgetCents) fail("invalid_canary_session_bounds");

  const runtime = config.runtime;
  if (![runtime.runtimeId, runtime.residentId, runtime.roomId].every((value) =>
    typeof value === "string" && RUNTIME_ID.test(value)) || runtime.runtimeId.toLowerCase() === "default") {
    fail("invalid_runtime_identity");
  }
  const pythonExecutable = resolveConfiguredPath(configDir, runtime.pythonExecutable, "runtime_python_unavailable", "file");
  const installRoot = resolveConfiguredPath(configDir, runtime.installRoot, "runtime_install_root_unavailable", "directory");
  const homePath = resolveConfiguredPath(configDir, runtime.homePath, "runtime_home_unavailable", "directory");
  const envFile = resolveConfiguredPath(configDir, runtime.envFile, "runtime_env_unavailable", "file");
  if (!inside(installRoot, homePath) || !inside(installRoot, envFile)) fail("runtime_paths_outside_install_root");
  const profilePath = resolveConfiguredPath(configDir, config.voice.profileFile, "voice_profile_unreadable", "file");
  const apiKey = readRuntimeEnvSecret(envFile, "OPENAI_API_KEY", "runtime_api_key_unavailable", /^[A-Za-z0-9._-]{20,512}$/);
  const discordToken = readRuntimeEnvSecret(envFile, "DISCORD_BOT_TOKEN", "discord_token_unavailable", /^[A-Za-z0-9._=-]{30,512}$/);
  const liveSessionSettings = buildRuntimeVoiceSettings(profilePath,
    requireText(config.voice.bindingId, "invalid_voice_binding_id", 128), runtime.residentId);
  validateArchiveFiles(runtime.archiveFiles);
  validateSessionLimits(runtime.limits, seconds, budgetCents, runtimeApprovalPolicy);
  const sessionGrantLimit = sessionGrantRequestLimit(runtimeApprovalPolicy, runtime.limits);
  if (typeof runtime.leaseSeconds !== "number" || !Number.isFinite(runtime.leaseSeconds) ||
      runtime.leaseSeconds < 0.2 || runtime.leaseSeconds > 5 ||
      !Number.isInteger(runtime.reviewTimeoutMs) || runtime.reviewTimeoutMs < 100 ||
      runtime.reviewTimeoutMs > MAX_REVIEW_TIMEOUT_MS) fail("invalid_runtime_worker_bounds");

  return {
    config, configDir, projectId, seconds, budgetCents, idleSeconds, runtimeApprovalPolicy, sessionGrantLimit, apiKey, discordToken,
    liveSessionSettings, profilePath, pythonExecutable, installRoot, homePath, envFile,
  };
}

function buildRuntimeChannelOptions(reviewTimeoutMs) {
  if (!Number.isInteger(reviewTimeoutMs) || reviewTimeoutMs < 100 ||
      reviewTimeoutMs > MAX_RUNTIME_REQUEST_MS - REVIEW_TIMEOUT_MARGIN_MS) {
    fail("invalid_runtime_worker_bounds");
  }
  return {
    startupMs: 12000,
    requestMs: Math.min(MAX_RUNTIME_REQUEST_MS, reviewTimeoutMs + REVIEW_TIMEOUT_MARGIN_MS),
  };
}

function createCanaryReviewer({ policy, runtime, rl, write }) {
  if (!APPROVAL_POLICIES.has(policy)) fail("invalid_runtime_approval_policy");
  let reviewedRequests = 0;
  let approvedRequests = 0;
  let sessionGrantRequestsUsed = 0;
  const sessionGrantLimit = sessionGrantRequestLimit(policy, runtime.limits);
  const reviewOutcomes = [];

  const reviewRequest = async (preview, { signal } = {}) => {
    if (signal?.aborted || !preview || typeof preview.sha256 !== "string" ||
        !/^[0-9a-f]{64}$/.test(preview.sha256)) return false;
    reviewedRequests++;
    const outcome = { delegationId: preview.delegation_id, turnId: preview.turn_id, decision: "pending" };
    reviewOutcomes.push(outcome);

    if (sessionGrantLimit > 0) {
      if (sessionGrantRequestsUsed >= sessionGrantLimit) {
        outcome.decision = "session_grant_exhausted";
        return false;
      }
      sessionGrantRequestsUsed++;
      const scopeMatches = preview.scope?.resident_id === runtime.residentId &&
        preview.scope?.room_id === runtime.roomId;
      if (!scopeMatches) {
        sessionGrantRequestsUsed = sessionGrantLimit;
        outcome.decision = "session_grant_target_mismatch";
        return false;
      }
      if (signal?.aborted) {
        outcome.decision = "cancelled";
        return false;
      }
      outcome.decision = "approved_session_grant";
      approvedRequests++;
      return true;
    }

    write("\nExact Runtime request for approval (shown in memory; this host does not save it):\n");
    write(`${JSON.stringify(preview, null, 2)}\n`);
    try {
      const approval = await rl.question(`Type APPROVE ${preview.sha256} to send this exact request: `, { signal });
      const matchesDigest = approval.trim() === `APPROVE ${preview.sha256}`;
      const approved = matchesDigest && !signal?.aborted;
      outcome.decision = signal?.aborted ? "cancelled" : (matchesDigest ? "approved" : "denied");
      if (approved) approvedRequests++;
      return approved;
    } catch {
      outcome.decision = signal?.aborted ? "cancelled" : "unavailable";
      return false;
    }
  };

  return {
    reviewRequest,
    stats: () => ({ reviewedRequests, approvedRequests,
      reviewOutcomes: reviewOutcomes.map((outcome) => ({ ...outcome })) }),
  };
}

function createLiveOptions(prepared) {
  const { config, seconds, budgetCents, profilePath } = prepared;
  return parseLiveArgs([
    "--guild", config.discord.guildId,
    "--channel", config.discord.channelId,
    "--participant", config.discord.participantId,
    "--seconds", String(seconds),
    "--budget-cents", String(budgetCents),
    "--consent", "--external-consent",
    "--voice-profile", profilePath,
    "--voice-binding", config.voice.bindingId,
  ]);
}

async function runPreparedCanary(prepared, {
  runLive = runLiveProbe,
  createInterface = readline.createInterface,
  write = (chunk) => stdout.write(chunk),
  sessionConsent = null,
  discordClient = null,
  consentSignal = null,
  onParticipantActivity = null,
  onSessionStarted = null,
  onTelemetry = () => {},
} = {}) {
  const rl = sessionConsent ? null : createInterface({ input: stdin, output: stdout, terminal: true });
  try {
    const runtime = prepared.config.runtime;
    const sessionGrantLimit = prepared.sessionGrantLimit;
    const sessionGrant = sessionGrantLimit > 0;
    if (sessionConsent && (!sessionGrant || sessionConsent.accepted !== true ||
        typeof sessionConsent.invitationId !== "string" ||
        !/^vinvite_[A-Za-z0-9_-]{8,128}$/.test(sessionConsent.invitationId) ||
        sessionConsent.guildId !== prepared.config.discord.guildId ||
        sessionConsent.voiceChannelId !== prepared.config.discord.channelId ||
        sessionConsent.participantId !== prepared.config.discord.participantId ||
        sessionConsent.residentId !== runtime.residentId ||
        sessionConsent.roomId !== runtime.roomId ||
        (Object.hasOwn(sessionConsent, "retainTranscriptAndRoomHistory") &&
          typeof sessionConsent.retainTranscriptAndRoomHistory !== "boolean"))) {
      fail("invitation_session_consent_scope_mismatch");
    }
    if (sessionConsent) {
      try { onTelemetry("canary_started", {
        retentionEnabled: sessionConsent.retainTranscriptAndRoomHistory === true,
        requestLimit: sessionGrantLimit,
        modelCallLimit: runtime.limits.max_model_calls,
        sessionSeconds: prepared.seconds,
        approvalPolicy: prepared.runtimeApprovalPolicy,
      }); } catch {}
      write(`Discord consent accepted for invitation ${sessionConsent.invitationId}; ` +
        `authorizing at most ${sessionGrantLimit} Runtime requests for ${prepared.seconds} seconds.\n`);
    }
    const requestCountPhrase = sessionGrantLimit === 1 ? "ONE" :
      `UP TO ${sessionGrantLimit === 2 ? "TWO" : sessionGrantLimit}`;
    const consentPhrase = sessionGrant
      ? `I CONSENT TO LIVE VOICE TEST AND APPROVE ${requestCountPhrase} RUNTIME REQUEST${sessionGrantLimit === 1 ? "" : "S"}`
      : "I CONSENT TO LIVE VOICE TEST";
    if (!sessionConsent) write("\nLIVE CANARY CONSENT\n" +
      `The configured resident bot will join the private voice channel for up to ${prepared.seconds} seconds. ` +
      "Your microphone audio goes to OpenAI Live; approved Runtime requests go to the provider configured in the selected Runtime. " +
      "The saved AI-generated voice will speak Runtime replies. Runtime transcript and room-history persistence are disabled; " +
      "session audit metadata is enabled. The provider may retain data under its own controls: store:false is not Zero Data Retention. " +
      `The selected Runtime target is ${runtime.runtimeId} / ${runtime.residentId} / ${runtime.roomId}. ` +
      (sessionGrant
        ? `This consent authorizes at most ${sessionGrantLimit} Runtime request${sessionGrantLimit === 1 ? "" : "s"} for spoken turns, using each turn's Live transcript and the selected Runtime context; no per-request preview or digest prompt will be shown. Runtime limits are restricted to ${sessionGrantLimit} delegations and ${sessionGrantLimit} model calls, with one model call per request. `
        : "Each Runtime request will be shown in memory and needs its own exact-digest approval. ") +
      `The estimated ceiling is ${prepared.budgetCents} cents, not a provider-side guarantee. You can withdraw consent with Ctrl+C.\n` +
      `Type ${consentPhrase} to proceed; anything else cancels.\n`);
    if (!sessionConsent) {
      const answer = await rl.question("> ");
      if (answer.trim() !== consentPhrase) {
        return { started: false, reason: "consent_not_given" };
      }
    }

    const config = prepared.config;
    const consent = {
      participation: true,
      external_audio_processing: true,
      backend_inference: true,
      audit_retention: true,
      transcript_retention: sessionConsent?.retainTranscriptAndRoomHistory === true,
      room_history: sessionConsent?.retainTranscriptAndRoomHistory === true,
    };
    const launchWorker = createRuntimeWorkerLauncher({
      pythonExecutable: prepared.pythonExecutable,
      runtimeTarget: {
        runtime_id: config.runtime.runtimeId,
        home_path: prepared.homePath,
        resident_id: config.runtime.residentId,
        room_id: config.runtime.roomId,
      },
      runtimeRoot: prepared.installRoot,
      envFile: prepared.envFile,
      consent,
      limits: config.runtime.limits,
      archiveFiles: config.runtime.archiveFiles,
      leaseSeconds: config.runtime.leaseSeconds,
      reviewTimeoutMs: config.runtime.reviewTimeoutMs,
    });
    let workerLaunches = 0;
    const reviewer = createCanaryReviewer({ policy: prepared.runtimeApprovalPolicy,
      runtime: config.runtime, rl, write });
    const createDelegation = createRuntimeDelegationFactory({
      launchWorker(args) { workerLaunches++; return launchWorker(args); },
      reviewRequest: reviewer.reviewRequest,
      channelOptions: buildRuntimeChannelOptions(config.runtime.reviewTimeoutMs),
      onTelemetry,
    });
    const options = createLiveOptions(prepared);
    const result = await runLive(options, prepared.discordToken, prepared.apiKey, {
      liveSessionSettings: prepared.liveSessionSettings,
      openaiProjectId: prepared.projectId,
      createDelegation,
      consentSignal,
      client: discordClient,
      onParticipantActivity,
      onSessionStarted,
      onTelemetry,
      log: (message) => write(`${message}\n`),
    });
    return {
      started: result.started,
      reason: result.reason,
      finalized: result.finalized,
      usageSeconds: result.latestUsageSeconds,
      estimatedUsageCents: result.latestUsageSeconds === null ? null :
        Number((result.latestUsageSeconds * 5 / 60).toFixed(3)),
      heardByParticipant: result.deliveryEvidence?.heardByParticipant ?? "unknown",
      voiceEvidence: {
        clientDelegationsObserved: result.diagnostics?.providerEventCounts?.clientDelegations ?? 0,
        providerEventCounts: result.diagnostics?.providerEventCounts ?? {},
        commentaryAppends: result.deliveryEvidence?.commentaryAppends ?? null,
        delegations: result.deliveryEvidence?.delegations ?? [],
        runtimePlaybackGateOpen: result.diagnostics?.runtimePlaybackGateOpen ?? false,
        suppressedOutputChunks: result.diagnostics?.suppressedOutputChunks ?? 0,
        voiceTransport: result.diagnostics?.voiceTransport ?? {},
        playbackTrace: result.diagnostics?.playbackTrace ?? [],
      },
      providerErrorCode: result.errorCode ?? null,
      localErrors: Array.isArray(result.localErrors) ? result.localErrors.slice(0, 4) : [],
      runtimeWorkerShutdown: result.runtimeWorkerShutdown,
      ...reviewer.stats(),
      workerLaunches,
    };
  } finally {
    rl?.close();
  }
}

function parseOperatorArgs(args) {
  if (args.length !== 3 || args[0] !== "--config" || !args[1] ||
      !["--preflight", "--start"].includes(args[2])) fail("usage: --config <local-json> --preflight|--start");
  return { configPath: args[1], mode: args[2] };
}

async function main(args = process.argv.slice(2)) {
  let parsed;
  try { parsed = parseOperatorArgs(args); }
  catch (error) { console.error(error.code || "invalid_operator_arguments"); process.exitCode = 2; return; }
  let prepared;
  try { prepared = prepareCanary(parsed.configPath); }
  catch (error) { console.error(error.code || "canary_preflight_failed"); process.exitCode = 2; return; }
  if (parsed.mode === "--preflight") {
    console.log("Canary preflight passed. Private profile binding, credentials, Runtime paths, limits, and explicit Archive grants are present; no Discord or OpenAI session was started.");
    return;
  }
  if (!stdin.isTTY || !stdout.isTTY) {
    console.error("interactive_terminal_required");
    process.exitCode = 2;
    return;
  }
  try {
    const result = await runPreparedCanary(prepared);
    console.log(`Canary summary: ${JSON.stringify(result)}`);
    const shutdown = result.runtimeWorkerShutdown;
    const workerDrained = shutdown === null ||
      (shutdown?.ack?.bridge_closed === true && shutdown?.ack?.delegations_drained === true &&
       shutdown?.timedOut === false && shutdown?.childExited === true && shutdown?.childClosed === true);
    if (result.reason !== "consent_not_given" && (!result.started || !result.finalized || !workerDrained ||
        result.workerLaunches < 1 || result.approvedRequests < 1 ||
        !["duration_limit", "operator_cancelled", "consent_withdrawn", "budget_allowance",
          "runtime_budget_limit"].includes(result.reason))) {
      process.exitCode = 1;
    }
  } catch {
    console.error("live_canary_failed");
    process.exitCode = 1;
  }
}

if (require.main === module) main();
module.exports = { main, parseOperatorArgs, prepareCanary, runPreparedCanary,
  buildRuntimeChannelOptions, createCanaryReviewer };
