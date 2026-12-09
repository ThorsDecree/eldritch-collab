"use strict";

const { RuntimeChannel } = require("./runtime_channel.cjs");
const { LiveDelegationCoordinator } = require("./delegation.cjs");

const ID = /^[A-Za-z0-9_.:-]{1,200}$/;
const CHANNEL_OPTIONS = new Set(["heartbeatMs", "leaseMs", "startupMs", "requestMs"]);

/**
 * Build an opt-in Live delegation factory around a host-supplied worker launcher.
 *
 * The launcher owns process selection and bootstrap policy. This composition
 * adds no Discord connection, Runtime route, consent, or provider credentials;
 * callers must supply those through the trusted Live host and worker launcher.
 */
function createRuntimeDelegationFactory({ launchWorker, settleMs = 400, channelOptions = {} } = {}) {
  if (typeof launchWorker !== "function" || !Number.isInteger(settleMs) || settleMs < 0 || settleMs > 2000 ||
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
    const { send, isAuthorized, readMembers, onFailure } = options;
    if (!Object.values(identity).every((value) => typeof value === "string" && ID.test(value)) ||
        identity.participantId === identity.botId ||
        ![send, isAuthorized, readMembers, onFailure].every((callback) => typeof callback === "function")) {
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
        !/^[0-9a-f]{64}$/.test(child.voiceBootstrapDigest)) {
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
        onFatal: () => {
          failedDuringConstruction = true;
          try { coordinator?.close("runtime_channel_failure"); } catch {}
          try { onFailure(); } catch {}
        },
      });
      coordinator = new LiveDelegationCoordinator({
        ...identity,
        backend,
        send,
        isAuthorized,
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
