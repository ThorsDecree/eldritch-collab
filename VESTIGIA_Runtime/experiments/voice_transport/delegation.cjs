"use strict";
const { randomUUID } = require("node:crypto");

// GPT-Live transcript deltas do not define completed turns. This experimental
// coordinator keeps only bounded in-memory evidence and delegates only to a
// caller-supplied, read-only backend. It is not itself an authorization boundary
// for Runtime tools and is not connected to the live probe by default.
class LiveDelegationCoordinator {
  constructor({ sessionId, guildId, channelId, participantId, backend, send, isAuthorized, retainTranscript = false,
    settleMs = 400, maxEvents = 1024, maxTextBytes = 32000, onRuntimeResult = () => {} }) {
    if (![sessionId, guildId, channelId, participantId].every(validId)) throw new Error("invalid_session_identity");
    if (!backend || backend.readOnly !== true || typeof backend.run !== "function") throw new Error("read_only_backend_required");
    if (typeof backend.persistsTranscripts !== "boolean") throw new Error("backend_retention_must_be_declared");
    if (typeof send !== "function" || typeof isAuthorized !== "function" || typeof onRuntimeResult !== "function") {
      throw new Error("session_callbacks_required");
    }
    if (!Number.isInteger(settleMs) || settleMs < 0 || settleMs > 2000) throw new Error("invalid_settle_delay");
    if (!Number.isSafeInteger(maxEvents) || maxEvents < 1 || maxEvents > 10000 ||
        !Number.isSafeInteger(maxTextBytes) || maxTextBytes < 1 || maxTextBytes > 128000) {
      throw new Error("invalid_transcript_capacity");
    }
    this.sessionId = sessionId;
    this.guildId = guildId;
    this.channelId = channelId;
    this.participantId = participantId;
    this.backend = backend;
    this.send = send;
    this.isAuthorized = isAuthorized;
    this.onRuntimeResult = onRuntimeResult;
    this.retainTranscript = retainTranscript === true;
    this.settleMs = settleMs;
    this.maxEvents = maxEvents;
    this.maxTextBytes = maxTextBytes;
    this.events = new Map();
    this.delegations = new Map();
    this.requests = new Map();
    this.commentaryEvents = new Map();
    this.fragments = [];
    this.textBytes = 0;
    this.sequence = 0;
    this.lastInputSequence = 0;
    this.lastOffset = -1;
    this.pending = null;
    this.closed = false;
    this.lastDeliverySummary = null;
    this.shutdownPromise = null;
  }

  handle(event) {
    if (this.closed || !event || typeof event !== "object") return;
    if (event.type === "session.input_transcript.delta" || event.type === "session.output_transcript.delta") {
      return this._append(event);
    }
    if (event.type === "session.delegation.created" && event.delegation?.target === "client") {
      return this._schedule(event);
    }
    if (event.type === "session.commentary.appended" && typeof event.client_event_id === "string") {
      const commentary = this.commentaryEvents.get(event.client_event_id);
      if (commentary?.status === "sent_to_transport") commentary.status = "provider_accepted";
    }
  }

  _append(event) {
    if (!validId(event.event_id) || typeof event.delta !== "string" ||
        !Number.isSafeInteger(event.start_ms) || !Number.isSafeInteger(event.end_ms) ||
        event.start_ms < 0 || event.end_ms < event.start_ms) return this.close("invalid_transcript_event");
    const signature = JSON.stringify([event.type, event.delta, event.start_ms, event.end_ms]);
    if (this.events.has(event.event_id)) {
      if (this.events.get(event.event_id) !== signature) this.close("conflicting_transcript_event");
      return;
    }
    const bytes = Buffer.byteLength(event.delta, "utf8");
    if (this.events.size >= this.maxEvents || this.textBytes + bytes > this.maxTextBytes) {
      return this.close("transcript_capacity");
    }
    this.events.set(event.event_id, signature);
    this.textBytes += bytes;
    this.fragments.push({
      eventId: event.event_id,
      sequence: ++this.sequence,
      kind: event.type === "session.input_transcript.delta" ? "participant_transcript" : "generated_audio_transcript",
      participantId: event.type === "session.input_transcript.delta" ? this.participantId : null,
      text: event.delta,
      startMs: event.start_ms,
      endMs: event.end_ms,
      delivery: event.type === "session.output_transcript.delta" ? "unknown" : null,
    });
    if (event.type === "session.input_transcript.delta" && this.pending?.source === "application" &&
        !this.pending.followupSpeech && this.pending.state === "settling" &&
        event.start_ms >= this.pending.lowerBound) {
      this.pending.offset = Math.max(this.pending.offset, event.end_ms);
      this.lastOffset = Math.max(this.lastOffset, event.end_ms);
    }
  }

