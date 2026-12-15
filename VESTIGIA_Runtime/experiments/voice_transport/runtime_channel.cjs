"use strict";

// A caller supplies an already-started, private child process and trusted
// transport callbacks. This module does not launch or enable a live Runtime.
const { performance } = require("node:perf_hooks");
const { TextDecoder } = require("node:util");

const ID = /^[A-Za-z0-9_.:-]{1,200}$/;
const MAX_FRAME = 128 * 1024;
const WORKER_STARTUP_STAGES = [
  "module_ready",
  "bootstrap_received",
  "bootstrap_parsed",
  "runtime_initializing",
  "runtime_home_initializing",
  "runtime_config_loaded",
  "runtime_contract_initializing",
  "runtime_contract_ready",
  "runtime_database_initializing",
  "runtime_database_ready",
  "runtime_services_initializing",
  "runtime_bell_observatory_ready",
  "runtime_memory_service_ready",
  "runtime_curator_initializing",
  "runtime_curator_ready",
  "runtime_images_initializing",
  "runtime_image_database_initializing",
  "runtime_image_schema_initializing",
  "runtime_image_schema_ready",
  "runtime_image_cards_syncing",
  "runtime_image_cards_synced",
  "runtime_image_jobs_cleanup_initializing",
  "runtime_image_jobs_cleanup_ready",
  "runtime_image_database_ready",
  "runtime_image_index_initializing",
  "runtime_image_index_ready",
  "runtime_images_ready",
  "runtime_house_initializing",
  "runtime_house_ready",
  "runtime_context_initializing",
  "runtime_context_ready",
  "runtime_token_counter_ready",
  "runtime_model_approval_ready",
  "runtime_services_ready",
  "runtime_provider_initializing",
  "runtime_provider_ready",
  "runtime_core_ready",
  "runtime_home_initialized",
  "runtime_initialized"
];
const PREVIEW_KEYS = ["cache_breakpoint", "delegation_id", "endpoint", "messages", "metadata_json",
  "model", "model_route", "provider", "scope", "sha256", "turn_id"];
const SCOPE_KEYS = ["channel_id", "guild_id", "participant_id", "provider", "resident_id", "room_id", "session_id"];
const REQUEST_STAGES = new Set([
  "target_precheck", "input_validation", "evidence_snapshot", "governor_claim", "draft_preparation",
  "request_review", "request_review_denied", "model_completion", "history_persistence", "governor_finish", "audience_lease_check",
  "session_authorization_check", "target_postcheck", "result_ready", "result_send",
]);

