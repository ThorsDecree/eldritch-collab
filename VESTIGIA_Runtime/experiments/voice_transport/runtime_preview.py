"""Synthetic adapter from a delegation snapshot to an unspoken Runtime draft.

This is not wired to Discord, does not implement IPC, and must not be used for
real sessions until its trusted authority, retention and budget hooks exist.
"""
from __future__ import annotations

from typing import Any

from evidence_bridge import snapshot_to_evidence
from vestigia.models import NormalizedMessage
from vestigia.runtime import CoreRuntime
from vestigia.voice_authority import VoiceAccessDenied, VoiceDraft, VoiceReadAuthority
from vestigia.voice_continuity import VoiceScope


def message_from_snapshot(scope: VoiceScope, snapshot: dict[str, Any], *, delegation_id: str) -> NormalizedMessage:
    snapshot_to_evidence(scope, snapshot)
    if snapshot["delegationId"] != delegation_id:
        raise VoiceAccessDenied("voice delegation does not match the authorized request")
    fresh = snapshot["freshInputSequences"]
    if (not isinstance(fresh, list) or not fresh or len(fresh) > 100 or
            any(type(value) is not int or value < 1 for value in fresh) or
            fresh != sorted(set(fresh))):
        raise VoiceAccessDenied("fresh voice input is not valid")
    fresh_set = set(fresh)
    selected = [fragment for fragment in snapshot["fragments"] if fragment["sequence"] in fresh_set]
    if ([fragment["sequence"] for fragment in selected] != fresh or
            any(fragment["kind"] != "participant_transcript" for fragment in selected)):
        raise VoiceAccessDenied("fresh voice input is not attributed to the participant")
    text = "".join(fragment["text"] for fragment in selected)
    if not text.strip():
        raise VoiceAccessDenied("fresh voice input is empty")
    return NormalizedMessage(content=text, interface="discord_voice", speaker_id=scope.participant_id,
                             room_id=scope.room_id)


def preview_snapshot(runtime: CoreRuntime, snapshot: dict[str, Any], *,
                     authority: VoiceReadAuthority, model_route: str = "default") -> VoiceDraft:
    if not isinstance(authority, VoiceReadAuthority):
        raise VoiceAccessDenied("voice authority is required")
    message = message_from_snapshot(authority.scope, snapshot, delegation_id=authority.delegation_id)
    return runtime.preview_voice_draft(message, authority=authority, model_route=model_route)
