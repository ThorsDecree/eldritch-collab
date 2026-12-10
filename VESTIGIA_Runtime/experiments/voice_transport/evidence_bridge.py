"""Translate synthetic/coordinator snapshots into provider-neutral evidence.

This does not connect a live session to Runtime or grant retention permission.
Only snapshots obtained while the coordinator is still active are available;
its cleanup intentionally clears in-memory fragments.
"""
from __future__ import annotations

import re
from typing import Any

from vestigia.voice_continuity import VoiceEvidence, VoiceScope


_FRAGMENT_FIELDS = {
    "eventId", "sequence", "kind", "participantId", "text", "startMs", "endMs", "delivery",
}
_SNAPSHOT_FIELDS = {
    "sessionId", "guildId", "channelId", "participantId", "delegationId", "offsetMs", "fragments",
    "freshInputSequences", "transcriptCompleteness", "generatedAudioDelivery",
}


def snapshot_to_evidence(scope: VoiceScope, snapshot: dict[str, Any]) -> tuple[VoiceEvidence, ...]:
    if not isinstance(scope, VoiceScope) or not isinstance(snapshot, dict) or set(snapshot) != _SNAPSHOT_FIELDS:
        raise ValueError("invalid delegation snapshot")
    if (snapshot["sessionId"] != scope.session_id or snapshot["guildId"] != scope.guild_id or
            snapshot["channelId"] != scope.channel_id or snapshot["participantId"] != scope.participant_id):
        raise PermissionError("delegation snapshot does not match the authorized scope")
    if snapshot["transcriptCompleteness"] != "provisional" or snapshot["generatedAudioDelivery"] != "unknown":
        raise ValueError("delegation evidence must remain provisional")
    if (not isinstance(snapshot["delegationId"], str) or
            not re.fullmatch(r"[A-Za-z0-9_.:-]{1,200}", snapshot["delegationId"]) or
            type(snapshot["offsetMs"]) is not int or snapshot["offsetMs"] < 0):
        raise ValueError("invalid delegation snapshot identity")
    fragments = snapshot["fragments"]
    if not isinstance(fragments, list) or not 0 < len(fragments) <= 100:
        raise ValueError("invalid transcript fragment batch")
    result = []
    last_sequence = 0
    event_ids: set[str] = set()
    for fragment in fragments:
        if not isinstance(fragment, dict) or set(fragment) != _FRAGMENT_FIELDS:
            raise ValueError("invalid transcript fragment fields")
        sequence = fragment["sequence"]
        if type(sequence) is not int or sequence <= last_sequence:
            raise ValueError("transcript fragments must remain in delivery order")
        last_sequence = sequence
        event_id = fragment["eventId"]
        if (not isinstance(event_id, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,200}", event_id)
                or event_id in event_ids):
            raise ValueError("invalid or duplicate transcript event")
        event_ids.add(event_id)
        if (not isinstance(fragment["text"], str) or not fragment["text"] or
                type(fragment["startMs"]) is not int or type(fragment["endMs"]) is not int or
                not 0 <= fragment["startMs"] <= fragment["endMs"] <= 86_400_000 or
                fragment["startMs"] > snapshot["offsetMs"]):
            raise ValueError("invalid transcript fragment")
        if fragment["kind"] == "participant_transcript":
            if fragment["participantId"] != scope.participant_id or fragment["delivery"] is not None:
                raise PermissionError("participant transcript does not match the authorized scope")
            result.append(VoiceEvidence(
                event_id=fragment["eventId"], kind="input_transcript", text=fragment["text"],
                participant_id=fragment["participantId"], start_ms=fragment["startMs"], end_ms=fragment["endMs"],
            ))
        elif fragment["kind"] == "generated_audio_transcript":
            if fragment["participantId"] is not None or fragment["delivery"] != "unknown":
                raise ValueError("generated audio delivery must remain unknown")
            result.append(VoiceEvidence(
                event_id=fragment["eventId"], kind="output_transcript", text=fragment["text"],
                start_ms=fragment["startMs"], end_ms=fragment["endMs"],
            ))
        else:
            raise ValueError("unsupported transcript fragment kind")
    # append_voice_evidence validates text, event IDs, and intervals before any
    # write; this translation alone neither grants permission nor saves data.
    return tuple(result)
