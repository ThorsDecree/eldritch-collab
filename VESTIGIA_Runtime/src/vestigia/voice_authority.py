"""Narrow authority for voice-delegated Archive reads and resident stop control.

This is an in-process application boundary for trusted Runtime composition,
not an OS sandbox or a Discord identity/consent verifier. A future adapter must
provide authoritative session and disclosure callbacks and prevent stale state.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
from pathlib import PurePosixPath
import re
from threading import Lock
from types import MappingProxyType
from typing import Any, Callable, Sequence

from .voice_continuity import VoiceScope
from .voice_disclosure import VoiceRequestGrant, VoiceRequestPreview, grant_matches, preview_voice_request


class VoiceAccessDenied(PermissionError):
    """A voice request failed closed without including private content."""


@dataclass(frozen=True)
class VoiceArchiveFile:
    source: str
    path: str
    sha256: str


@dataclass(frozen=True)
class VoiceDraft:
    turn_id: str
    text: str
    provider: str
    model: str
    delivery: str = "unknown"


def _path_is_safe(value: object) -> bool:
    if not isinstance(value, str) or not value or len(value) > 500:
        return False
    if "\\" in value or ":" in value or any(ord(c) < 32 or ord(c) == 127 for c in value):
        return False
    path = PurePosixPath(value)
    return (not path.is_absolute() and path.as_posix() == value and
            all(part not in {"", ".", ".."} and part.rstrip(" .") == part for part in value.split("/")))


class VoiceReadAuthority:
    """A per-delegation grant for pinned Archive reads and resident stop control.

    ``active`` and ``disclosure_allowed`` are trusted, nonblocking policy hooks;
    neither is supplied by the voice model. The adapter must bind and maintain
    their real identity, audience, consent, revocation and cancellation state.
    An in-progress provider or MCP call may not stop immediately on revocation.
    """

    def __init__(self, *, scope: VoiceScope, delegation_id: str,
                 files: Sequence[VoiceArchiveFile], active: Callable[[VoiceScope, str], bool],
                 disclosure_allowed: Callable[[VoiceScope, str], bool],
                 context_review: Callable[[VoiceRequestPreview], VoiceRequestGrant | None] | None = None,
                 audit_retention_consent: bool = False, max_reads: int = 2,
                 max_model_calls: int = 2) -> None:
        if audit_retention_consent is not True:
            raise VoiceAccessDenied("voice audit retention consent is required")
        if not isinstance(scope, VoiceScope) or not all(
            isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_.:-]{1,200}", value)
            for value in asdict(scope).values()
        ):
            raise ValueError("invalid voice scope")
        if not isinstance(delegation_id, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,200}", delegation_id):
            raise ValueError("invalid voice delegation")
        if not callable(active) or not callable(disclosure_allowed) or not callable(context_review):
            raise VoiceAccessDenied("voice session, request review and disclosure policy are required")
        if type(max_reads) is not int or not 1 <= max_reads <= 4:
            raise ValueError("invalid voice read limit")
        if type(max_model_calls) is not int or not 1 <= max_model_calls <= 4:
            raise ValueError("invalid voice model-call limit")
        if not isinstance(files, (tuple, list)) or not 1 <= len(files) <= 32:
            raise ValueError("invalid voice file grants")
        approved: dict[tuple[str, str], str] = {}
        for item in files:
            if (not isinstance(item, VoiceArchiveFile) or item.source not in {"live", "snapshot"}
                    or not _path_is_safe(item.path) or not isinstance(item.sha256, str)
                    or not re.fullmatch(r"[0-9a-f]{64}", item.sha256)):
                raise ValueError("invalid voice file grant")
            key = (item.source, item.path)
            if key in approved:
                raise ValueError("duplicate voice file grant")
            approved[key] = item.sha256
        self._scope = scope
        self._delegation_id = delegation_id
        self._files = MappingProxyType(approved)
        self._active = active
        self._disclosure_allowed = disclosure_allowed
        self._context_review = context_review
        self._max_reads = max_reads
        self._reads = 0
        self._max_model_calls = max_model_calls
        self._model_calls = 0
        self._reviewed_requests: set[str] = set()
        self._resident_stop_requested = False
        self._lock = Lock()

    @property
    def scope(self) -> VoiceScope:
        return self._scope

    @property
    def delegation_id(self) -> str:
        return self._delegation_id

    def check_active(self, context: dict[str, Any]) -> None:
        expected = {
            "interface": "discord_voice", "invocation": "voice_delegation",
            "resident_id": self.scope.resident_id, "room_id": self.scope.room_id,
            "guild_id": self.scope.guild_id, "channel_id": self.scope.channel_id,
            "participant_id": self.scope.participant_id, "voice_session_id": self.scope.session_id,
            "voice_delegation_id": self.delegation_id,
        }
        if any(context.get(key) != value for key, value in expected.items()):
            raise VoiceAccessDenied("voice session scope is not authorized")
        with self._lock:
            if self._resident_stop_requested:
                raise VoiceAccessDenied("resident withdrew from the voice session")
        target = context.get("delivery_target")
        if target != {"kind": "discord_voice_channel", "id": self.scope.channel_id}:
            raise VoiceAccessDenied("voice audience is not authorized")
        try:
            allowed = self._active(self.scope, self.delegation_id) is True
        except Exception:
            allowed = False
        if not allowed:
            raise VoiceAccessDenied("voice session is no longer authorized")

    def request_resident_stop(self) -> None:
        with self._lock:
            self._resident_stop_requested = True

    def check_payload(self, payload: dict[str, Any], *, kind: str, context: dict[str, Any]) -> None:
        self.check_active(context)
        if kind != "tool_action" or not isinstance(payload, dict):
            raise VoiceAccessDenied("voice capability is not permitted")
        if payload.get("action") == "voice.session.stop":
            if (set(payload) - {"action", "source", "after"} or
                    payload.get("after", "finish") != "finish"):
                raise VoiceAccessDenied("voice session stop arguments are not permitted")
            return
        if set(payload) - {"action", "source", "path", "max_chars", "after"}:
            raise VoiceAccessDenied("voice capability arguments are not permitted")
        maximum = payload.get("max_chars")
        if (payload.get("action") != "mcp.archive.read_text" or
                payload.get("after", "continue") != "continue" or
                type(maximum) is not int or not 500 <= maximum <= 4000):
            raise VoiceAccessDenied("voice capability is not permitted")
        source, path = payload.get("source"), payload.get("path")
        if not isinstance(source, str) or not isinstance(path, str) or (source, path) not in self._files:
            raise VoiceAccessDenied("voice Archive file is not approved")

    def authorize_model_call(
        self,
        request: Any,
        provider: Any,
        context: dict[str, Any],
        *,
        prepared_grant: VoiceRequestGrant | None = None,
        review_dispatch: Callable[
            [Callable[[VoiceRequestPreview], VoiceRequestGrant | None], VoiceRequestPreview],
            VoiceRequestGrant | None,
        ] | None = None,
    ) -> None:
        """Review the complete request and count this application-level call.

        The reviewer is a trusted host callback. Its grant does not establish
        actual human consent or prevent SDK retries and in-flight requests.
        ``review_dispatch`` may invoke it on another thread while releasing a
        caller's Runtime lock; such callbacks must be thread-safe.
        """
        self.check_active(context)
        with self._lock:
            if self._model_calls >= self._max_model_calls:
                raise VoiceAccessDenied("voice model-call limit reached")
        try:
            self.check_active(request.metadata)
            preview = preview_voice_request(self.scope, self.delegation_id, request, provider)
            if prepared_grant is not None:
                grant = prepared_grant
            elif review_dispatch is not None:
                grant = review_dispatch(self._context_review, preview)
            else:
                grant = self._context_review(preview)
            self.check_active(context)
            self.check_active(request.metadata)
            current = preview_voice_request(self.scope, self.delegation_id, request, provider)
            self.check_active(context)
            self.check_active(request.metadata)
        except Exception:
            raise VoiceAccessDenied("voice provider request was not approved") from None
        if not grant_matches(grant, preview) or current.sha256 != preview.sha256:
            raise VoiceAccessDenied("voice provider request was not approved")
        with self._lock:
            if self._model_calls >= self._max_model_calls:
                raise VoiceAccessDenied("voice model-call limit reached")
            if preview.sha256 in self._reviewed_requests:
                raise VoiceAccessDenied("voice provider request grant was already used")
            self._reviewed_requests.add(preview.sha256)
            self._model_calls += 1
        self.check_active(context)

    def authorize_request(self, spec: Any, payload: dict[str, Any], context: dict[str, Any]) -> None:
        if context.get("source_envelope") != "TOOL_ACTION":
            raise VoiceAccessDenied("voice capability envelope is not permitted")
        self.check_payload(payload, kind="tool_action", context=context)
        if spec.name == "voice.session.stop":
            if (payload.get("action") != spec.name or spec.outward_facing or
                    spec.confirmation != "none" or spec.result_visibility != "resident_private" or
                    not spec.dispatchable_via_tool_action or
                    tuple(spec.effects) != ("database:write_voice_invitation",)):
                raise VoiceAccessDenied("voice session stop contract changed")
            return
        if (spec.name != "mcp.archive.read_text" or spec.outward_facing or
                spec.confirmation != "none" or spec.result_visibility != "resident_private" or
                not spec.dispatchable_via_tool_action or
                tuple(spec.effects) != ("filesystem:read", "process:spawn_local")):
            raise VoiceAccessDenied("voice capability contract changed")
        with self._lock:
            if self._reads >= self._max_reads:
                raise VoiceAccessDenied("voice Archive read limit reached")
            self._reads += 1

    def authorize_result(self, payload: dict[str, Any], result: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
        if isinstance(payload, dict) and payload.get("action") == "voice.session.stop":
            if (not self._resident_stop_requested or
                    result != {"status": "resident_withdrawn", "boundary": "The voice session is stopping now."}):
                raise VoiceAccessDenied("voice session stop result is not approved")
            return result
        self.check_active(context)
        if not isinstance(result, dict):
            raise VoiceAccessDenied("voice Archive result is not approved")
        source, path = payload.get("source"), payload.get("path")
        expected = self._files.get((source, path))
        text = result.get("content")
        try:
            raw = text.encode("utf-8", errors="strict") if isinstance(text, str) else b""
        except UnicodeError:
            raise VoiceAccessDenied("voice Archive result is not approved") from None
        size = result.get("size")
        if (expected is None or not isinstance(text, str) or type(size) is not int or not 0 <= size <= 16000 or
                result.get("source") != source or result.get("path") != path or
                result.get("snapshot_status") != "same_snapshot" or type(result.get("byte_start")) is not int or
                result.get("byte_start") != 0 or type(result.get("byte_end")) is not int or
                result.get("byte_end") != size or len(raw) != size or result.get("next_cursor") is not None or
                result.get("content_truncated") is not False or result.get("content_sha256") != expected or
                hashlib.sha256(raw).hexdigest() != expected):
            raise VoiceAccessDenied("voice Archive result is not approved")
        self.check_active(context)
        # An MCP response can contain additional fields. Only the approved
        # content and fixed provenance may enter Runtime receipts or inference.
        return {"source": source, "path": path, "content": text, "size": size,
                "byte_start": 0, "byte_end": size, "content_sha256": expected,
                "snapshot_status": "same_snapshot", "next_cursor": None,
                "content_truncated": False}

    def authorize_output(self, text: str, context: dict[str, Any]) -> None:
        self.check_active(context)
        if not isinstance(text, str) or not text.strip() or "[[" in text:
            raise VoiceAccessDenied("voice draft is not eligible for disclosure")
        try:
            allowed = self._disclosure_allowed(self.scope, text) is True
        except Exception:
            allowed = False
        if not allowed:
            raise VoiceAccessDenied("voice draft is not eligible for disclosure")
        self.check_active(context)
