"use strict";
const { createHash, randomUUID } = require("node:crypto");

const MAX_SNAPSHOT_FRAGMENTS = 100;

// GPT-Live transcript deltas do not define completed turns. This experimental
// coordinator keeps only bounded in-memory evidence and delegates only to a
// caller-supplied, read-only backend. It is not itself an authorization boundary
// for Runtime tools and is not connected to the live probe by default.
class LiveDelegationCoordinator {
  constructor({ sessionId, guildId, channelId, participantId, backend, send, isAuthorized, retainTranscript = false,
    settleMs = 400, maxEvents = 1024, maxTextBytes = 32000, onRuntimeResult = () => {}, onTelemetry = () => {} }) {
    if (![sessionId, guildId, channelId, participantId].every(validId)) throw new Error("invalid_session_identity");
    if (!backend || backend.readOnly !== true || typeof backend.run !== "function") throw new Error("read_only_backend_required");
    if (typeof backend.persistsTranscripts !== "boolean") throw new Error("backend_retention_must_be_declared");
    if (typeof send !== "function" || typeof isAuthorized !== "function" ||
        typeof onRuntimeResult !== "function" || typeof onTelemetry !== "function") {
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
    this.onTelemetry = onTelemetry;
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
    this.requestOrdinal = 0;
    this.pendingTranscriptOverflow = { inputFragments: 0, inputBytes: 0, throughMs: -1, throughSequence: -1 };
    this.rolledTranscriptFragments = 0;
    this.rolledTranscriptEvents = 0;
    this.rolledTranscriptBytes = 0;
    this.overflowedInputTranscriptFragments = 0;
    this.overflowedInputTranscriptBytes = 0;
    this.droppedOutputTranscriptFragments = 0;
    this.droppedOutputTranscriptBytes = 0;
    this.inputTranscriptFragmentsSeen = 0;
    this.outputTranscriptFragmentsSeen = 0;
    this.lastWindowRollTelemetryCount = 0;
    this.attemptNumber = 0;
    this.lastInputSequence = 0;
    this.lastOffset = -1;
    this.pending = null;
    this.closed = false;
    this.lastDeliverySummary = null;
    this.shutdownPromise = null;
  }

  _trace(event, details) {
    try { this.onTelemetry(event, details); } catch {}
  }

  _transcriptWindowSummary() {
    return {
      retainedEvents: this.events.size,
      retainedFragments: this.fragments.length,
      retainedTextBytes: this.textBytes,
      inputTranscriptFragmentsSeen: this.inputTranscriptFragmentsSeen,
      outputTranscriptFragmentsSeen: this.outputTranscriptFragmentsSeen,
      rolledTranscriptEvents: this.rolledTranscriptEvents,
      rolledTranscriptFragments: this.rolledTranscriptFragments,
      rolledTranscriptBytes: this.rolledTranscriptBytes,
      overflowedInputTranscriptFragments: this.overflowedInputTranscriptFragments,
      overflowedInputTranscriptBytes: this.overflowedInputTranscriptBytes,
      droppedOutputTranscriptFragments: this.droppedOutputTranscriptFragments,
      droppedOutputTranscriptBytes: this.droppedOutputTranscriptBytes,
      pendingInputOverflow: this.pendingTranscriptOverflow.inputFragments > 0,
      maxTranscriptEvents: this.maxEvents,
      maxTranscriptTextBytes: this.maxTextBytes,
    };
  }

  _recordInputOverflow(fragment, bytes, reason) {
    const first = this.pendingTranscriptOverflow.inputFragments === 0;
    this.pendingTranscriptOverflow.inputFragments++;
    this.pendingTranscriptOverflow.inputBytes += bytes;
    this.pendingTranscriptOverflow.throughMs = Math.max(this.pendingTranscriptOverflow.throughMs, fragment.endMs);
    this.pendingTranscriptOverflow.throughSequence = Math.max(
      this.pendingTranscriptOverflow.throughSequence ?? -1, fragment.sequence);
    this.overflowedInputTranscriptFragments++;
    this.overflowedInputTranscriptBytes += bytes;
    if (this.pending?.source === "application" && !this.pending.followupSpeech &&
        this.pending.state === "settling" && fragment.startMs >= this.pending.lowerBound) {
      this.pending.offset = Math.max(this.pending.offset, fragment.endMs);
      this.lastOffset = Math.max(this.lastOffset, fragment.endMs);
    }
    if (first) {
      this._trace("runtime_transcript_window_overflow", {
        reason,
        overflowedInputTranscriptFragments: this.pendingTranscriptOverflow.inputFragments,
        overflowedInputTranscriptBytes: this.pendingTranscriptOverflow.inputBytes,
        retainedFragments: this.fragments.length,
        retainedEvents: this.events.size,
        retainedTextBytes: this.textBytes,
        maxTranscriptEvents: this.maxEvents,
        maxTranscriptTextBytes: this.maxTextBytes,
      });
    }
  }

  _removeTranscriptFragment(index) {
    const [fragment] = this.fragments.splice(index, 1);
    if (!fragment) return null;
    const bytes = Buffer.byteLength(fragment.text, "utf8");
    this.textBytes = Math.max(0, this.textBytes - bytes);
    this.rolledTranscriptFragments++;
    this.rolledTranscriptBytes += bytes;
    if (fragment.kind === "participant_transcript" && fragment.sequence > this.lastInputSequence) {
      this._recordInputOverflow(fragment, bytes, "unconsumed_input_rolled");
    }
    return { fragment, bytes };
  }

  _makeEventRoom(preserveUnconsumedInput = false) {
    if (this.events.size < this.maxEvents) return true;
    let eventId = null;
    let fragmentIndex = -1;
    for (const candidateId of this.events.keys()) {
      const index = this.fragments.findIndex((fragment) => fragment.eventId === candidateId);
      const fragment = index >= 0 ? this.fragments[index] : null;
      if (!fragment || fragment.kind === "generated_audio_transcript" ||
          fragment.sequence <= this.lastInputSequence) {
        eventId = candidateId;
        fragmentIndex = index;
        break;
      }
    }
    if (eventId === null && preserveUnconsumedInput) return false;
    if (eventId === null) {
      eventId = this.events.keys().next().value;
      fragmentIndex = this.fragments.findIndex((fragment) => fragment.eventId === eventId);
    }
    if (fragmentIndex >= 0) this._removeTranscriptFragment(fragmentIndex);
    this.events.delete(eventId);
    this.rolledTranscriptEvents++;
    this._traceTranscriptWindowRoll();
    return true;
  }

  _traceTranscriptWindowRoll() {
    const totalRolled = this.rolledTranscriptEvents + this.rolledTranscriptFragments;
    if (totalRolled && (this.lastWindowRollTelemetryCount === 0 ||
        totalRolled - this.lastWindowRollTelemetryCount >= 128)) {
      this.lastWindowRollTelemetryCount = totalRolled;
      this._trace("runtime_transcript_window_rolled", {
        reason: "capacity",
        rolledTranscriptEvents: this.rolledTranscriptEvents,
        rolledTranscriptFragments: this.rolledTranscriptFragments,
        rolledTranscriptBytes: this.rolledTranscriptBytes,
        retainedFragments: this.fragments.length,
        retainedEvents: this.events.size,
        retainedTextBytes: this.textBytes,
        maxTranscriptEvents: this.maxEvents,
        maxTranscriptTextBytes: this.maxTextBytes,
      });
    }
  }

  _makeTextRoom(incomingBytes, preserveUnconsumedInput = false) {
    let rolled = 0;
    while (this.textBytes + incomingBytes > this.maxTextBytes && this.fragments.length) {
      let index = this.fragments.findIndex((fragment) =>
        fragment.kind === "generated_audio_transcript" || fragment.sequence <= this.lastInputSequence);
      if (index < 0) {
        if (preserveUnconsumedInput) break;
        index = 0;
      }
      if (!this._removeTranscriptFragment(index)) break;
      rolled++;
    }
    if (rolled) this._traceTranscriptWindowRoll();
    return this.textBytes + incomingBytes <= this.maxTextBytes;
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
    const signatureHash = createHash("sha256").update(signature).digest("hex");
    if (this.events.has(event.event_id)) {
      if (this.events.get(event.event_id) !== signatureHash) this.close("conflicting_transcript_event");
      return;
    }

    const input = event.type === "session.input_transcript.delta";
    const bytes = Buffer.byteLength(event.delta, "utf8");
    const sequence = ++this.sequence;
    const fragment = {
      eventId: event.event_id,
      sequence,
      kind: input ? "participant_transcript" : "generated_audio_transcript",
      participantId: input ? this.participantId : null,
      text: event.delta,
      startMs: event.start_ms,
      endMs: event.end_ms,
      delivery: input ? null : "unknown",
    };

    if (!this._makeEventRoom(!input)) {
      this.sequence--;
      this.outputTranscriptFragmentsSeen++;
      this.droppedOutputTranscriptFragments++;
      this.droppedOutputTranscriptBytes += bytes;
      this._trace("runtime_transcript_window_output_dropped", {
        reason: "event_capacity",
        droppedOutputTranscriptFragments: this.droppedOutputTranscriptFragments,
        droppedOutputTranscriptBytes: this.droppedOutputTranscriptBytes,
        retainedEvents: this.events.size,
        maxTranscriptEvents: this.maxEvents,
      });
      return;
    }
    this.events.set(event.event_id, signatureHash);
    if (input) this.inputTranscriptFragmentsSeen++;
    else this.outputTranscriptFragmentsSeen++;

    const fits = bytes <= this.maxTextBytes && this._makeTextRoom(bytes, !input);
    if (!fits) {
      if (input) this._recordInputOverflow(fragment, bytes, "fresh_input_exceeds_capacity");
      else {
        this.droppedOutputTranscriptFragments++;
        this.droppedOutputTranscriptBytes += bytes;
      }
      return;
    }

    this.textBytes += bytes;
    this.fragments.push(fragment);
    if (input && this.pending?.source === "application" && !this.pending.followupSpeech &&
        this.pending.state === "settling" && event.start_ms >= this.pending.lowerBound) {
      this.pending.offset = Math.max(this.pending.offset, event.end_ms);
      this.lastOffset = Math.max(this.lastOffset, event.end_ms);
    }
  }
  _schedule(event) {
    const attemptNumber = ++this.attemptNumber;
    const id = event.delegation?.id;
    const offset = event.offset_ms;
    if (!validId(id) || !Number.isSafeInteger(offset) || offset < 0) {
      this._trace("runtime_turn_gate", { source: "provider", attemptNumber, accepted: false,
        reason: "invalid_delegation_event" });
      return this.close("invalid_delegation_event");
    }
    const previous = this.delegations.get(id);
    if (previous) {
      if (previous.providerOffset !== offset) this.close("conflicting_delegation_id");
      this._trace("runtime_turn_gate", { source: "provider", attemptNumber, accepted: false,
        reason: previous.providerOffset === offset ? "duplicate_delegation" : "conflicting_delegation" });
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
      this._trace("runtime_turn_gate", { source: "provider", attemptNumber,
        requestOrdinal: appRequest.requestOrdinal, accepted: true, reason: "coalesced_with_application_turn" });
      return;
    }
    if (this.delegations.size >= this.maxEvents) {
      this._trace("runtime_turn_gate", { source: "provider", attemptNumber, accepted: false,
        reason: "delegation_capacity" });
      return this.close("delegation_capacity");
    }
    if (offset < this.lastOffset) {
      this._trace("runtime_turn_gate", { source: "provider", attemptNumber, accepted: false,
        reason: "out_of_order_delegation" });
      return this.close("out_of_order_delegation");
    }
    // Every request establishes a boundary, including one that is busy or
    // lacks a transcript. A delayed fragment from it must not be reused as a
    // future task. Keep the previous boundary on this request while it waits.
    const request = { id, requestOrdinal: ++this.requestOrdinal, liveDelegationId: id,
      providerOffset: offset, source: "provider", offset,
      lowerBound: this.lastOffset, state: "received", backendOutcome: "not_started",
      startedAt: Date.now(), controller: new AbortController(), timer: null, commentaryEvents: [] };
    this.lastOffset = offset;
    this.delegations.set(id, request);
    this.requests.set(id, request);
    if (!this._authorized()) {
      this._finish(request, "unauthorized", "unauthorized");
      return;
    }
    if (!this._sendThinking(request) || this.closed) {
      if (!request.finishedAt) this._finish(request, "cancelled", this.closed ? "session_closed" : "thinking_append_failed");
      return;
    }
    if (this.pending) {
      this._trace("runtime_turn_gate", { source: request.source, requestOrdinal: request.requestOrdinal,
        accepted: false, reason: "another_request_pending" });
      this._send(request, "I'm still working on the previous request. Please ask again when it finishes.");
      this._finish(request, "busy", "another_request_pending");
      return;
    }
    this.pending = request;
    request.state = "settling";
    this._trace("runtime_turn_gate", { source: request.source, requestOrdinal: request.requestOrdinal,
      accepted: true, reason: "accepted" });
    request.timer = setTimeout(() => { void this._dispatch(request); }, this.settleMs);
  }

  noteParticipantSpeechStart() {
    if (this.pending?.source === "application") this.pending.followupSpeech = true;
  }

  submitObservedTurn() {
    const attemptNumber = ++this.attemptNumber;
    if (this.closed) {
      this._trace("runtime_turn_gate", { source: "application", attemptNumber, accepted: false, reason: "session_closed" });
      return false;
    }
    if (!this._authorized()) {
      this._trace("runtime_turn_gate", { source: "application", attemptNumber, accepted: false, reason: "unauthorized" });
      return false;
    }
    if (this.pending) {
      this._trace("runtime_turn_gate", { source: "application", attemptNumber, accepted: false,
        reason: "another_request_pending" });
      return false;
    }
    const fresh = this.fragments.filter((fragment) => fragment.kind === "participant_transcript" &&
      fragment.sequence > this.lastInputSequence && fragment.startMs >= this.lastOffset && fragment.text.trim());
    const inputOverflow = this.pendingTranscriptOverflow.inputFragments > 0;
    if (!fresh.length && !inputOverflow) {
      this._trace("runtime_turn_gate", { source: "application", attemptNumber, accepted: false,
        reason: "no_fresh_transcript" });
      return false;
    }
    if (this.requests.size >= this.maxEvents) {
      this._trace("runtime_turn_gate", { source: "application", attemptNumber, accepted: false,
        reason: "request_capacity" });
      return this.close("request_capacity");
    }
    const offset = Math.max(
      this.lastOffset,
      inputOverflow ? this.pendingTranscriptOverflow.throughMs : -1,
      ...fresh.map((fragment) => fragment.endMs));
    if (!Number.isSafeInteger(offset) || offset < this.lastOffset) {
      this._trace("runtime_turn_gate", { source: "application", attemptNumber, accepted: false,
        reason: "invalid_or_out_of_order_offset" });
      return false;
    }
    const id = `app_${randomUUID()}`;
    const request = { id, requestOrdinal: ++this.requestOrdinal, liveDelegationId: null,
      providerOffset: null, source: "application", offset,
      lowerBound: this.lastOffset, state: "received", backendOutcome: "not_started", followupSpeech: false,
      startedAt: Date.now(), controller: new AbortController(), timer: null, commentaryEvents: [] };
    this.lastOffset = offset;
    this.requests.set(id, request);
    this.pending = request;
    request.state = "settling";
    this._trace("runtime_turn_gate", { source: request.source, attemptNumber,
      requestOrdinal: request.requestOrdinal, accepted: true, reason: "accepted" });
    if (!this._sendThinking(request) || this.closed) {
      if (!request.finishedAt) this._finish(request, "cancelled", this.closed ? "session_closed" : "thinking_append_failed");
      return false;
    }
    request.timer = setTimeout(() => { void this._dispatch(request); }, this.settleMs);
    return true;
  }

  async _dispatch(request) {
    if (!this._canContinue(request)) return this._finish(request, "cancelled", "not_active_or_authorized");
    if (this.pendingTranscriptOverflow.inputFragments > 0) {
      const overflow = { ...this.pendingTranscriptOverflow };
      this.pendingTranscriptOverflow = { inputFragments: 0, inputBytes: 0, throughMs: -1, throughSequence: -1 };
      const overflowBoundaryMs = Math.max(request.offset, overflow.throughMs);
      const freshSequences = this.fragments.filter((fragment) =>
        fragment.kind === "participant_transcript" &&
        fragment.sequence > this.lastInputSequence &&
        fragment.startMs >= request.lowerBound &&
        fragment.startMs <= overflowBoundaryMs).map((fragment) => fragment.sequence);
      this.lastInputSequence = Math.max(
        this.lastInputSequence,
        overflow.throughSequence ?? -1,
        ...freshSequences);
      this.lastOffset = Math.max(this.lastOffset, overflowBoundaryMs);
      this._trace("runtime_turn_snapshot_rejected", {
        requestOrdinal: request.requestOrdinal,
        source: request.source,
        reason: "transcript_window_overflow",
        overflowedInputTranscriptFragments: overflow.inputFragments,
        overflowedInputTranscriptBytes: overflow.inputBytes,
        maxTranscriptEvents: this.maxEvents,
        maxTranscriptTextBytes: this.maxTextBytes,
      });
      this._send(request, "I missed part of that turn. Please say it again a little more briefly.", "runtime_result");
      return this._finish(request, "failed", "transcript_window_overflow");
    }
    if (this.backend.persistsTranscripts && !this.retainTranscript) {
      this._send(request, "Transcript retention has not been enabled for this session, so I can't send that request to the backend.");
      return this._finish(request, "retention_not_consented", "retention_not_consented");
    }
    const relevant = this.fragments.filter((fragment) => fragment.startMs <= request.offset);
    const fresh = relevant.filter((fragment) => fragment.kind === "participant_transcript" &&
      fragment.sequence > this.lastInputSequence && fragment.startMs >= request.lowerBound && fragment.text.length);
    if (!fresh.some((fragment) => fragment.text.trim())) {
      this._send(request, "I missed the words for that request. Please say it again.");
      return this._finish(request, "missing_transcript", "no_fresh_transcript_at_dispatch");
    }
    if (fresh.length > MAX_SNAPSHOT_FRAGMENTS) {
      this.lastInputSequence = Math.max(...fresh.map((fragment) => fragment.sequence));
      this._trace("runtime_turn_snapshot_rejected", { requestOrdinal: request.requestOrdinal, source: request.source,
        reason: "transcript_fragment_limit", freshTranscriptFragments: fresh.length,
        relevantTranscriptFragments: relevant.length, fragmentLimit: MAX_SNAPSHOT_FRAGMENTS });
      this._send(request, "That turn contained too many transcript fragments to process safely. Please say it more briefly.");
      return this._finish(request, "failed", "transcript_fragment_limit");
    }
    const freshSequences = new Set(fresh.map((fragment) => fragment.sequence));
    const contextCapacity = MAX_SNAPSHOT_FRAGMENTS - fresh.length;
    const priorContext = relevant.filter((fragment) => !freshSequences.has(fragment.sequence));
    const recentContext = contextCapacity ? priorContext.slice(-contextCapacity) : [];
    const snapshotFragments = [...recentContext, ...fresh].sort((a, b) => a.sequence - b.sequence);
    // Mark consumed before calling the backend. A failure or duplicate must not
    // silently trigger a second inference call or repeat an uncertain operation.
    this.lastInputSequence = Math.max(...fresh.map((fragment) => fragment.sequence));
    request.state = "running";
    request.backendOutcome = "pending";
    this._trace("runtime_turn_dispatch", { requestOrdinal: request.requestOrdinal, source: request.source,
      state: request.state, freshTranscriptFragments: fresh.length, relevantTranscriptFragments: relevant.length,
      includedTranscriptFragments: snapshotFragments.length,
      omittedContextFragments: relevant.length - snapshotFragments.length,
      fragmentLimit: MAX_SNAPSHOT_FRAGMENTS });
    try {
      const result = await this.backend.run({
        sessionId: this.sessionId,
        guildId: this.guildId,
        channelId: this.channelId,
        participantId: this.participantId,
        delegationId: request.id,
        offsetMs: request.offset,
        fragments: snapshotFragments.map((fragment) => ({ ...fragment })),
        freshInputSequences: fresh.map((fragment) => fragment.sequence),
        transcriptCompleteness: "provisional",
        generatedAudioDelivery: "unknown",
      }, request.controller.signal);
      request.backendOutcome = "returned";
      this._trace("runtime_turn_backend", { requestOrdinal: request.requestOrdinal, source: request.source,
        backendOutcome: "returned", resultUsable: Boolean(result && typeof result.text === "string" && result.text.trim()),
        resultBytes: result && typeof result.text === "string" ? Buffer.byteLength(result.text, "utf8") : 0 });
      if (!this._canContinue(request)) return this._finish(request, "cancelled", "not_active_or_authorized_after_backend");
      if (!result || typeof result.text !== "string" || !result.text.trim()) {
        this._send(request, "I couldn't get a usable result from the backend.");
        return this._finish(request, "invalid_result", "backend_result_empty_or_invalid");
      }
      // Keep a conservative byte limit for the provider's 500-token limit.
      // Do not silently truncate away qualifications or conclusions.
      if (Buffer.byteLength(result.text, "utf8") > 480) {
        this._send(request, "That answer is too long to say in one turn. Ask me for a shorter summary.",
          "runtime_result");
        return this._finish(request, "result_too_long", "result_exceeds_voice_limit");
      }
      this._send(request, result.text, "runtime_result");
      this._finish(request, "completed", "completed");
    } catch (error) {
      request.backendOutcome = request.controller.signal.aborted ? "cancelled" : "failed";
      const reason = request.controller.signal.aborted ? "cancelled" :
        (typeof error?.voiceReason === "string" && /^[a-z][a-z0-9_:-]{0,79}$/.test(error.voiceReason)
          ? error.voiceReason : "backend_unavailable");
      const suppressed = reason === "session_inactive" || reason.startsWith("audience_lease_check:") ||
        reason.startsWith("session_authorization_check:");
      this._trace("runtime_turn_backend", { requestOrdinal: request.requestOrdinal, source: request.source,
        backendOutcome: request.backendOutcome, reason });
      if (!suppressed && this._canContinue(request)) this._send(request, "I couldn't complete that request.");
      this._finish(request, "failed", reason);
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
      this._trace("runtime_turn_delivery", { requestOrdinal: request.requestOrdinal, source: request.source,
        stage: kind === "runtime_result" ? "runtime_result_append" : "status_append",
        outcome: "sent_to_transport" });
      if (kind === "runtime_result") this.onRuntimeResult(eventId, request.id);
    }
    catch {
      commentary.status = "send_failed";
      this.commentaryEvents.delete(eventId);
      this._trace("runtime_turn_delivery", { requestOrdinal: request.requestOrdinal, source: request.source,
        stage: kind === "runtime_result" ? "runtime_result_append" : "status_append", outcome: "send_failed" });
      this.close("send_failed");
    }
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
          requestOrdinal: request.requestOrdinal,
          state: request.state,
          backendOutcome: request.backendOutcome,
          reason: request.finishReason ?? "unfinished_at_close",
          commentaryStatuses: request.commentaryEvents.map((event) => event.status),
        };
        if (request.source === "application") summary.source = "application";
        return summary;
      }),
      generatedOutputTranscriptFragments: this.outputTranscriptFragmentsSeen,
      transcriptWindow: this._transcriptWindowSummary(),
      generatedOutputTranscriptDelivery: "unknown",
      heardByParticipant: "unknown",
    };
  }

  _finish(request, state, reason = state) {
    clearTimeout(request.timer);
    if (request.finishedAt) return;
    request.state = state;
    request.finishReason = reason;
    request.finishedAt = Date.now();
    if (this.pending === request) this.pending = null;
    this._trace("runtime_turn_finished", { requestOrdinal: request.requestOrdinal, source: request.source,
      state: request.state, backendOutcome: request.backendOutcome, reason: request.finishReason,
      elapsedMs: Math.max(0, request.finishedAt - (request.startedAt || request.finishedAt)) });
  }

  close(reason = "closed") {
    if (this.closed) return this.shutdownPromise ?? Promise.resolve(null);
    this._trace("runtime_delegation_closed", {
      reason,
      ...this._transcriptWindowSummary(),
    });
    this.closed = true;
    this.closeReason = reason;
    // Close the channel before aborting its in-flight request. RuntimeChannel
    // treats an abort on an open channel as a fatal transport failure; during
    // session shutdown this is an expected cancellation, not a worker fault.
    let backendClose;
    try { backendClose = Promise.resolve(this.backend.close?.()).catch(() => null); }
    catch { backendClose = Promise.resolve(null); }
    if (this.pending) {
      const request = this.pending;
      request.controller.abort();
      if (request.backendOutcome === "pending") request.backendOutcome = "cancelled";
      this._finish(request, "cancelled", reason);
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