  _schedule(event) {
    const id = event.delegation?.id;
    const offset = event.offset_ms;
    if (!validId(id) || !Number.isSafeInteger(offset) || offset < 0) return this.close("invalid_delegation_event");
    const previous = this.delegations.get(id);
    if (previous) {
      if (previous.providerOffset !== offset) this.close("conflicting_delegation_id");
      return;
    }

    // The app-owned transcript path is a fallback for turns that GPT-Live
    // doesn't delegate. If Live emits its delegation just after that fallback
    // starts, attach the provider ID to the already-running request instead of
    // making a second Runtime call.
    const appRequest = this.pending;
    if (appRequest?.source === "application" && !appRequest.followupSpeech &&
        !appRequest.liveDelegationId && offset >= appRequest.lowerBound &&
        offset <= appRequest.offset + 3000) {
      appRequest.liveDelegationId = id;
      appRequest.providerOffset = offset;
      this.delegations.set(id, appRequest);
      appRequest.offset = Math.max(appRequest.offset, offset);
      this.lastOffset = Math.max(this.lastOffset, offset);
      return;
    }
    if (this.delegations.size >= this.maxEvents) return this.close("delegation_capacity");
    if (offset < this.lastOffset) return this.close("out_of_order_delegation");
    // Every request establishes a boundary, including one that is busy or
    // lacks a transcript. A delayed fragment from it must not be reused as a
    // future task. Keep the previous boundary on this request while it waits.
    const request = { id, liveDelegationId: id, providerOffset: offset, source: "provider", offset,
      lowerBound: this.lastOffset, state: "received", backendOutcome: "not_started",
      controller: new AbortController(), timer: null, commentaryEvents: [] };
    this.lastOffset = offset;
    this.delegations.set(id, request);
    this.requests.set(id, request);
    if (!this._authorized()) { request.state = "unauthorized"; return; }
    if (!this._sendThinking(request) || this.closed) return;
    if (this.pending) {
      request.state = "busy";
      this._send(request, "I'm still working on the previous request. Please ask again when it finishes.");
      return;
    }
    this.pending = request;
    request.state = "settling";
    request.timer = setTimeout(() => { void this._dispatch(request); }, this.settleMs);
  }

  noteParticipantSpeechStart() {
    if (this.pending?.source === "application") this.pending.followupSpeech = true;
  }

  submitObservedTurn() {
    if (this.closed || !this._authorized() || this.pending) return false;
    const fresh = this.fragments.filter((fragment) => fragment.kind === "participant_transcript" &&
      fragment.sequence > this.lastInputSequence && fragment.startMs >= this.lastOffset && fragment.text.trim());
    if (!fresh.length) return false;
    if (this.requests.size >= this.maxEvents) return this.close("request_capacity");
    const offset = Math.max(...fresh.map((fragment) => fragment.endMs));
    if (!Number.isSafeInteger(offset) || offset < this.lastOffset) return false;
    const id = `app_${randomUUID()}`;
    const request = { id, liveDelegationId: null, providerOffset: null, source: "application", offset,
      lowerBound: this.lastOffset, state: "received", backendOutcome: "not_started", followupSpeech: false,
      controller: new AbortController(), timer: null, commentaryEvents: [] };
    this.lastOffset = offset;
    this.requests.set(id, request);
    this.pending = request;
    request.state = "settling";
    if (!this._sendThinking(request) || this.closed) return false;
    request.timer = setTimeout(() => { void this._dispatch(request); }, this.settleMs);
    return true;
  }

  async _dispatch(request) {
    if (!this._canContinue(request)) return this._finish(request, "cancelled");
    if (this.backend.persistsTranscripts && !this.retainTranscript) {
      this._send(request, "Transcript retention has not been enabled for this session, so I can't send that request to the backend.");
      return this._finish(request, "retention_not_consented");
    }
    const relevant = this.fragments.filter((fragment) => fragment.startMs <= request.offset);
    const fresh = relevant.filter((fragment) => fragment.kind === "participant_transcript" &&
      fragment.sequence > this.lastInputSequence && fragment.startMs >= request.lowerBound && fragment.text.length);
    if (!fresh.some((fragment) => fragment.text.trim())) {
      this._send(request, "I missed the words for that request. Please say it again.");
      return this._finish(request, "missing_transcript");
    }
    // Mark consumed before calling the backend. A failure or duplicate must not
    // silently trigger a second inference call or repeat an uncertain operation.
    this.lastInputSequence = Math.max(...fresh.map((fragment) => fragment.sequence));
    request.state = "running";
    request.backendOutcome = "pending";
    try {
      const result = await this.backend.run({
        sessionId: this.sessionId,
        guildId: this.guildId,
        channelId: this.channelId,
        participantId: this.participantId,
        delegationId: request.id,
        offsetMs: request.offset,
        fragments: relevant.map((fragment) => ({ ...fragment })),
        freshInputSequences: fresh.map((fragment) => fragment.sequence),
        transcriptCompleteness: "provisional",
        generatedAudioDelivery: "unknown",
      }, request.controller.signal);
      request.backendOutcome = "returned";
      if (!this._canContinue(request)) return this._finish(request, "cancelled");
      if (!result || typeof result.text !== "string" || !result.text.trim()) {
        this._send(request, "I couldn't get a usable result from the backend.");
        return this._finish(request, "invalid_result");
      }
      // Keep a conservative byte limit for the provider's 500-token limit.
      // Do not silently truncate away qualifications or conclusions.
      if (Buffer.byteLength(result.text, "utf8") > 480) {
        this._send(request, "That result is too long for this voice test. Please ask a shorter question.");
        return this._finish(request, "result_too_long");
      }
      this._send(request, result.text, "runtime_result");
      this._finish(request, "completed");
    } catch {
      request.backendOutcome = request.controller.signal.aborted ? "cancelled" : "failed";
      if (this._canContinue(request)) this._send(request, "I couldn't complete that request.");
      this._finish(request, "failed");
    }
  }