class RuntimeChannel {
  constructor({ child, identity, isAuthorized, readMembers, onFatal, heartbeatMs = 250,
    leaseMs = 1800, startupMs = 15000, requestMs = 10000, shutdownMs = 1800,
    expectedBootstrapDigest, reviewRequest = () => false, reviewMs = Math.min(8000, requestMs),
    onTelemetry = () => {} }) {
    const keys = ["sessionId", "guildId", "channelId", "participantId", "botId"];
    if (!identity || Object.keys(identity).length !== keys.length ||
        !keys.every((key) => typeof identity[key] === "string" && ID.test(identity[key])) ||
        identity.participantId === identity.botId || !child?.stdin || !child?.stdout ||
        typeof child.on !== "function" || typeof child.kill !== "function" ||
        ![isAuthorized, readMembers, onFatal].every((fn) => typeof fn === "function") ||
        typeof reviewRequest !== "function" || typeof onTelemetry !== "function" ||
        typeof expectedBootstrapDigest !== "string" || !/^[0-9a-f]{64}$/.test(expectedBootstrapDigest) ||
        !Number.isInteger(heartbeatMs) || heartbeatMs < 50 || heartbeatMs > 1000 ||
        !Number.isInteger(leaseMs) || leaseMs < heartbeatMs * 2 || leaseMs > 2000 ||
        !Number.isInteger(startupMs) || startupMs < leaseMs || startupMs > 30000 ||
        !Number.isInteger(requestMs) || requestMs < 100 || requestMs > 30000 ||
        !Number.isInteger(reviewMs) || reviewMs < 100 || reviewMs > requestMs ||
        !Number.isInteger(shutdownMs) || shutdownMs < 100 || shutdownMs > 5000) {
      throw new Error("invalid_runtime_channel");
    }
    this.child = child;
    this.identity = Object.freeze({ ...identity });
    this.isAuthorized = isAuthorized;
    this.readMembers = readMembers;
    this.onFatal = onFatal;
    this.leaseMs = leaseMs;
    this.requestMs = requestMs;
    this.shutdownMs = shutdownMs;
    this.reviewRequest = reviewRequest;
    this.onTelemetry = onTelemetry;
    this.reviewMs = reviewMs;
    this.expectedBootstrapDigest = expectedBootstrapDigest;
    this.readOnly = true;
    this.persistsTranscripts = false;
    this.closed = false;
    this.closing = false;
    this.childExited = false;
    this.childClosed = false;
    this.shutdownAck = null;
    this.shutdownTimedOut = false;
    this.shutdownTimer = null;
    this.shutdownSettled = false;
    this.shutdownResult = null;
    this.failureCode = null;
    this.shutdownPromise = new Promise((resolve) => { this.resolveShutdown = resolve; });
    this.startedAt = performance.now();
    this.ready = false;
    this.hello = false;
    this.workerStage = null;
    this.workerStages = [];
    this.workerStageTimings = [];
    this.readyElapsedMs = null;
    this.busy = false;
    this.sequence = 0;
    this.requestId = 0;
    this.pendingLease = null;
    this.lastLeaseSent = null;
    this.pending = null;
    this.pendingReview = null;
    this.lastReviewId = 0;
    this.backpressureSince = null;
    this.buffer = Buffer.alloc(0);
    this.readyPromise = new Promise((resolve, reject) => { this.resolveReady = resolve; this.rejectReady = reject; });
    // A channel may fail before the coordinator submits a request.
    this.readyPromise.catch(() => {});
    child.stdout.on("data", (chunk) => this._data(chunk));
    child.stdout.on("error", () => this._fail("worker_stdout_error"));
    child.stdout.on("end", () => this._fail("worker_stdout_ended"));
    child.stdin.on("error", () => this._fail("worker_stdin_error"));
    child.stdin.on("close", () => this._fail("worker_stdin_closed"));
    child.stdin.on("drain", () => { this.backpressureSince = null; });
    child.on("error", () => this._fail("worker_process_error"));
    child.on("exit", () => {
      this.childExited = true;
      if (!this.closing) this._fail("worker_exited_unexpectedly");
    });
    child.on("close", () => {
      this.childExited = true;
      this.childClosed = true;
      clearTimeout(this.shutdownTimer);
      if (this.closing) this._finishShutdown();
      else this._fail("worker_closed_unexpectedly");
    });
    this.startupTimer = setTimeout(() => this._fail("worker_startup_timeout"), startupMs);
    this.heartbeatTimer = setInterval(() => this._heartbeat(), heartbeatMs);
    this._heartbeat();
  }

  _current() {
    try { return !this.closed && this.isAuthorized() === true; } catch { return false; }
  }

  _leaseCurrent() {
    return this._current() && this.lastLeaseSent !== null &&
      performance.now() - this.lastLeaseSent < this.leaseMs && this._allowedMembers() !== null;
  }

  _allowedMembers() {
    try {
      const members = this.readMembers();
      if (Array.isArray(members) && members.length === 2 && new Set(members).size === 2 &&
          members.includes(this.identity.participantId) && members.includes(this.identity.botId)) {
        return [...members];
      }
    } catch {}
    return null;
  }

  _write(message) {
    try {
      const frame = Buffer.from(JSON.stringify(message) + "\n", "utf8");
      if (this.closed || frame.length > MAX_FRAME || this.backpressureSince !== null) {
        this._fail();
        return false;
      }
      if (!this.child.stdin.write(frame)) this.backpressureSince = performance.now();
      return true;
    } catch { this._fail(); return false; }
  }

  _heartbeat() {
    if (this.closed) return;
    if (!this._current()) return this._fail();
    const now = performance.now();
    if (!this.hello) return;
    if (this.pendingLease) {
      if (now - this.pendingLease.sent >= this.leaseMs) this._fail();
      return;
    }
    if (this.backpressureSince !== null) {
      if (now - this.backpressureSince >= this.leaseMs) this._fail();
      return;
    }
    if (this.lastLeaseSent !== null && now - this.lastLeaseSent >= this.leaseMs) return this._fail();
    const members = this._allowedMembers();
    if (members === null) return this._fail();
    const sequence = ++this.sequence;
    this.pendingLease = { sequence, sent: now };
    this._write({ type: "lease", sequence, identity: this.identity, members });
  }

