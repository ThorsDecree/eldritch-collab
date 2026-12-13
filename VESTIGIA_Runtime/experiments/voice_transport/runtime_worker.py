"""Isolated JSON-lines worker for an explicitly configured voice Runtime.

This process is started only by runtime_worker_launcher.cjs. Its stdin/stdout
carry bounded protocol frames only; diagnostics and provider credentials are
never written to the protocol stream.
"""
from __future__ import annotations

from dataclasses import asdict, fields
import hashlib
import json
import math
from pathlib import Path
import re
import sys
from threading import Condition, Lock
from time import monotonic
from typing import Any


_SCRIPT = Path(__file__).resolve()
_EXPERIMENT_DIR = _SCRIPT.parent
_RUNTIME_ROOT = _SCRIPT.parents[2]
_PROTOCOL_OUTPUT = sys.stdout.buffer
sys.stdout = sys.stderr
sys.path.insert(0, str(_EXPERIMENT_DIR))
sys.path.insert(0, str(_RUNTIME_ROOT / "src"))

from runtime_host import create_runtime_voice_bridge  # noqa: E402
from runtime_target import VoiceRuntimeTarget  # noqa: E402
from vestigia.voice_authority import VoiceArchiveFile  # noqa: E402
from vestigia.voice_continuity import VoiceEvidence, VoiceScope  # noqa: E402
from vestigia.voice_disclosure import VoiceRequestGrant, VoiceRequestPreview  # noqa: E402
from vestigia.voice_governor import VoiceSessionConsent, VoiceSessionLimits  # noqa: E402


MAX_FRAME = 128 * 1024
_IDENTIFIER = re.compile(r"[A-Za-z0-9_.:-]{1,200}\Z")
_BOOTSTRAP_KEYS = {
    "type", "identity", "runtime_target", "runtime_root", "env_file", "consent", "limits",
    "archive_files", "lease_seconds", "review_timeout_ms",
}
_IDENTITY_KEYS = {"sessionId", "guildId", "channelId", "participantId", "botId"}
_SCOPE_KEYS = {
    "provider", "session_id", "resident_id", "room_id", "guild_id", "channel_id", "participant_id",
}
_CONSENT_KEYS = {field.name for field in fields(VoiceSessionConsent)}
_LIMIT_KEYS = {field.name for field in fields(VoiceSessionLimits)}
_ARCHIVE_FILE_KEYS = {"source", "path", "sha256"}
_STARTUP_STAGES = {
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
}


def _emit_startup_stage(stage: str) -> None:
    if stage not in _STARTUP_STAGES:
        return
    try:
        frame = json.dumps({"type": "worker_stage", "stage": stage},
                           separators=(",", ":")).encode("utf-8") + b"\n"
        if len(frame) <= MAX_FRAME:
            _PROTOCOL_OUTPUT.write(frame)
            _PROTOCOL_OUTPUT.flush()
    except Exception:
        # Startup telemetry is advisory and must not change the worker lifecycle.
        pass


def _object_no_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _reject_constant(_value: str) -> None:
    raise ValueError("non-finite JSON number")


def _parse_frame(raw: bytes) -> dict[str, Any]:
    if len(raw) > MAX_FRAME or not raw.endswith(b"\n") or raw.endswith(b"\r\n"):
        raise ValueError("invalid worker frame")
    value = json.loads(raw[:-1].decode("utf-8", errors="strict"),
                       object_pairs_hook=_object_no_duplicates, parse_constant=_reject_constant)
    if not isinstance(value, dict):
        raise ValueError("worker frame must be an object")
    return value


def _identifier(value: object) -> bool:
    return isinstance(value, str) and _IDENTIFIER.fullmatch(value) is not None


