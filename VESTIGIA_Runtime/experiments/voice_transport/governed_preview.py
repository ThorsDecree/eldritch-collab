"""Synthetic governed Runtime preview; no Discord connection or IPC."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Sequence

from evidence_bridge import snapshot_to_evidence
from runtime_preview import message_from_snapshot
from vestigia.runtime import CoreRuntime
from vestigia.voice_authority import VoiceArchiveFile, VoiceDraft, VoiceReadAuthority
from vestigia.voice_continuity import VoiceEvidence, VoiceScope, append_voice_evidence
from vestigia.voice_disclosure import VoiceRequestGrant, VoiceRequestPreview
from vestigia.voice_governor import VoiceSessionGovernor


@dataclass(frozen=True)
class GovernedVoiceResult:
    status: str
    draft: VoiceDraft | None = None
    previous_status: str | None = None


def governed_preview(runtime: CoreRuntime, snapshot: dict[str, Any], *, governor: VoiceSessionGovernor,
                     files: Sequence[VoiceArchiveFile], disclosure_allowed: Callable[[VoiceScope, str], bool],
                     context_review: Callable[[VoiceRequestPreview], VoiceRequestGrant | None],
                     history_disclosure_allowed: Callable[[VoiceScope, tuple[VoiceEvidence, ...]], bool] | None = None,
                     history_lock: Any | None = None,
                     model_route: str = "default", max_reads: int = 2,
                     on_stage: Callable[[str], None] | None = None) -> GovernedVoiceResult:
    def stage(name: str) -> None:
        if on_stage is not None:
            try:
                on_stage(name)
            except Exception:
                pass

    stage("input_validation")
    if not isinstance(governor, VoiceSessionGovernor) or not isinstance(snapshot, dict):
        raise ValueError("voice governor and snapshot are required")
    if (runtime.db.path.resolve() != governor.db.path.resolve() or
            runtime.resident_id != governor.scope.resident_id or runtime.room_id != governor.scope.room_id):
        raise ValueError("voice governor does not match the Runtime home")
    delegation_id = snapshot.get("delegationId")
    if (governor.consent.transcript_retention and governor.consent.room_history and
            (not callable(history_disclosure_allowed) or history_lock is None)):
        raise PermissionError("separate transcript and room-history policy hooks are required")
    stage("evidence_snapshot")
    evidence = snapshot_to_evidence(governor.scope, snapshot)
    message = message_from_snapshot(governor.scope, snapshot, delegation_id=delegation_id)

    def session_authorized(scope: VoiceScope, scoped_delegation_id: str) -> bool:
        if not governor.is_authorized(scope, scoped_delegation_id):
            return False
        try:
            with runtime.db.connect() as connection:
                invitation = connection.execute(
                    """SELECT decision FROM runtime_voice_invitations
                       WHERE voice_session_id=? AND status='session_started'""",
                    (scope.session_id,),
                ).fetchone()
        except Exception:
            return False
        return not invitation or invitation["decision"] != "resident_withdrawn"

    # Validate the authority before claiming a request. Its active callback will
    # only become true once the governor has atomically claimed that ID.
    authority = VoiceReadAuthority(
        scope=governor.scope, delegation_id=delegation_id, files=files,
        active=session_authorized, disclosure_allowed=disclosure_allowed,
        context_review=context_review,
        audit_retention_consent=True, max_reads=max_reads,
        max_model_calls=governor.limits.model_calls_per_delegation,
    )
    stage("governor_claim")
    claim = governor.claim(delegation_id)
    if claim.status == "duplicate":
        return GovernedVoiceResult("duplicate", previous_status=claim.previous_status)
    preparation = None
    evidence_attempted = False

    def persist_evidence() -> None:
        if not (governor.consent.transcript_retention and governor.consent.room_history):
            return
        with history_lock:
            append_voice_evidence(
                runtime.db, governor.scope, evidence,
                retention_consent=governor.consent.transcript_retention,
                room_history_consent=governor.consent.room_history,
                authorized=lambda scope: governor.is_authorized(scope, delegation_id),
                disclosure_allowed=history_disclosure_allowed,
            )

    try:
        stage("draft_preparation")
        preparation = runtime.prepare_voice_draft(message, authority=authority, model_route=model_route)
        preview = preparation.inspect()
        stage("request_review")
        grant = context_review(preview)
        stage("model_completion" if grant is not None else "request_review_denied")
        draft = runtime.complete_prepared_voice_draft(
            preparation, authority=authority, grant=grant
        )
        if governor.is_session_active():
            # Save after draft generation so the current utterance is not
            # duplicated in its own inference context. The history writer and
            # provider request remain separate evidence; neither establishes
            # that the draft was spoken.
            evidence_attempted = True
            stage("history_persistence")
            persist_evidence()
    except BaseException:
        if preparation is not None:
            preparation.cancel()
        # Retain consented transcript evidence even when inference or review
        # fails, but never after authorization has been withdrawn.
        if not evidence_attempted:
            evidence_attempted = True
            try:
                if (governor.consent.transcript_retention and governor.consent.room_history and
                        governor.is_authorized(governor.scope, delegation_id)):
                    persist_evidence()
            except Exception:
                pass
        try:
            governor.finish(delegation_id, "uncertain")
        except Exception:
            # A persisted claimed state also prevents a retry and means unknown.
            pass
        raise
    if not governor.is_session_active():
        stage("governor_finish")
        governor.finish(delegation_id, "suppressed")
        return GovernedVoiceResult("suppressed")
    stage("governor_finish")
    governor.finish(delegation_id, "completed")
    if not governor.is_session_active():
        return GovernedVoiceResult("suppressed")
    return GovernedVoiceResult("completed", draft=draft)