  _data(chunk) {
    if (this.closing && this.shutdownAck !== null) return;
    if (this.closed && !this.closing) return;
    if (!Buffer.isBuffer(chunk)) return this._fail();
    if (chunk.length > MAX_FRAME * 2) {
      if (this.closing) { this.buffer = Buffer.alloc(0); return; }
      return this._fail();
    }
    this.buffer = Buffer.concat([this.buffer, chunk]);
    let newline;
    while ((newline = this.buffer.indexOf(10)) !== -1) {
      const line = this.buffer.subarray(0, newline);
      this.buffer = this.buffer.subarray(newline + 1);
      if (line.length > MAX_FRAME) {
        if (this.closing) { this.buffer = Buffer.alloc(0); return; }
        return this._fail();
      }
      let message;
      try { message = JSON.parse(new TextDecoder("utf-8", { fatal: true }).decode(line)); }
      catch { return this._fail("invalid_worker_frame"); }
      if (!this._message(message)) return;
    }
    if (this.buffer.length > MAX_FRAME) {
      if (this.closing) { this.buffer = Buffer.alloc(0); return; }
      return this._fail();
    }
  }

  _message(message) {
    if (!message || typeof message !== "object" || Array.isArray(message)) {
      this._fail("invalid_worker_message"); return false;
    }
    const keys = Object.keys(message).sort().join(",");
    if (this.closing) {
      if (!this.shutdownTimedOut && this.shutdownAck === null && message.type === "shutdown_ack" &&
          keys === "bridge_closed,delegations_drained,type" &&
          typeof message.bridge_closed === "boolean" && typeof message.delegations_drained === "boolean") {
        this.shutdownAck = { bridge_closed: message.bridge_closed,
          delegations_drained: message.delegations_drained };
      }
      // A closing worker cannot resume the channel. Ignore late results and
      // lease traffic while still accepting its bounded shutdown receipt.
      return true;
    }
    if (message.type === "hello" && keys === "bootstrap_digest,type" &&
        message.bootstrap_digest === this.expectedBootstrapDigest && !this.hello) {
      this.hello = true;
      this._telemetry("runtime_worker_hello", {
        elapsedMs: Math.max(0, Math.round(performance.now() - this.startedAt)),
      });
      this._heartbeat();
      return !this.closed;
    }
    if (message.type === "worker_stage" && keys === "stage,type" && !this.hello &&
        WORKER_STARTUP_STAGES.includes(message.stage)) {
      const stageIndex = WORKER_STARTUP_STAGES.indexOf(message.stage);
      const previousIndex = this.workerStage === null ? -1 : WORKER_STARTUP_STAGES.indexOf(this.workerStage);
      if (stageIndex <= previousIndex) { this._fail("worker_stage_invalid"); return false; }
      this.workerStage = message.stage;
      this.workerStages.push(message.stage);
      this.workerStageTimings.push({ stage: message.stage,
        elapsedMs: Math.max(0, Math.round(performance.now() - this.startedAt)) });
      this._telemetry("runtime_worker_stage", this.workerStageTimings[this.workerStageTimings.length - 1]);
      return true;
    }
    if (message.type === "lease_ack" && keys === "sequence,type") {
      if (!this.pendingLease || message.sequence !== this.pendingLease.sequence ||
          performance.now() - this.pendingLease.sent >= this.leaseMs || !this._current()) {
        this._fail(); return false;
      }
      this.lastLeaseSent = this.pendingLease.sent;
      this.pendingLease = null;
      return true;
    }
    if (message.type === "ready" && keys === "type" && !this.ready && this._leaseCurrent()) {
      this.ready = true;
      this.readyElapsedMs = Math.max(0, Math.round(performance.now() - this.startedAt));
      this._telemetry("runtime_worker_ready", { elapsedMs: this.readyElapsedMs });
      clearTimeout(this.startupTimer);
      this.resolveReady();
      return true;
    }
    if (message.type === "review_request" && keys === "preview,reviewId,type") {
      return this._review(message);
    }
    if (message.type === "stop" && keys === "reason,type" && typeof message.reason === "string") {
      const reason = /^[A-Za-z0-9_.:-]{1,80}$/.test(message.reason) ? message.reason : "unspecified";
      this._fail(`worker_stop:${reason}`); return false;
    }
    if (message.type === "request_stage" && keys === "requestId,stage,type") {
      if (!this.pending || message.requestId !== this.pending.id || !REQUEST_STAGES.has(message.stage)) {
        this._fail("invalid_request_stage"); return false;
      }
      this.pending.lastStage = message.stage;
      this._telemetry("runtime_request_stage", {
        requestNumber: this.pending.id,
        stage: message.stage,
        elapsedMs: Math.max(0, Math.round(performance.now() - this.pending.startedAt)),
      });
      return true;
    }
    if (message.type === "result" && this.pending && message.requestId === this.pending.id &&
        ["requestId,status,type", "requestId,status,text,type", "reason,requestId,status,type",
          "reason,requestId,status,text,type"].includes(keys) &&
        ["completed", "duplicate", "suppressed", "failed", "oversized"].includes(message.status)) {
      const hasReason = Object.hasOwn(message, "reason");
      if (!this._leaseCurrent() || (message.status === "completed" &&
          (typeof message.text !== "string" || !message.text.trim() || Buffer.byteLength(message.text) > 4096)) ||
          (message.status !== "completed" && Object.hasOwn(message, "text")) ||
          (hasReason && (message.status === "completed" || typeof message.reason !== "string" ||
            !/^[a-z][a-z0-9_:-]{0,79}$/.test(message.reason)))) {
        this._fail(); return false;
      }
      const pending = this.pending;
      this.pending = null;
      clearTimeout(pending.timer);
      this._telemetry("runtime_request_result", {
        requestNumber: pending.id,
        status: message.status,
        ...(hasReason ? { reason: message.reason } : {}),
        elapsedMs: Math.max(0, Math.round(performance.now() - pending.startedAt)),
      });
      if (message.status === "completed") pending.resolve({ text: message.text });
      else {
        const error = new Error("runtime_request_unavailable");
        error.voiceReason = message.reason || message.status;
        pending.reject(error);
      }
      return true;
    }
    this._fail("unexpected_worker_message");
    return false;
  }

