"use strict";

// A caller supplies an already-started, private child process and trusted
// transport callbacks. This module does not launch or enable a live Runtime.
const { performance } = require("node:perf_hooks");
const { TextDecoder } = require("node:util");

const ID = /^[A-Za-z0-9_.:-]{1,200}$/;
const MAX_FRAME = 128 * 1024;
const MAX_RESPONSE = 16 * 1024;

class RuntimeChannel {
  constructor({ child, identity, isAuthorized, readMembers, onFatal, heartbeatMs = 250,
    leaseMs = 1800, startupMs = 5000, requestMs = 10000, shutdownMs = 1800,
    expectedBootstrapDigest }) {
    const keys = ["sessionId", "guildId", "channelId", "participantId", "botId"];
    if (!identity || Object.keys(identity).length !== keys.length ||
        !keys.every((key) => typeof identity[key] === "string" && ID.test(identity[key])) ||
        identity.participantId === identity.botId || !child?.stdin || !child?.stdout ||
        typeof child.on !== "function" || typeof child.kill !== "function" ||
        ![isAuthorized, readMembers, onFatal].every((fn) => typeof fn === "function") ||
        typeof expectedBootstrapDigest !== "string" || !/^[0-9a-f]{64}$/.test(expectedBootstrapDigest) ||
        !Number.isInteger(heartbeatMs) || heartbeatMs < 50 || heartbeatMs > 1000 ||
        !Number.isInteger(leaseMs) || leaseMs < heartbeatMs * 2 || leaseMs > 2000 ||
        !Number.isInteger(startupMs) || startupMs < leaseMs || startupMs > 30000 ||
        !Number.isInteger(requestMs) || requestMs < 100 || requestMs > 30000 ||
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
    this.expectedBootstrapDigest = expectedBootstrapDigest;
    this.readOnly = true;
    this.persistsTranscripts = false;
    this.closed = false;
    this.closing = false;
    this.childExited = false;
    this.shutdownAck = null;
    this.shutdownTimedOut = false;
    this.shutdownTimer = null;
    this.ready = false;
    this.hello = false;
    this.busy = false;
    this.sequence = 0;
    this.requestId = 0;
    this.pendingLease = null;
    this.lastLeaseSent = null;
    this.pending = null;
    this.backpressureSince = null;
    this.buffer = Buffer.alloc(0);
    this.readyPromise = new Promise((resolve, reject) => { this.resolveReady = resolve; this.rejectReady = reject; });
    // A channel may fail before the coordinator submits a request.
    this.readyPromise.catch(() => {});
    child.stdout.on("data", (chunk) => this._data(chunk));
    child.stdout.on("error", () => this._fail());
    child.stdout.on("end", () => this._fail());
    child.stdin.on("error", () => this._fail());
    child.stdin.on("close", () => this._fail());
    child.stdin.on("drain", () => { this.backpressureSince = null; });
    child.on("error", () => this._fail());
    child.on("exit", () => {
      this.childExited = true;
      clearTimeout(this.shutdownTimer);
      this._fail();
    });
    this.startupTimer = setTimeout(() => this._fail(), startupMs);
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
    this.buffer = Buffer.concat([this.buffer, chunk]);
    if (this.buffer.length > MAX_RESPONSE) {
      if (this.closing) {
        this.buffer = Buffer.alloc(0);
        return;
      }
      return this._fail();
    }
    let newline;
    while ((newline = this.buffer.indexOf(10)) !== -1) {
      const line = this.buffer.subarray(0, newline);
      this.buffer = this.buffer.subarray(newline + 1);
      let message;
      try { message = JSON.parse(new TextDecoder("utf-8", { fatal: true }).decode(line)); }
      catch { return this._fail(); }
      if (!this._message(message)) return;
    }
  }

  _message(message) {
    if (!message || typeof message !== "object" || Array.isArray(message)) { this._fail(); return false; }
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
      this._heartbeat();
      return !this.closed;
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
      clearTimeout(this.startupTimer);
      this.resolveReady();
      return true;
    }
    if (message.type === "stop" && keys === "reason,type" && typeof message.reason === "string") {
      this._fail(); return false;
    }
    if (message.type === "result" && this.pending && message.requestId === this.pending.id &&
        (keys === "requestId,status,type" || keys === "requestId,status,text,type") &&
        ["completed", "duplicate", "suppressed", "failed", "oversized"].includes(message.status)) {
      if (!this._leaseCurrent() || (message.status === "completed" &&
          (typeof message.text !== "string" || !message.text.trim() || Buffer.byteLength(message.text) > 4096)) ||
          (message.status !== "completed" && Object.hasOwn(message, "text"))) {
        this._fail(); return false;
      }
      const pending = this.pending;
      this.pending = null;
      clearTimeout(pending.timer);
      if (message.status === "completed") pending.resolve({ text: message.text });
      else pending.reject(new Error("runtime_request_unavailable"));
      return true;
    }
    this._fail();
    return false;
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
          ["sessionId", "guildId", "channelId", "participantId"].some((key) => snapshot[key] !== this.identity[key])) {
        this._fail(); throw new Error("runtime_channel_unauthorized");
      }
      const id = ++this.requestId;
      if (id > 2 ** 31 - 1) { this._fail(); throw new Error("runtime_channel_exhausted"); }
      const result = new Promise((resolve, reject) => {
        const timer = setTimeout(() => this._fail(), this.requestMs);
        this.pending = { id, resolve, reject, timer };
      });
      this._write({ type: "delegate", requestId: id, snapshot });
      return await result;
    } finally {
      signal.removeEventListener("abort", abort);
      this.busy = false;
    }
  }

  _fail() {
    if (this.closed) return;
    this.close();
    try { this.onFatal(); } catch {}
  }

  close() {
    if (this.closed) return;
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
    this.buffer = Buffer.alloc(0);
    const child = this.child;
    if (!this.childExited) {
      this.shutdownTimer = setTimeout(() => {
        this.shutdownTimedOut = true;
        try { child.kill(); } catch {}
      }, this.shutdownMs);
      this.shutdownTimer.unref?.();
    }
    try { this.child.stdin.end('{"type":"stop"}\n'); } catch {}
  }
}

module.exports = { RuntimeChannel };
