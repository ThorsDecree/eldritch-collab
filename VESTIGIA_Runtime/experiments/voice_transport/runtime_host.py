"""Trusted-host factory for a Runtime-bound experimental voice session.

This composes an already-authorized Runtime home with the governed bridge. It
does not launch Discord, create a provider session, choose consent, approve
context, or grant Archive files. Call it from a dedicated worker whose process
environment excludes Discord credentials and unrelated provider overrides.
"""
from __future__ import annotations

from dataclasses import asdict
import math
from pathlib import Path
import re
from typing import Callable, Sequence

from session_bridge import GovernedSessionBridge
from runtime_target import VoiceRuntimeTarget
from vestigia.runtime import CoreRuntime
from vestigia.voice_authority import VoiceArchiveFile
from vestigia.voice_continuity import VoiceEvidence, VoiceScope
from vestigia.voice_disclosure import VoiceRequestGrant, VoiceRequestPreview
from vestigia.voice_governor import VoiceSessionConsent, VoiceSessionLimits

_IDENTIFIER = re.compile(r"[A-Za-z0-9_.:-]{1,200}\Z")


def _report_startup_stage(callback: Callable[[str], None] | None, stage: str) -> None:
    if callback is None:
        return
    try:
        callback(stage)
    except Exception:
        # Startup telemetry is advisory and must not affect bridge construction.
        pass


def create_runtime_voice_bridge(
    *,
    runtime_target: VoiceRuntimeTarget,
    runtime_root: str | Path | None = None,
    env_file: str | Path,
    scope: VoiceScope,
    bot_id: str,
    limits: VoiceSessionLimits,
    consent: VoiceSessionConsent,
    archive_files: Sequence[VoiceArchiveFile],
    disclosure_allowed: Callable[[VoiceScope, str], bool],
    context_review: Callable[[VoiceRequestPreview], VoiceRequestGrant | None],
    emit: Callable[[dict], None],
    history_disclosure_allowed: Callable[[VoiceScope, tuple[VoiceEvidence, ...]], bool] | None = None,
    lease_seconds: float = 2.0,
    startup_stage: Callable[[str], None] | None = None,
) -> GovernedSessionBridge:
    """Load exactly the selected Runtime home and bind it to one voice session.

    The caller supplies all consent, disclosure, review, audience, limit, and
    Archive-read decisions. The explicit Runtime root must contain both the
    selected home and env file; by default it is the selected home. Env-file
    contents are never returned or logged by this factory.
    """
    if not isinstance(runtime_target, VoiceRuntimeTarget):
        raise ValueError("an explicit voice Runtime target is required")
    if not isinstance(scope, VoiceScope):
        raise ValueError("an explicit voice session scope is required")
    if (not isinstance(bot_id, str) or not _IDENTIFIER.fullmatch(bot_id) or
            bot_id == scope.participant_id or
            any(not isinstance(value, str) or not _IDENTIFIER.fullmatch(value)
                for value in (scope.provider, scope.session_id, scope.resident_id,
                              scope.room_id, scope.guild_id, scope.channel_id, scope.participant_id))):
        raise ValueError("voice session and bot identities are invalid")
    if (runtime_target.resident_id != scope.resident_id or
            runtime_target.room_id != scope.room_id):
        raise ValueError("voice Runtime target does not match the session resident and room")
    if not isinstance(consent, VoiceSessionConsent):
        raise ValueError("explicit voice session consent is required")
    if any(type(value) is not bool for value in asdict(consent).values()):
        raise ValueError("voice consent choices must be explicit booleans")
    if (consent.participation is not True or consent.external_audio_processing is not True or
            consent.backend_inference is not True or consent.audit_retention is not True):
        raise PermissionError("voice, provider-processing, Runtime-inference, and audit consent are required")
    if not isinstance(limits, VoiceSessionLimits):
        raise ValueError("explicit voice session limits are required")
    if (isinstance(lease_seconds, bool) or not isinstance(lease_seconds, (int, float)) or
            lease_seconds < 0.2 or lease_seconds > 5 or not math.isfinite(lease_seconds)):
        raise ValueError("audience lease must be between 0.2 and 5 seconds")
    if (not isinstance(archive_files, Sequence) or isinstance(archive_files, (str, bytes)) or
            not 1 <= len(archive_files) <= 32):
        raise ValueError("between one and 32 explicit Archive read grants are required")
    selected_files = tuple(archive_files)
    if any(not isinstance(item, VoiceArchiveFile) for item in selected_files):
        raise ValueError("Archive read grants must be explicit VoiceArchiveFile records")
    if not all(callable(callback) for callback in (disclosure_allowed, context_review, emit)):
        raise ValueError("trusted disclosure, exact-request review, and transport callbacks are required")
    if (consent.transcript_retention and consent.room_history and
            not callable(history_disclosure_allowed)):
        raise ValueError("transcript and room-history consent require a history disclosure policy")

    try:
        raw_env = Path(env_file).expanduser()
        if not raw_env.is_absolute():
            raise ValueError("Runtime environment file path must be absolute")
        selected_env = raw_env.resolve(strict=True)
    except (OSError, RuntimeError, TypeError, ValueError) as exc:
        raise ValueError("Runtime environment file is unavailable") from exc
    if not selected_env.is_file():
        raise ValueError("Runtime environment file must be a regular file")
    try:
        raw_root = Path(runtime_root if runtime_root is not None else runtime_target.home_path).expanduser()
        if not raw_root.is_absolute():
            raise ValueError("Runtime root path must be absolute")
        selected_root = raw_root.resolve(strict=True)
    except (OSError, RuntimeError, TypeError, ValueError) as exc:
        raise ValueError("Runtime root is unavailable") from exc
    if not selected_root.is_dir():
        raise ValueError("Runtime root must be a directory")
    try:
        runtime_target.home_path.relative_to(selected_root)
        selected_env.relative_to(selected_root)
    except ValueError as exc:
        raise ValueError("Runtime home and environment file must be inside the selected Runtime root") from exc

    _report_startup_stage(startup_stage, "runtime_home_initializing")
    runtime = CoreRuntime.from_home(
        runtime_target.home_path, env_file=selected_env, startup_stage=startup_stage
    )
    _report_startup_stage(startup_stage, "runtime_home_initialized")
    runtime_target.require_match(runtime, scope)
    return GovernedSessionBridge(
        runtime,
        scope,
        bot_id=bot_id,
        runtime_target=runtime_target,
        limits=limits,
        consent=consent,
        files=selected_files,
        disclosure_allowed=disclosure_allowed,
        context_review=context_review,
        emit=emit,
        history_disclosure_allowed=history_disclosure_allowed,
        lease_seconds=lease_seconds,
    )