  _review(message) {
    const preview = message.preview;
    const scope = preview?.scope;
    let frameBytes;
    try { frameBytes = Buffer.byteLength(JSON.stringify(message), "utf8"); } catch { frameBytes = MAX_FRAME + 1; }
    const validPreview = preview && typeof preview === "object" && !Array.isArray(preview) &&
      Object.keys(preview).sort().join(",") === PREVIEW_KEYS.join(",") &&
      scope && typeof scope === "object" && !Array.isArray(scope) &&
      Object.keys(scope).sort().join(",") === SCOPE_KEYS.join(",") &&
      scope.session_id === this.identity.sessionId && scope.guild_id === this.identity.guildId &&
      scope.channel_id === this.identity.channelId && scope.participant_id === this.identity.participantId &&
      [scope.provider, scope.resident_id, scope.room_id].every((value) => typeof value === "string" && ID.test(value)) &&
      preview.delegation_id === this.pending?.delegationId &&
      typeof preview.turn_id === "string" && ID.test(preview.turn_id) &&
      typeof preview.model_route === "string" && preview.model_route.length <= 300 &&
      typeof preview.provider === "string" && preview.provider.length <= 300 &&
      typeof preview.model === "string" && preview.model.length <= 300 &&
      (preview.endpoint === null || (typeof preview.endpoint === "string" && preview.endpoint.length <= 2048)) &&
      typeof preview.metadata_json === "string" && preview.metadata_json.length <= MAX_FRAME &&
      Array.isArray(preview.messages) && preview.messages.length > 0 && preview.messages.length <= 512 &&
      preview.messages.every((entry) => entry && typeof entry === "object" && !Array.isArray(entry) &&
        Object.keys(entry).sort().join(",") === "content,role" &&
        ["system", "developer", "user", "assistant"].includes(entry.role) &&
        typeof entry.content === "string") &&
      (preview.cache_breakpoint === null || (preview.cache_breakpoint &&
        typeof preview.cache_breakpoint === "object" && !Array.isArray(preview.cache_breakpoint))) &&
      typeof preview.sha256 === "string" && /^[0-9a-f]{64}$/.test(preview.sha256);
    if (!Number.isSafeInteger(message.reviewId) || message.reviewId !== this.lastReviewId + 1 ||
        !this.pending || this.pendingReview || !validPreview || frameBytes > MAX_FRAME || !this._leaseCurrent()) {
      this._fail();
      return false;
    }
    this.lastReviewId = message.reviewId;
    const controller = new AbortController();
    const pending = { reviewId: message.reviewId, sha256: preview.sha256, controller, timer: null };
    this.pendingReview = pending;
    const finish = (approved, abortReview = false) => {
      if (this.pendingReview !== pending || this.closed || this.closing) return;
      clearTimeout(pending.timer);
      this.pendingReview = null;
      if (abortReview || !this._leaseCurrent()) pending.controller.abort();
      if (!this._leaseCurrent()) return this._fail();
      this._write({ type: "review_result", reviewId: pending.reviewId,
        approved: approved === true, sha256: pending.sha256 });
    };
    pending.timer = setTimeout(() => finish(false, true), this.reviewMs);
    Promise.resolve().then(() => this.reviewRequest(structuredClone(preview), {
      identity: this.identity,
      signal: controller.signal,
    })).then((approved) => finish(approved), () => finish(false));
    return true;
  }

