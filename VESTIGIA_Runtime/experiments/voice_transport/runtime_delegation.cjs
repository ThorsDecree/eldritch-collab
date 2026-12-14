"use strict";

const { RuntimeChannel } = require("./runtime_channel.cjs");
const { LiveDelegationCoordinator } = require("./delegation.cjs");

const ID = /^[A-Za-z0-9_.:-]{1,200}$/;
const CHANNEL_OPTIONS = new Set(["heartbeatMs", "leaseMs", "startupMs", "requestMs"]);

/**
 * Build an opt-in Live delegation factory around a host-supplied worker launcher.
 *
 * The launcher owns process selection and bootstrap policy. The trusted host
 * also supplies an exact-request reviewer; omitting one denies every request.
 * This composition adds no Discord connection or provider credentials.
 */
function createRuntimeDelegationFactory({ launchWorker, reviewRequest = () => false, onRuntimeResult = () => {},
  settleMs = 400, channelOptions = {}, onTelemetry = () => {} } = {}) {
  if (typeof launchWorker !== "function" || !Number.isInteger(settleMs) || settleMs < 0 || settleMs > 2000 ||
      typeof reviewRequest !== "function" || typeof onRuntimeResult !== "function" || typeof onTelemetry !== "function" ||
      !channelOptions || typeof channelOptions !== "object" || Array.isArray(channelOptions) ||
      Object.keys(channelOptions).some((key) => !CHANNEL_OPTIONS.has(key))) {
    throw new Error("invalid_runtime_delegation_factory");
  }

  return function createDelegation(options = {}) {
    const identity = {
      sessionId: options.sessionId,
      guildId: options.guildId,
      channelId: options.channelId,
      participantId: options.participantId,
      botId: options.botId,
    };
    const { send, isAuthorized, readMembers, onFailure, onRuntimeResult: sessionOnRuntimeResult = onRuntimeResult } = options;
    if (!Object.values(identity).every((value) => typeof value === "string" && ID.test(value)) ||
        identity.participantId === identity.botId ||
        ![send, isAuthorized, readMembers, onFailure, sessionOnRuntimeResult].every((callback) => typeof callback === "function")) {
      throw new Error("invalid_runtime_delegation_session");
    }

    let authorized = false;
    let members;
    try {
      authorized = isAuthorized() === true;
      members = readMembers();
    } catch {}
    if (!authorized || !Array.isArray(members) || members.length !== 2 || new Set(members).size !== 2 ||
        !members.includes(identity.participantId) || !members.includes(identity.botId)) {
      throw new Error("runtime_delegation_session_not_private");
    }

    const child = launchWorker({ identity: Object.freeze({ ...identity }) });
    if (!child || typeof child.kill !== "function" || typeof child.voiceBootstrapDigest !== "string" ||
        !/^[0-9a-f]{64}$/.test(child.voiceBootstrapDigest) ||
        (child.voiceReviewTimeoutMs !== undefined &&
          (!Number.isInteger(child.voiceReviewTimeoutMs) || child.voiceReviewTimeoutMs < 100 ||
            child.voiceReviewTimeoutMs > 30000))) {
      try { child?.kill?.(); } catch {}
      throw new Error("runtime_worker_bootstrap_digest_required");
    }

    let backend;
    let coordinator;
    let failedDuringConstruction = false;
    try {
      backend = new RuntimeChannel({
        child,
        identity,
        isAuthorized,
        readMembers,
        expectedBootstrapDigest: child.voiceBootstrapDigest,
        ...channelOptions,
        reviewRequest,
        reviewMs: Math.min(child.voiceReviewTimeoutMs ?? 8000, channelOptions.requestMs ?? 10000),
        onTelemetry,
        onFatal: (failureCode) => {
          failedDuringConstruction = true;
          const closeReason = failureCode === "worker_stop:budget_limit"
            ? "runtime_budget_limit" : "runtime_channel_failure";
          try { coordinator?.close(closeReason); } catch {}
          try { onFailure(failureCode); } catch {}
        },
      });
      coordinator = new LiveDelegationCoordinator({
        ...identity,
        backend,
        send,
        isAuthorized,
        onRuntimeResult: sessionOnRuntimeResult,
        onTelemetry,
        settleMs,
      });
      if (failedDuringConstruction || isAuthorized() !== true) {
        coordinator.close("runtime_channel_unavailable");
        throw new Error("runtime_channel_unavailable");
      }
      return coordinator;
    } catch (error) {
      try { coordinator?.close("runtime_channel_setup_failed"); } catch {}
      try { backend?.close(); } catch {}
      if (!backend) { try { child.kill(); } catch {} }
      throw error;
    }
  };
}

module.exports = { createRuntimeDelegationFactory };

