"""Experimental transport-state bridge for the governed Runtime preview.

The host must supply a trusted private channel, explicit Runtime target,
consent, disclosure policy and Runtime. This module provides no listener,
process launcher or live CLI.
"""
from __future__ import annotations

import math
from threading import Event, Lock, RLock, Thread, current_thread
import time
from typing import Any, Callable, Sequence

from governed_preview import governed_preview
from vestigia.runtime import CoreRuntime
from vestigia.voice_authority import VoiceArchiveFile
from vestigia.voice_continuity import VoiceEvidence, VoiceScope
from vestigia.voice_governor import VoiceSessionConsent, VoiceSessionGovernor, VoiceSessionLimits
from vestigia.voice_disclosure import VoiceRequestGrant, VoiceRequestPreview
from runtime_target import VoiceRuntimeTarget

_DELEGATION_DRAIN_SECONDS = 0.75


class AudienceLease:
    """Short-lived observed membership from one trusted transport connection."""

    def __init__(self, scope: VoiceScope, bot_id: str, *, seconds: float = 2.0,
                 clock: Callable[[], float] = time.monotonic) -> None:
        if (not isinstance(scope, VoiceScope) or not isinstance(bot_id, str) or not bot_id or
                bot_id == scope.participant_id or not callable(clock) or
                isinstance(seconds, bool) or not isinstance(seconds, (int, float)) or
                not math.isfinite(seconds) or not 0.2 <= seconds <= 5):
            raise ValueError("invalid audience lease")
        self.scope, self.bot_id, self.seconds, self.clock = scope, bot_id, float(seconds), clock
        self._lock = Lock()
        self._sequence = 0
        self._deadline: float | None = None
        self._last_time: float | None = None
        self._revoked = False

    def _now_locked(self) -> float | None:
        try:
            value = self.clock()
            if (isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or
                    (self._last_time is not None and value < self._last_time)):
                raise ValueError("invalid clock")
            self._last_time = float(value)
            return float(value)
        except Exception:
            self._revoked = True
            return None

    def refresh(self, sequence: object, identity: object, members: object) -> bool:
        expected = {"sessionId": self.scope.session_id, "guildId": self.scope.guild_id,
                    "channelId": self.scope.channel_id, "participantId": self.scope.participant_id,
                    "botId": self.bot_id}
        with self._lock:
            now = self._now_locked()
            if (self._revoked or now is None or (self._deadline is not None and now >= self._deadline) or
                    type(sequence) is not int or sequence != self._sequence + 1 or identity != expected or
                    not isinstance(members, list) or len(members) != 2 or
                    any(not isinstance(member, str) for member in members) or
                    set(members) != {self.scope.participant_id, self.bot_id}):
                self._revoked = True
                return False
            self._sequence = sequence
            self._deadline = now + self.seconds
            return True

    def allowed(self, scope: VoiceScope, bot_id: str) -> bool:
        with self._lock:
            if self._revoked or scope != self.scope or bot_id != self.bot_id or self._deadline is None:
                return False
            now = self._now_locked()
            if now is None or now >= self._deadline:
                self._revoked = True
                return False
            return True

    def revoke(self) -> None:
        with self._lock:
            self._revoked = True