  async run(snapshot, signal) {
    if (this.closed || this.busy || !signal || typeof signal.addEventListener !== "function") {
      throw new Error("runtime_channel_unavailable");
    }
    this.busy = true;
    const abort = () => this._fail();
    signal.addEventListener("abort", abort, { once: true });
    try {
      if (signal.aborted) { this._fail(); throw new Error("runtime_channel_cancelled"); }
      await this.readyPromise;
      if (!this._leaseCurrent() || signal.aborted || !snapshot || typeof snapshot !== "object" ||
          ["sessionId", "guildId", "channelId", "participantId"].some((key) => snapshot[key] !== this.identity[key]) ||
          typeof snapshot.delegationId !== "string" || !ID.test(snapshot.delegationId)) {
        this._fail(); throw new Error("runtime_channel_unauthorized");
      }
      const id = ++this.requestId;
      if (id > 2 ** 31 - 1) { this._fail(); throw new Error("runtime_channel_exhausted"); }
      const startedAt = performance.now();
      const result = new Promise((resolve, reject) => {
        const timer = setTimeout(() => {
          this._telemetry("runtime_request_timeout", {
            requestNumber: id,
            elapsedMs: Math.max(0, Math.round(performance.now() - startedAt)),
            stage: this.pending?.lastStage || "worker_wait",
          });
          this._fail("runtime_request_timeout");
        }, this.requestMs);
        this.pending = { id, delegationId: snapshot.delegationId, resolve, reject, timer, startedAt, lastStage: null };
      });
      this._telemetry("runtime_request_started", { requestNumber: id });
      this._write({ type: "delegate", requestId: id, snapshot });
      return await result;
    } finally {
      signal.removeEventListener("abort", abort);
      this.busy = false;
    }
  }

  _fail(code = "runtime_channel_failure") {
    if (this.closed) return;
    this.failureCode = /^[A-Za-z0-9_.:-]{1,100}$/.test(code) ? code : "runtime_channel_failure";
    if (this.pending) {
      this._telemetry("runtime_request_interrupted", {
        requestNumber: this.pending.id,
        failureCode: this.failureCode,
        stage: this.pending.lastStage || "worker_wait",
      });
    }
    this._telemetry("runtime_worker_failure", { failureCode: this.failureCode });
    this.close();
    try { this.onFatal(this.failureCode); } catch {}
  }

  _finishShutdown() {
    if (this.shutdownSettled) return;
    this.shutdownSettled = true;
    clearTimeout(this.shutdownTimer);
    this.shutdownResult = {
      ack: this.shutdownAck ? { ...this.shutdownAck } : null,
      timedOut: this.shutdownTimedOut,
      childExited: this.childExited,
      childClosed: this.childClosed,
      workerHello: this.hello,
      workerReady: this.ready,
      readyElapsedMs: this.readyElapsedMs,
      workerStage: this.workerStage,
      workerStages: [...this.workerStages],
      workerStageTimings: this.workerStageTimings.map((entry) => ({ ...entry })),
      failureCode: this.failureCode,
    };
    this._telemetry("runtime_worker_shutdown", this.shutdownResult);
    this.resolveShutdown(this.shutdownResult);
  }

  _telemetry(event, details) {
    try { this.onTelemetry(event, details); } catch {}
  }

  close() {
    if (this.closing) return this.shutdownPromise;
    this.closed = true;
    this.closing = true;
    clearInterval(this.heartbeatTimer);
    clearTimeout(this.startupTimer);
    this.rejectReady(new Error("runtime_channel_closed"));
    if (this.pending) {
      clearTimeout(this.pending.timer);
      this.pending.reject(new Error("runtime_channel_closed"));
      this.pending = null;
    }
    if (this.pendingReview) {
      clearTimeout(this.pendingReview.timer);
      this.pendingReview.controller.abort();
      this.pendingReview = null;
    }
    this.buffer = Buffer.alloc(0);
    const child = this.child;
    if (!this.childClosed) {
      this.shutdownTimer = setTimeout(() => {
        this.shutdownTimedOut = true;
        if (!this.childExited) {
          try { child.kill(); } catch {}
        }
        this._finishShutdown();
      }, this.shutdownMs);
      this.shutdownTimer.unref?.();
    } else this._finishShutdown();
    try { this.child.stdin.end('{"type":"stop"}\n'); } catch {}
    return this.shutdownPromise;
  }
}

module.exports = { RuntimeChannel };

