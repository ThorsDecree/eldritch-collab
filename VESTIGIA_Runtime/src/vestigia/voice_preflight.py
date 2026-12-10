"""In-memory, single-use preparation for reviewing a voice provider request.

This is a trusted-host experiment. The preview can contain private text and
metadata. Expiration prevents dispatch but is not a guarantee of memory erasure
or a substitute for session consent, audience checks, or a durable governor.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import json
import math
from threading import Lock, Timer
from time import monotonic
from typing import Any
import weakref

from .voice_authority import VoiceAccessDenied
from .voice_disclosure import VoiceRequestGrant, VoiceRequestPreview, grant_matches


@dataclass(frozen=True)
class _PreparedValues:
    turn_id: str
    content: str = field(repr=False)
    model_route: str
    preview: VoiceRequestPreview = field(repr=False)


class VoiceDraftPreparation:
    """One pending first request, bound to its Runtime and authority objects."""

    def __init__(self, *, runtime: Any, authority: Any, turn_id: str, content: str,
                 model_route: str, preview: VoiceRequestPreview, lifetime_seconds: float) -> None:
        if (isinstance(lifetime_seconds, bool) or not isinstance(lifetime_seconds, (int, float)) or
                not math.isfinite(lifetime_seconds) or not 1 <= lifetime_seconds <= 300):
            raise ValueError("voice preparation lifetime must be between 1 and 300 seconds")
        self._runtime = runtime
        self._authority = authority
        self._values: _PreparedValues | None = _PreparedValues(turn_id, content, model_route, preview)
        self._clock = monotonic
        self._started_at = self._clock()
        self._deadline = self._started_at + float(lifetime_seconds)
        self._lock = Lock()
        self._timer = Timer(float(lifetime_seconds), self._expire, args=(weakref.ref(self),))
        self._timer.daemon = True
        self._finalizer = weakref.finalize(self, self._timer.cancel)
        try:
            self._timer.start()
        except Exception:
            self._values = None
            self._finalizer()
            raise

    @staticmethod
    def _expire(reference: weakref.ReferenceType[VoiceDraftPreparation]) -> None:
        preparation = reference()
        if preparation is not None:
            with preparation._lock:
                preparation._values = None

    def _expired(self) -> bool:
        now = self._clock()
        return not math.isfinite(now) or now < self._started_at or now >= self._deadline

    def _current_locked(self) -> _PreparedValues:
        if self._values is None:
            raise VoiceAccessDenied("voice preparation is unavailable")
        if self._expired():
            self._values = None
            self._finalizer()
            raise VoiceAccessDenied("voice preparation has expired")
        return self._values

    def inspect(self) -> VoiceRequestPreview:
        with self._lock:
            preview = self._current_locked().preview
        try:
            self._authority.check_active(json.loads(preview.metadata_json))
        except Exception:
            self.cancel()
            raise VoiceAccessDenied("voice preparation is no longer authorized") from None
        with self._lock:
            if self._current_locked().preview is not preview:
                raise VoiceAccessDenied("voice preparation is unavailable")
            return preview

    def cancel(self) -> bool:
        with self._lock:
            if self._values is None:
                return False
            self._values = None
            self._finalizer()
            return True

    def _take(self, runtime: Any, authority: Any, grant: VoiceRequestGrant) -> _PreparedValues:
        with self._lock:
            values = self._current_locked()
            if runtime is not self._runtime or authority is not self._authority:
                raise VoiceAccessDenied("voice preparation belongs to another authority")
            if not grant_matches(grant, values.preview):
                raise VoiceAccessDenied("voice preparation grant does not match")
            self._values = None
            self._finalizer()
            return values

    def _check_deadline(self) -> None:
        if self._expired():
            raise VoiceAccessDenied("voice preparation has expired")
