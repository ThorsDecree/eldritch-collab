"""In-memory review of the exact Runtime request for an experimental voice turn.

The reviewer is a trusted host component, not an identity or consent verifier.
The snapshot can contain private context and must not be logged or sent to the
voice model. A grant applies to exactly one rendered request and destination.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
import hashlib
import json
import re
from typing import Any

from .endpoint_identity import endpoint_fingerprint
from .models import PromptCacheBreakpoint, ProviderRequest
from .voice_continuity import VoiceScope


@dataclass(frozen=True)
class VoicePromptMessage:
    role: str
    content: str = field(repr=False)


@dataclass(frozen=True)
class VoiceRequestPreview:
    """The exact in-memory request a trusted reviewer is being asked to approve."""

    scope: VoiceScope = field(repr=False)
    delegation_id: str = field(repr=False)
    turn_id: str = field(repr=False)
    model_route: str
    provider: str
    model: str
    endpoint: str | None = field(repr=False)
    messages: tuple[VoicePromptMessage, ...] = field(repr=False)
    metadata_json: str = field(repr=False)
    cache_breakpoint: PromptCacheBreakpoint | None = field(repr=False)
    sha256: str


@dataclass(frozen=True)
class VoiceRequestGrant:
    """Approval of one preview; this object does not prove who approved it."""

    sha256: str

    @classmethod
    def for_review(cls, preview: VoiceRequestPreview, *, approved: bool) -> VoiceRequestGrant:
        if type(preview) is not VoiceRequestPreview or approved is not True:
            raise ValueError("explicit request approval is required")
        return cls(preview.sha256)


def _declared_destination(provider: Any, route: str) -> tuple[str, str, str | None]:
    identity_fn = getattr(provider, "admission_identity", None)
    if not callable(identity_fn):
        raise ValueError("provider request identity is unavailable")
    identity = identity_fn(route)
    if (type(identity) is not dict or set(identity) != {"provider", "model"} or
            any(not isinstance(identity[key], str) or not identity[key] or
                identity[key] != identity[key].strip() or len(identity[key]) > 300 or
                any(ord(c) < 32 or ord(c) == 127 for c in identity[key])
                for key in ("provider", "model"))):
        raise ValueError("provider request identity is unavailable")
    endpoint_fn = getattr(provider, "admission_endpoint", None)
    endpoint = endpoint_fn(route) if callable(endpoint_fn) else None
    if endpoint is not None:
        endpoint_fingerprint(endpoint)  # Reject credentials, query strings and invalid URLs.
    return identity["provider"], identity["model"], endpoint


def preview_voice_request(scope: VoiceScope, delegation_id: str, request: ProviderRequest,
                          provider: Any) -> VoiceRequestPreview:
    """Freeze and fingerprint all provider-request fields plus declared destination."""
    if (type(scope) is not VoiceScope or not isinstance(delegation_id, str) or
            type(request) is not ProviderRequest or not isinstance(request.turn_id, str) or
            not isinstance(request.model_route, str) or type(request.metadata) is not dict or
            type(request.messages) is not tuple or not request.messages):
        raise ValueError("invalid voice provider request")
    messages: list[VoicePromptMessage] = []
    for message in request.messages:
        if (type(message) is not dict or set(message) != {"role", "content"} or
                message["role"] not in {"system", "developer", "user", "assistant"} or
                not isinstance(message["content"], str)):
            raise ValueError("unsupported voice provider message")
        messages.append(VoicePromptMessage(message["role"], message["content"]))
    breakpoint = request.cache_breakpoint
    if breakpoint is not None and type(breakpoint) is not PromptCacheBreakpoint:
        raise ValueError("invalid voice cache breakpoint")
    provider_name, model, endpoint = _declared_destination(provider, request.model_route)
    metadata_json = json.dumps(request.metadata, ensure_ascii=False, sort_keys=True,
                               separators=(",", ":"), allow_nan=False)
    body = {
        "schema": "vestigia.voice-provider-review.v0.1", "scope": asdict(scope),
        "delegation_id": delegation_id, "turn_id": request.turn_id, "model_route": request.model_route,
        "provider": provider_name, "model": model, "endpoint": endpoint,
        "messages": [asdict(message) for message in messages],
        "metadata": json.loads(metadata_json),
        "cache_breakpoint": asdict(breakpoint) if breakpoint is not None else None,
    }
    raw = json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                     allow_nan=False).encode("utf-8", errors="strict")
    if len(raw) > 4 * 1024 * 1024:
        raise ValueError("voice provider request exceeds review limit")
    return VoiceRequestPreview(scope, delegation_id, request.turn_id, request.model_route,
                               provider_name, model, endpoint, tuple(messages), metadata_json,
                               breakpoint, hashlib.sha256(raw).hexdigest())


def grant_matches(grant: object, preview: VoiceRequestPreview) -> bool:
    return (type(grant) is VoiceRequestGrant and isinstance(grant.sha256, str) and
            re.fullmatch(r"[0-9a-f]{64}", grant.sha256) is not None and grant.sha256 == preview.sha256)