  _authorized() {
    try { return !this.closed && this.isAuthorized() === true; } catch { return false; }
  }

  _canContinue(request) {
    return this.pending === request && !request.controller.signal.aborted && this._authorized();
  }

  _send(request, content, kind = "status") {
    if (!this._authorized() || request.controller.signal.aborted) return;
    const eventId = `voice_commentary_${randomUUID()}`;
    const commentary = { eventId, status: "sent_to_transport" };
    request.commentaryEvents.push(commentary);
    this.commentaryEvents.set(eventId, commentary);
    try {
      this.send({ type: "session.commentary.append", event_id: eventId,
        delegation_id: request.liveDelegationId, content });
      if (kind === "runtime_result") this.onRuntimeResult(eventId, request.id);
    }
    catch { commentary.status = "send_failed"; this.commentaryEvents.delete(eventId); this.close("send_failed"); }
  }

  _sendThinking(request) {
    if (!this._authorized() || request.controller.signal.aborted) return false;
    try {
      this.send({
        type: "session.thinking.append",
        event_id: `voice_thinking_${randomUUID()}`,
        delegation_id: request.liveDelegationId,
        content: "",
      });
      return true;
    } catch {
      this.close("send_failed");
      return false;
    }
  }

  deliverySummary() {
    if (this.lastDeliverySummary) return structuredClone(this.lastDeliverySummary);
    const commentary = { sentToTransport: 0, providerAccepted: 0, unknownAtClose: 0, sendFailed: 0 };
    for (const request of new Set(this.requests.values())) {
      for (const event of request.commentaryEvents) {
        if (event.status === "sent_to_transport") commentary.sentToTransport++;
        else if (event.status === "provider_accepted") commentary.providerAccepted++;
        else if (event.status === "unknown_at_close") commentary.unknownAtClose++;
        else if (event.status === "send_failed") commentary.sendFailed++;
      }
    }
    return {
      commentaryAppends: commentary,
      delegations: [...this.requests.values()].map((request) => {
        const summary = {
          delegationId: request.liveDelegationId ?? request.id,
          state: request.state,
          backendOutcome: request.backendOutcome,
          commentaryStatuses: request.commentaryEvents.map((event) => event.status),
        };
        if (request.source === "application") summary.source = "application";
        return summary;
      }),
      generatedOutputTranscriptFragments: this.fragments.filter((fragment) =>
        fragment.kind === "generated_audio_transcript").length,
      generatedOutputTranscriptDelivery: "unknown",
      heardByParticipant: "unknown",
    };
  }

  _finish(request, state) {
    clearTimeout(request.timer);
    request.state = state;
    if (this.pending === request) this.pending = null;
  }

  close(reason = "closed") {
    if (this.closed) return this.shutdownPromise ?? Promise.resolve(null);
    this.closed = true;
    this.closeReason = reason;
    // Close the channel before aborting its in-flight request. RuntimeChannel
    // treats an abort on an open channel as a fatal transport failure; during
    // session shutdown this is an expected cancellation, not a worker fault.
    let backendClose;
    try { backendClose = Promise.resolve(this.backend.close?.()).catch(() => null); }
    catch { backendClose = Promise.resolve(null); }
    if (this.pending) {
      clearTimeout(this.pending.timer);
      this.pending.controller.abort();
      this.pending.state = "cancelled";
      if (this.pending.backendOutcome === "pending") this.pending.backendOutcome = "cancelled";
      this.pending = null;
    }
    for (const commentary of this.commentaryEvents.values()) {
      if (commentary.status === "sent_to_transport") commentary.status = "unknown_at_close";
    }
    this.lastDeliverySummary = this.deliverySummary();
    // Drop all in-memory transcript text; no audio or transcript was written.
    this.fragments = [];
    this.events.clear();
    this.commentaryEvents.clear();
    this.textBytes = 0;
    this.shutdownPromise = backendClose;
    return backendClose;
  }
}

function validId(value) {
  return typeof value === "string" && value.length > 0 && value.length <= 200 && /^[A-Za-z0-9_.:-]+$/.test(value);
}

module.exports = { LiveDelegationCoordinator };
