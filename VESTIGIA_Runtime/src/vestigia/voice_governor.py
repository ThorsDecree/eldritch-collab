"""Experimental single-participant session limits and durable request claims.

This module is not wired to Discord. Callbacks are trusted transport hooks, not
independent proof of membership, consent, disconnection, or provider billing.
The ledger stores hashes and counters, never transcript or draft text.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import math
import re
import secrets
from threading import Event, Lock, RLock, Timer
import time
from typing import Any, Callable, Sequence

from .db import ContinuityDB
from .utils import sha256_text, stable_json, utc_now_iso
from .voice_continuity import VoiceScope


class VoiceSessionDenied(PermissionError):
    pass


@dataclass(frozen=True)
class VoiceSessionConsent:
    participation: bool = False
    external_audio_processing: bool = False
    backend_inference: bool = False
    audit_retention: bool = False
    transcript_retention: bool = False
    room_history: bool = False


@dataclass(frozen=True)
class VoiceSessionLimits:
    duration_seconds: int
    max_delegations: int
    max_model_calls: int
    model_calls_per_delegation: int
    allowance_microusd: int
    voice_rate_microusd_per_minute: int
    voice_finalization_reserve_seconds: int
    per_model_call_microusd: int


@dataclass(frozen=True)
class VoiceClaim:
    status: str
    previous_status: str | None = None


_ID = re.compile(r"[A-Za-z0-9_.:-]{1,200}\Z")
_STOP_REASONS = {"participant_left", "audience_changed", "consent_withdrawn", "duration_limit",
                 "budget_limit", "operator_stop", "transport_error", "provider_error"}
_CLAIM_OUTCOMES = {"completed", "uncertain", "suppressed"}


def _valid_id(value: object) -> bool:
    return isinstance(value, str) and _ID.fullmatch(value) is not None


def _valid_time(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _scope_hash(scope: VoiceScope) -> str:
    return sha256_text(stable_json(asdict(scope)))


def _session_key(scope: VoiceScope) -> str:
    return sha256_text(stable_json([scope.provider, scope.session_id]))


def _claim_key(scope: VoiceScope, delegation_id: str) -> str:
    return sha256_text(stable_json([_session_key(scope), delegation_id]))


def _voice_reservation(limits: VoiceSessionLimits) -> int:
    seconds = limits.duration_seconds + limits.voice_finalization_reserve_seconds
    return (seconds * limits.voice_rate_microusd_per_minute + 59) // 60


def _validate_limits(limits: VoiceSessionLimits) -> None:
    if not isinstance(limits, VoiceSessionLimits) or any(type(value) is not int for value in asdict(limits).values()):
        raise ValueError("invalid voice session limits")
    if not (1 <= limits.duration_seconds <= 7200 and 1 <= limits.max_delegations <= 100 and
            1 <= limits.model_calls_per_delegation <= 4 and
            limits.model_calls_per_delegation <= limits.max_model_calls <= 400 and
            1 <= limits.allowance_microusd <= 1_000_000_000 and
            1 <= limits.voice_rate_microusd_per_minute <= 1_000_000_000 and
            1 <= limits.voice_finalization_reserve_seconds <= 60 and
            1 <= limits.per_model_call_microusd <= limits.allowance_microusd):
        raise ValueError("invalid voice session limits")
    if (_voice_reservation(limits) +
            limits.model_calls_per_delegation * limits.per_model_call_microusd > limits.allowance_microusd):
        raise ValueError("voice allowance cannot cover one delegation reservation")


class VoiceSessionGovernor:
    """Own one non-resumable session and reserve each delegation once.

    On process restart, an existing session key cannot be reopened. A claim left
    in ``claimed`` is an uncertain outcome, not permission to replay it. Cost
    reservations are caller-supplied estimates and are not provider-side caps.
    """

    def __init__(self, db: ContinuityDB, scope: VoiceScope, bot_id: str, limits: VoiceSessionLimits,
                 audience_ok: Callable[[VoiceScope, str], bool], disconnect: Callable[[str], bool],
                 clock: Callable[[], float], owner_hash: str, started_at: float,
                 consent: VoiceSessionConsent) -> None:
        self.db, self._scope, self._bot_id, self._limits = db, scope, bot_id, limits
        self.consent = consent
        self._audience_ok, self._disconnect, self._clock = audience_ok, disconnect, clock
        self._session_key, self._scope_hash, self._owner_hash = _session_key(scope), _scope_hash(scope), owner_hash
        self._started_at = started_at
        self._last_clock = started_at
        self._deadline = started_at + limits.duration_seconds
        self._stopped_at: float | None = None
        self._lock = RLock()
        self._stop_lock = Lock()
        self._stopped = Event()
        self._timer: Any = None
        self._reason: str | None = None
        self._claims: dict[str, str] = {}
        self.stop_recorded: bool | None = None
        self.disconnect_requested: bool | None = None

    @property
    def scope(self) -> VoiceScope:
        return self._scope

    @property
    def bot_id(self) -> str:
        return self._bot_id

    @property
    def limits(self) -> VoiceSessionLimits:
        return self._limits

    @classmethod
    def open(cls, db: ContinuityDB, scope: VoiceScope, *, bot_id: str,
             limits: VoiceSessionLimits, consent: VoiceSessionConsent,
             audience_ok: Callable[[VoiceScope, str], bool], disconnect: Callable[[str], bool],
             clock: Callable[[], float] = time.monotonic,
             timer_factory: Callable[[float, Callable[[], None]], Any] = Timer) -> "VoiceSessionGovernor":
        required_consent = ("participation", "external_audio_processing", "backend_inference", "audit_retention")
        if (not isinstance(consent, VoiceSessionConsent) or
                any(type(value) is not bool for value in asdict(consent).values()) or
                any(getattr(consent, name) is not True for name in required_consent)):
            raise VoiceSessionDenied("explicit voice, provider, backend and audit consent are required")
        if not isinstance(scope, VoiceScope) or not all(_valid_id(value) for value in asdict(scope).values()):
            raise ValueError("invalid voice session scope")
        if not _valid_id(bot_id) or bot_id == scope.participant_id:
            raise ValueError("invalid voice bot identity")
        _validate_limits(limits)
        if not all(callable(item) for item in (audience_ok, disconnect, clock, timer_factory)):
            raise ValueError("voice session callbacks are required")
        if not db.path.is_file():
            raise VoiceSessionDenied("an existing Runtime continuity database is required")
        try:
            now = clock()
            allowed = audience_ok(scope, bot_id) is True
        except Exception:
            raise VoiceSessionDenied("voice audience could not be verified") from None
        if not _valid_time(now) or not allowed:
            raise VoiceSessionDenied("voice audience could not be verified")
        owner_hash = sha256_text(secrets.token_hex(32))
        session = cls(db, scope, bot_id, limits, audience_ok, disconnect, clock, owner_hash, float(now), consent)
        with db.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            if not connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='turns'").fetchone():
                raise VoiceSessionDenied("an initialized Runtime continuity database is required")
            connection.execute("""CREATE TABLE IF NOT EXISTS voice_session_governor (
                session_key TEXT PRIMARY KEY, scope_hash TEXT NOT NULL, owner_hash TEXT NOT NULL,
                status TEXT NOT NULL, stop_reason TEXT, duration_seconds INTEGER NOT NULL,
                max_delegations INTEGER NOT NULL, max_model_calls INTEGER NOT NULL,
                model_calls_per_delegation INTEGER NOT NULL, allowance_microusd INTEGER NOT NULL,
                voice_rate_microusd_per_minute INTEGER NOT NULL, voice_finalization_reserve_seconds INTEGER NOT NULL,
                voice_reservation_microusd INTEGER NOT NULL, per_model_call_microusd INTEGER NOT NULL,
                delegations_claimed INTEGER NOT NULL, reserved_model_calls INTEGER NOT NULL,
                reserved_cost_microusd INTEGER NOT NULL, created_at TEXT NOT NULL, stopped_at TEXT
            )""")
            connection.execute("""CREATE TABLE IF NOT EXISTS voice_delegation_claims (
                claim_key TEXT PRIMARY KEY, session_key TEXT NOT NULL, scope_hash TEXT NOT NULL,
                status TEXT NOT NULL, created_at TEXT NOT NULL, finished_at TEXT,
                FOREIGN KEY (session_key) REFERENCES voice_session_governor(session_key)
            )""")
            if connection.execute("SELECT 1 FROM voice_session_governor WHERE session_key=?",
                                  (session._session_key,)).fetchone():
                raise VoiceSessionDenied("existing voice session cannot be reopened")
            try:
                still_allowed = audience_ok(scope, bot_id) is True
                checked_at = clock()
            except Exception:
                still_allowed = False
                checked_at = None
            if (not still_allowed or not _valid_time(checked_at) or
                    checked_at < session._started_at or checked_at >= session._deadline):
                raise VoiceSessionDenied("voice audience or duration is no longer valid")
            connection.execute("""INSERT INTO voice_session_governor VALUES
                (?, ?, ?, 'active', NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0, ?, ?, NULL)""",
                (session._session_key, session._scope_hash, owner_hash, limits.duration_seconds,
                 limits.max_delegations, limits.max_model_calls, limits.model_calls_per_delegation,
                 limits.allowance_microusd, limits.voice_rate_microusd_per_minute,
                 limits.voice_finalization_reserve_seconds, _voice_reservation(limits),
                 limits.per_model_call_microusd, _voice_reservation(limits), utc_now_iso()))
        try:
            timer_at = clock()
            if not _valid_time(timer_at) or timer_at < checked_at or timer_at >= session._deadline:
                raise ValueError("invalid voice session clock")
            session._last_clock = timer_at
            remaining = session._deadline - timer_at
            session._timer = timer_factory(remaining, lambda: session.stop("duration_limit"))
            if hasattr(session._timer, "daemon"):
                session._timer.daemon = True
            session._timer.start()
        except Exception:
            session.stop("transport_error")
            raise VoiceSessionDenied("voice session timer could not be started") from None
        return session

    def _guard_reason_locked(self) -> str | None:
        if self._stopped.is_set():
            return self._reason or "operator_stop"
        try:
            now = self._clock()
            if not _valid_time(now) or now < self._last_clock:
                return "transport_error"
            self._last_clock = float(now)
            if now >= self._deadline:
                return "duration_limit"
            if self._audience_ok(self.scope, self.bot_id) is not True:
                return "audience_changed"
        except Exception:
            return "transport_error"
        return None

    def is_session_active(self) -> bool:
        if self._stopped.is_set():
            return False
        with self._lock:
            reason = self._guard_reason_locked()
        if reason:
            self.stop(reason)
            return False
        return True

    def is_authorized(self, scope: VoiceScope, delegation_id: str) -> bool:
        if scope != self.scope or not _valid_id(delegation_id) or not self.is_session_active():
            return False
        with self._lock:
            return not self._stopped.is_set() and self._claims.get(delegation_id) == "claimed"

    def meter(self) -> dict[str, Any]:
        """Report local estimates and reservations, never a provider bill."""
        active = self.is_session_active()
        with self.db.connect() as connection:
            row = connection.execute("SELECT * FROM voice_session_governor WHERE session_key=?",
                                     (self._session_key,)).fetchone()
        if not row or row["scope_hash"] != self._scope_hash:
            raise VoiceSessionDenied("voice session state is unavailable")
        try:
            now = self._clock() if active else self._stopped_at
            if not _valid_time(now) or now < self._started_at:
                raise ValueError("invalid clock")
            # This clock stops at the disconnect request, not a confirmed provider
            # close. It can exceed the configured limit if the timer runs late.
            elapsed = max(0.0, float(now) - self._started_at)
            voice_estimate = math.ceil(elapsed * self.limits.voice_rate_microusd_per_minute / 60)
        except Exception:
            elapsed, voice_estimate = None, None
        return {
            "active": active, "stop_reason": self._reason, "elapsed_seconds": elapsed,
            "estimate_through": "now" if active else "stop_request",
            "disconnect_requested": self.disconnect_requested,
            "estimated_voice_microusd": voice_estimate,
            "voice_reservation_microusd": row["voice_reservation_microusd"],
            "reserved_backend_microusd": row["reserved_cost_microusd"] - row["voice_reservation_microusd"],
            "reserved_total_microusd": row["reserved_cost_microusd"],
            "allowance_microusd": row["allowance_microusd"],
            "reserved_model_calls": row["reserved_model_calls"],
            "actual_provider_cost_microusd": None, "provider_account_cap": False,
        }

    def observe_members(self, *, guild_id: str, channel_id: str, member_ids: Sequence[str]) -> bool:
        if guild_id != self.scope.guild_id or channel_id != self.scope.channel_id:
            return False
        if (not isinstance(member_ids, (list, tuple)) or len(member_ids) != 2 or
                any(not _valid_id(member) for member in member_ids) or
                set(member_ids) != {self.scope.participant_id, self.bot_id}):
            self.stop("audience_changed")
            return False
        return self.is_session_active()

    def claim(self, delegation_id: str) -> VoiceClaim:
        if not _valid_id(delegation_id):
            raise ValueError("invalid voice delegation")
        reason: str | None = None
        decision: VoiceClaim | None = None
        with self._lock:
            reason = self._guard_reason_locked()
            if reason is None:
                with self.db.connect() as connection:
                    connection.execute("BEGIN IMMEDIATE")
                    row = connection.execute("SELECT * FROM voice_session_governor WHERE session_key=?",
                                             (self._session_key,)).fetchone()
                    if (not row or row["scope_hash"] != self._scope_hash or row["owner_hash"] != self._owner_hash
                            or row["status"] != "active"):
                        raise VoiceSessionDenied("voice session is not active")
                    key = _claim_key(self.scope, delegation_id)
                    prior = connection.execute("SELECT scope_hash, status FROM voice_delegation_claims WHERE claim_key=?",
                                               (key,)).fetchone()
                    if prior:
                        if prior["scope_hash"] != self._scope_hash:
                            raise VoiceSessionDenied("voice delegation scope conflicts")
                        decision = VoiceClaim("duplicate", str(prior["status"]))
                    else:
                        calls = row["model_calls_per_delegation"]
                        cost = calls * row["per_model_call_microusd"]
                        if (row["delegations_claimed"] >= row["max_delegations"] or
                                row["reserved_model_calls"] + calls > row["max_model_calls"] or
                                row["reserved_cost_microusd"] + cost > row["allowance_microusd"]):
                            reason = "budget_limit"
                        else:
                            connection.execute("""INSERT INTO voice_delegation_claims
                                (claim_key, session_key, scope_hash, status, created_at)
                                VALUES (?, ?, ?, 'claimed', ?)""",
                                (key, self._session_key, self._scope_hash, utc_now_iso()))
                            connection.execute("""UPDATE voice_session_governor SET
                                delegations_claimed=delegations_claimed+1,
                                reserved_model_calls=reserved_model_calls+?, reserved_cost_microusd=reserved_cost_microusd+?
                                WHERE session_key=?""", (calls, cost, self._session_key))
                            if self._stopped.is_set():
                                raise VoiceSessionDenied("voice session stopped during claim")
                            decision = VoiceClaim("claimed")
                if decision and decision.status == "claimed":
                    self._claims[delegation_id] = "claimed"
        if reason:
            self.stop(reason)
            raise VoiceSessionDenied("voice session limit or authorization ended")
        if decision is None:
            raise VoiceSessionDenied("voice delegation could not be claimed")
        return decision

    def finish(self, delegation_id: str, outcome: str) -> None:
        if not _valid_id(delegation_id) or outcome not in _CLAIM_OUTCOMES:
            raise ValueError("invalid voice delegation outcome")
        with self._lock:
            if self._claims.get(delegation_id) != "claimed":
                raise VoiceSessionDenied("voice delegation is not owned by this session")
            with self.db.connect() as connection:
                connection.execute("BEGIN IMMEDIATE")
                cursor = connection.execute("""UPDATE voice_delegation_claims SET status=?, finished_at=?
                    WHERE claim_key=? AND scope_hash=? AND status='claimed'""",
                    (outcome, utc_now_iso(), _claim_key(self.scope, delegation_id), self._scope_hash))
                if cursor.rowcount != 1:
                    raise VoiceSessionDenied("voice delegation state changed")
            self._claims[delegation_id] = outcome

    def stop(self, reason: str = "operator_stop") -> bool:
        if reason not in _STOP_REASONS:
            raise ValueError("invalid voice stop reason")
        # Stop is deliberately independent of the database/claim lock: a slow
        # database must not delay the transport's disconnect request.
        with self._stop_lock:
            if self._stopped.is_set():
                return False
            self._reason = reason
            self._stopped.set()
            try:
                value = self._clock()
                if _valid_time(value) and value >= self._last_clock:
                    self._stopped_at = float(value)
            except Exception:
                pass
            if self._timer is not None:
                try:
                    self._timer.cancel()
                except Exception:
                    pass
        try:
            self.disconnect_requested = self._disconnect(reason) is True
        except Exception:
            self.disconnect_requested = False
        try:
            with self.db.connect() as connection:
                cursor = connection.execute("""UPDATE voice_session_governor SET status='stopped',
                    stop_reason=?, stopped_at=? WHERE session_key=? AND owner_hash=? AND status='active'""",
                    (reason, utc_now_iso(), self._session_key, self._owner_hash))
                self.stop_recorded = cursor.rowcount == 1
        except Exception:
            self.stop_recorded = False
        return True

    @classmethod
    def inspect_claim(cls, db: ContinuityDB, scope: VoiceScope, delegation_id: str) -> str | None:
        if not isinstance(scope, VoiceScope) or not _valid_id(delegation_id):
            raise ValueError("invalid voice claim")
        if not db.path.is_file():
            return None
        with db.connect() as connection:
            exists = connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='voice_delegation_claims'").fetchone()
            if not exists:
                return None
            row = connection.execute("SELECT scope_hash, status FROM voice_delegation_claims WHERE claim_key=?",
                                     (_claim_key(scope, delegation_id),)).fetchone()
        if not row:
            return None
        if row["scope_hash"] != _scope_hash(scope):
            raise VoiceSessionDenied("voice delegation scope conflicts")
        return "uncertain" if row["status"] == "claimed" else str(row["status"])