class RuntimeVoiceWorker:
    def __init__(self, bootstrap: dict[str, Any], bootstrap_digest: str) -> None:
        if set(bootstrap) != _BOOTSTRAP_KEYS or bootstrap.get("type") != "bootstrap":
            raise ValueError("invalid worker bootstrap")
        identity = bootstrap["identity"]
        if (not isinstance(identity, dict) or set(identity) != _IDENTITY_KEYS or
                not all(_identifier(identity[key]) for key in _IDENTITY_KEYS) or
                identity["participantId"] == identity["botId"]):
            raise ValueError("invalid worker identity")
        target = VoiceRuntimeTarget.from_mapping(bootstrap["runtime_target"])
        if not isinstance(bootstrap["runtime_root"], str) or not isinstance(bootstrap["env_file"], str):
            raise ValueError("invalid worker Runtime target")

        raw_consent = bootstrap["consent"]
        if (not isinstance(raw_consent, dict) or set(raw_consent) != _CONSENT_KEYS or
                any(type(value) is not bool for value in raw_consent.values())):
            raise ValueError("invalid worker consent")
        consent = VoiceSessionConsent(**raw_consent)
        raw_limits = bootstrap["limits"]
        if (not isinstance(raw_limits, dict) or set(raw_limits) != _LIMIT_KEYS or
                any(type(value) is not int for value in raw_limits.values())):
            raise ValueError("invalid worker limits")
        limits = VoiceSessionLimits(**raw_limits)
        raw_files = bootstrap["archive_files"]
        if not isinstance(raw_files, list) or not 1 <= len(raw_files) <= 32:
            raise ValueError("explicit Archive read grants are required")
        if any(not isinstance(item, dict) or set(item) != _ARCHIVE_FILE_KEYS for item in raw_files):
            raise ValueError("invalid Archive read grants")
        archive_files = tuple(VoiceArchiveFile(**item) for item in raw_files)
        lease_seconds = bootstrap["lease_seconds"]
        review_timeout_ms = bootstrap["review_timeout_ms"]
        if (isinstance(lease_seconds, bool) or not isinstance(lease_seconds, (int, float)) or
                not math.isfinite(lease_seconds) or not 0.2 <= lease_seconds <= 5 or
                type(review_timeout_ms) is not int or not 100 <= review_timeout_ms <= 30000):
            raise ValueError("invalid worker time limits")

        self.identity = identity
        self.target = target
        self.scope = VoiceScope(
            provider="openai_live",
            session_id=identity["sessionId"],
            resident_id=target.resident_id,
            room_id=target.room_id,
            guild_id=identity["guildId"],
            channel_id=identity["channelId"],
            participant_id=identity["participantId"],
        )
        if set(asdict(self.scope)) != _SCOPE_KEYS:
            raise ValueError("invalid worker scope")
        self.bot_id = identity["botId"]
        self.review_timeout = review_timeout_ms / 1000
        self.bootstrap_digest = bootstrap_digest
        self._write_lock = Lock()
        self._review_condition = Condition()
        self._review_id = 0
        self._pending_review: dict[str, Any] | None = None
        self._closed = False
        self.bridge = None

        self.bridge = create_runtime_voice_bridge(
            runtime_target=target,
            runtime_root=bootstrap["runtime_root"],
            env_file=bootstrap["env_file"],
            scope=self.scope,
            bot_id=self.bot_id,
            limits=limits,
            consent=consent,
            archive_files=archive_files,
            disclosure_allowed=self._disclosure_allowed,
            context_review=self._context_review,
            emit=self._emit,
            history_disclosure_allowed=self._history_disclosure_allowed,
            lease_seconds=float(lease_seconds),
            startup_stage=_emit_startup_stage,
        )

    def _emit(self, message: dict[str, Any]) -> None:
        encoded = json.dumps(message, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
        frame = encoded + b"\n"
        if len(frame) > MAX_FRAME:
            raise ValueError("worker response exceeded frame limit")
        with self._write_lock:
            _PROTOCOL_OUTPUT.write(frame)
            _PROTOCOL_OUTPUT.flush()

    def _authorized(self, scope: VoiceScope) -> bool:
        bridge = self.bridge
        if self._closed or bridge is None or scope != self.scope:
            return False
        try:
            governor = bridge._governor
            return (not bridge._closed and bridge.lease.allowed(self.scope, self.bot_id) and
                    governor is not None and governor.is_session_active())
        except Exception:
            return False

    def _disclosure_allowed(self, scope: VoiceScope, text: str) -> bool:
        return type(text) is str and len(text.encode("utf-8")) <= 4096 and self._authorized(scope)

    def _history_disclosure_allowed(self, scope: VoiceScope, evidence: tuple[VoiceEvidence, ...]) -> bool:
        return (self._authorized(scope) and isinstance(evidence, tuple) and
                all(isinstance(item, VoiceEvidence) and
                    (item.participant_id is None or item.participant_id == scope.participant_id)
                    for item in evidence))

    def _context_review(self, preview: VoiceRequestPreview) -> VoiceRequestGrant | None:
        if type(preview) is not VoiceRequestPreview or not self._authorized(preview.scope):
            return None
        with self._review_condition:
            if self._closed or self._pending_review is not None or self._review_id >= 2**31 - 1:
                return None
            self._review_id += 1
            pending = {"id": self._review_id, "sha256": preview.sha256,
                       "done": False, "approved": False}
            self._pending_review = pending
        try:
            self._emit({"type": "review_request", "reviewId": pending["id"], "preview": asdict(preview)})
        except Exception:
            with self._review_condition:
                if self._pending_review is pending:
                    self._pending_review = None
                    pending["done"] = True
                    self._review_condition.notify_all()
            return None

        deadline = monotonic() + self.review_timeout + 2.0
        with self._review_condition:
            while not pending["done"] and not self._closed:
                remaining = deadline - monotonic()
                if remaining <= 0:
                    if self._pending_review is pending:
                        self._pending_review = None
                    return None
                self._review_condition.wait(remaining)
            approved = pending["approved"] is True and pending["sha256"] == preview.sha256
            if self._pending_review is pending:
                self._pending_review = None
        if approved and self._authorized(preview.scope):
            return VoiceRequestGrant.for_review(preview, approved=True)
        return None

    def _review_reply(self, message: dict[str, Any]) -> bool:
        if (set(message) != {"type", "reviewId", "approved", "sha256"} or
                type(message.get("reviewId")) is not int or type(message.get("approved")) is not bool or
                not isinstance(message.get("sha256"), str) or
                re.fullmatch(r"[0-9a-f]{64}", message["sha256"]) is None):
            return False
        with self._review_condition:
            pending = self._pending_review
            if (pending is None or pending["done"] or message["reviewId"] != pending["id"] or
                    message["sha256"] != pending["sha256"]):
                return False
            pending["approved"] = message["approved"]
            pending["done"] = True
            self._review_condition.notify_all()
        return True

    def shutdown(self, reason: str = "operator_stop") -> None:
        with self._review_condition:
            if self._closed:
                return
            self._closed = True
            pending = self._pending_review
            if pending is not None:
                pending["done"] = True
                pending["approved"] = False
            self._review_condition.notify_all()
        drained = True
        if self.bridge is not None:
            try:
                drained = self.bridge.close(reason)
            except Exception:
                drained = False
        try:
            self._emit({"type": "shutdown_ack", "bridge_closed": True,
                        "delegations_drained": drained is True})
        except Exception:
            pass

    def run(self) -> None:
        self._emit({"type": "hello", "bootstrap_digest": self.bootstrap_digest})
        while not self._closed:
            raw = sys.stdin.buffer.readline(MAX_FRAME + 1)
            if not raw:
                self.shutdown("worker_eof")
                return
            try:
                message = _parse_frame(raw)
            except Exception:
                self.shutdown("invalid_frame")
                return
            if message.get("type") == "stop" and set(message) == {"type"}:
                self.shutdown("operator_stop")
                return
            if message.get("type") == "review_result":
                if not self._review_reply(message):
                    self.shutdown("invalid_review_reply")
                    return
                continue
            self.bridge.receive(message)


def main() -> None:
    worker: RuntimeVoiceWorker | None = None
    try:
        _emit_startup_stage("module_ready")
        raw = sys.stdin.buffer.readline(MAX_FRAME + 1)
        if not raw:
            return
        _emit_startup_stage("bootstrap_received")
        digest = hashlib.sha256(raw[:-1] if raw.endswith(b"\n") else raw).hexdigest()
        bootstrap = _parse_frame(raw)
        _emit_startup_stage("bootstrap_parsed")
        _emit_startup_stage("runtime_initializing")
        worker = RuntimeVoiceWorker(bootstrap, digest)
        _emit_startup_stage("runtime_initialized")
        worker.run()
    except Exception:
        if worker is not None:
            worker.shutdown("worker_error")
        else:
            try:
                encoded = json.dumps({"type": "stop", "reason": "worker_bootstrap_failed"},
                                     separators=(",", ":")).encode("utf-8") + b"\n"
                if len(encoded) <= MAX_FRAME:
                    _PROTOCOL_OUTPUT.write(encoded)
                    _PROTOCOL_OUTPUT.flush()
            except Exception:
                pass


if __name__ == "__main__":
    main()