class GovernedSessionBridge:
    """Connect a trusted transport feed to a governor and private draft path.

    `receive` must be driven by a dedicated reader, not the inference thread.
    The supplied emitter must be safe to call from multiple threads. Transport
    state is observed rather than independently verified; in-flight provider
    requests may outlive revocation. The parent must gate output again.
    """

    def __init__(self, runtime: CoreRuntime, scope: VoiceScope, *, bot_id: str,
                 runtime_target: VoiceRuntimeTarget,
                 limits: VoiceSessionLimits, consent: VoiceSessionConsent,
                 files: Sequence[VoiceArchiveFile], disclosure_allowed: Callable[[VoiceScope, str], bool],
                 context_review: Callable[[VoiceRequestPreview], VoiceRequestGrant | None],
                 emit: Callable[[dict[str, Any]], None],
                 history_disclosure_allowed: Callable[[VoiceScope, tuple[VoiceEvidence, ...]], bool] | None = None,
                 lease_seconds: float = 2.0) -> None:
        if not callable(emit) or not callable(disclosure_allowed) or not callable(context_review):
            raise ValueError("bridge callbacks are required")
        if not isinstance(consent, VoiceSessionConsent):
            raise ValueError("voice session consent is required")
        if not isinstance(runtime_target, VoiceRuntimeTarget):
            raise ValueError("an explicit voice Runtime target is required")
        runtime_target.require_match(runtime, scope)
        if (consent.transcript_retention and consent.room_history and
                not callable(history_disclosure_allowed)):
            raise ValueError("transcript and room-history consent require a history disclosure policy")
        self.runtime, self.scope, self.bot_id = runtime, scope, bot_id
        self.runtime_target = runtime_target
        self.limits, self.consent, self.files = limits, consent, tuple(files)
        self.disclosure_allowed, self.emit = disclosure_allowed, emit
        self.history_disclosure_allowed = history_disclosure_allowed
        self.context_review = context_review
        self.lease = AudienceLease(scope, bot_id, seconds=lease_seconds)
        self._lock, self._write_lock = Lock(), Lock()
        self._history_lock = RLock()
        self._closed = False
        self._working = False
        self._last_request_id = 0
        self._governor: VoiceSessionGovernor | None = None
        self._watch_thread: Thread | None = None
        self._delegation_thread: Thread | None = None
        self._close_deadline: float | None = None
        self._halt = Event()

    def _send(self, message: dict[str, Any]) -> bool:
        try:
            with self._write_lock:
                self.emit(message)
            return True
        except Exception:
            return False

    def _disconnect(self, reason: str) -> bool:
        with self._history_lock:
            self.lease.revoke()
        with self._lock:
            self._closed = True
        self._halt.set()
        return self._send({"type": "stop", "reason": reason})

    def close(self, reason: str = "transport_error") -> bool:
        with self._history_lock:
            self.lease.revoke()
        with self._lock:
            already_closed = self._closed
            if not already_closed:
                self._closed = True
                governor = self._governor
            else:
                governor = None
            if self._close_deadline is None:
                self._close_deadline = time.monotonic() + _DELEGATION_DRAIN_SECONDS
            watch_thread = self._watch_thread
            delegation_thread = self._delegation_thread
            close_deadline = self._close_deadline
        self._halt.set()
        if not already_closed:
            if governor is not None:
                governor.stop(reason)
            else:
                self._send({"type": "stop", "reason": reason})
        # A second close must not let fixture cleanup (or a host shutdown) race
        # the watchdog's in-flight governor stop and its SQLite connection.
        if watch_thread is not None and watch_thread is not current_thread():
            watch_thread.join()
        if delegation_thread is None:
            return True
        if delegation_thread is current_thread():
            return False
        delegation_thread.join(max(0.0, close_deadline - time.monotonic()))
        return not delegation_thread.is_alive()

    def _watch(self) -> None:
        while not self._halt.wait(min(0.1, self.lease.seconds / 4)):
            if not self.lease.allowed(self.scope, self.bot_id):
                self.close("transport_error")
                return

    def receive(self, message: object) -> None:
        with self._lock:
            if self._closed:
                return
        if not isinstance(message, dict):
            return self.close()
        kind = message.get("type")
        if kind == "lease" and set(message) == {"type", "sequence", "identity", "members"}:
            with self._history_lock:
                refreshed = self.lease.refresh(message["sequence"], message["identity"], message["members"])
            if not refreshed:
                return self.close("audience_changed")
            if self._governor is None:
                try:
                    governor = VoiceSessionGovernor.open(
                        self.runtime.db, self.scope, bot_id=self.bot_id, limits=self.limits,
                        consent=self.consent, audience_ok=self.lease.allowed, disconnect=self._disconnect,
                    )
                except Exception:
                    return self.close()
                watch_thread = Thread(target=self._watch, daemon=True,
                                      name="voice-lease-watchdog")
                with self._lock:
                    closed = self._closed
                    if not closed:
                        self._governor = governor
                        self._watch_thread = watch_thread
                        watch_thread.start()
                if closed:
                    governor.stop("transport_error")
                    return
                if not self._send({"type": "lease_ack", "sequence": message["sequence"]}):
                    return self.close()
                if not self._send({"type": "ready"}):
                    self.close()
                return
            if not self._send({"type": "lease_ack", "sequence": message["sequence"]}):
                self.close()
            return
        if kind == "delegate" and set(message) == {"type", "requestId", "snapshot"}:
            request_id, snapshot = message["requestId"], message["snapshot"]
            if (type(request_id) is not int or not 1 <= request_id <= 2**31 - 1 or
                    not isinstance(snapshot, dict)):
                return self.close()
            with self._lock:
                available = (not self._closed and not self._working and self._governor is not None and
                             request_id == self._last_request_id + 1)
                if available:
                    self._working = True
                    self._last_request_id = request_id
            if not available or not self.lease.allowed(self.scope, self.bot_id):
                return self.close()
            if not self.runtime_target.matches(self.runtime, self.scope):
                return self.close("runtime_target_changed")
            delegation_thread = Thread(target=self._run, args=(request_id, snapshot), daemon=True,
                                        name="voice-delegation")
            with self._lock:
                if self._closed:
                    self._working = False
                    return
                self._delegation_thread = delegation_thread
                delegation_thread.start()
            return
        if kind == "stop" and set(message) == {"type"}:
            return self.close("operator_stop")
        self.close()

    def _run(self, request_id: int, snapshot: dict[str, Any]) -> None:
        released = False
        current_stage = "target_precheck"

        def report_stage(stage: str) -> None:
            nonlocal current_stage
            current_stage = stage
            self._send({"type": "request_stage", "requestId": request_id, "stage": stage})

        def release() -> None:
            nonlocal released
            if not released:
                with self._lock:
                    self._working = False
                released = True

        def failure_category(error: Exception) -> str:
            if isinstance(error, PermissionError):
                return "permission_denied"
            if isinstance(error, TimeoutError):
                return "timeout"
            if isinstance(error, ValueError):
                return "invalid_request"
            if isinstance(error, OSError):
                return "io_error"
            return "runtime_error"

        try:
            report_stage("target_precheck")
            if not self.runtime_target.matches(self.runtime, self.scope):
                self.close("runtime_target_changed")
                return
            result = governed_preview(self.runtime, snapshot, governor=self._governor,
                                      files=self.files, disclosure_allowed=self.disclosure_allowed,
                                      context_review=self.context_review,
                                      history_disclosure_allowed=self.history_disclosure_allowed,
                                      history_lock=self._history_lock, on_stage=report_stage)
            with self._lock:
                active = not self._closed
            if not active:
                return
            report_stage("audience_lease_check")
            if not self.lease.allowed(self.scope, self.bot_id):
                response = {"type": "result", "requestId": request_id, "status": "suppressed",
                            "reason": "audience_lease_check:lease_inactive"}
            else:
                report_stage("session_authorization_check")
                if not self._governor.is_session_active():
                    response = {"type": "result", "requestId": request_id, "status": "suppressed",
                                "reason": "session_authorization_check:session_inactive"}
                else:
                    response = None
            if response is not None:
                report_stage("result_ready")
                report_stage("result_send")
                release()
                if not self._send(response):
                    self.close()
                return
            report_stage("target_postcheck")
            if not self.runtime_target.matches(self.runtime, self.scope):
                self.close("runtime_target_changed")
                return
            report_stage("result_ready")
            response = {"type": "result", "requestId": request_id, "status": result.status}
            if result.status == "duplicate":
                response["reason"] = "duplicate_claim"
            elif result.status == "suppressed":
                response["reason"] = "session_inactive"
            if result.status == "completed" and result.draft is not None:
                if len(result.draft.text.encode("utf-8")) > 4096:
                    response["status"] = "oversized"
                    response["reason"] = "result_oversized"
                else:
                    response["text"] = result.draft.text
            report_stage("result_send")
            release()
            if not self._send(response):
                self.close()
        except Exception as error:
            with self._lock:
                active = not self._closed
            if active and self.lease.allowed(self.scope, self.bot_id):
                release()
                reason = f"{current_stage}:{failure_category(error)}"
                if not self._send({"type": "result", "requestId": request_id,
                                   "status": "failed", "reason": reason}):
                    self.close()
        finally:
            release()
