"""Consent-gated handoff records for Discord voice invitations.

Invitation rows contain routing identifiers and state only. Message bodies and
transcripts remain in their existing Runtime surfaces and are not copied here.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import re
from typing import Any

from .db import ContinuityDB
from .utils import new_id


_DISCORD_ID = re.compile(r"^[0-9]{17,20}$")
_SESSION_ID = re.compile(r"^[A-Za-z0-9_.:-]{1,200}$")
_STATUSES = (
    "pending_resident", "resident_accepted", "resident_declined",
    "awaiting_human", "human_approved", "human_declined",
    "session_started", "session_completed", "session_failed", "expired",
)
_SCHEMA = """
CREATE TABLE IF NOT EXISTS runtime_voice_invitations (
    id TEXT PRIMARY KEY,
    resident_id TEXT NOT NULL,
    room_id TEXT NOT NULL,
    guild_id TEXT NOT NULL,
    invite_channel_id TEXT NOT NULL,
    voice_channel_id TEXT NOT NULL,
    participant_id TEXT NOT NULL,
    resident_bot_id TEXT NOT NULL,
    message_id TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN (
        'pending_resident', 'resident_accepted', 'resident_declined',
        'awaiting_human', 'human_approved', 'human_declined',
        'session_started', 'session_completed', 'session_failed', 'expired'
    )),
    decision TEXT,
    retain_transcript_and_room_history INTEGER NOT NULL DEFAULT 0 CHECK (
        retain_transcript_and_room_history IN (0, 1)
    ),
    human_retain_transcript_and_room_history INTEGER CHECK (
        human_retain_transcript_and_room_history IN (0, 1)
    ),
    response_turn_id TEXT,
    voice_session_id TEXT,
    expires_at TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (guild_id, invite_channel_id, message_id)
);
CREATE INDEX IF NOT EXISTS idx_runtime_voice_invitations_ready
ON runtime_voice_invitations(status, expires_at, created_at);
"""


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _timestamp(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat()


def _validate_scope_id(value: Any, label: str) -> str:
    text = str(value or "").strip()
    if not _DISCORD_ID.fullmatch(text):
        raise ValueError(f"invalid voice invitation {label}")
    return text


class VoiceInvitationService:
    """Create and resolve one narrowly scoped invitation at a time."""

    def __init__(self, db: ContinuityDB, resident_id: str, room_id: str) -> None:
        self.db = db
        self.resident_id = str(resident_id)
        self.room_id = str(room_id)
        with self.db.connect() as connection:
            connection.executescript(_SCHEMA)
            columns = {str(row["name"]) for row in connection.execute(
                "PRAGMA table_info(runtime_voice_invitations)"
            ).fetchall()}
            if "voice_session_id" not in columns:
                connection.execute(
                    "ALTER TABLE runtime_voice_invitations ADD COLUMN voice_session_id TEXT"
                )
            if "retain_transcript_and_room_history" not in columns:
                connection.execute(
                    """ALTER TABLE runtime_voice_invitations
                       ADD COLUMN retain_transcript_and_room_history INTEGER NOT NULL DEFAULT 0
                       CHECK (retain_transcript_and_room_history IN (0, 1))"""
                )
            if "human_retain_transcript_and_room_history" not in columns:
                connection.execute(
                    """ALTER TABLE runtime_voice_invitations
                       ADD COLUMN human_retain_transcript_and_room_history INTEGER
                       CHECK (human_retain_transcript_and_room_history IN (0, 1))"""
                )

    def authorize_response(self, invitation_id: str, *, context: dict[str, Any]) -> None:
        if (not isinstance(invitation_id, str) or not invitation_id or
                context.get("interface") != "discord" or
                context.get("resident_id") != self.resident_id or
                context.get("room_id") != self.room_id):
            raise PermissionError("voice invitation is unavailable in this turn")
        invitation_context = context.get("voice_invitation")
        if not isinstance(invitation_context, dict) or invitation_context.get("id") != invitation_id:
            raise PermissionError("voice invitation does not match this turn")
        now_text = _timestamp(_now())
        with self.db.connect() as connection:
            row = connection.execute(
                "SELECT * FROM runtime_voice_invitations WHERE id=?",
                (invitation_id,),
            ).fetchone()
        if not row or row["status"] != "pending_resident" or row["expires_at"] <= now_text:
            raise PermissionError("voice invitation is no longer pending")
        expected = {
            "guild_id": str(invitation_context.get("guild_id") or ""),
            "invite_channel_id": str(invitation_context.get("invite_channel_id") or ""),
            "voice_channel_id": str(invitation_context.get("voice_channel_id") or ""),
            "resident_bot_id": str(invitation_context.get("resident_bot_id") or ""),
            "participant_id": str(context.get("participant_id") or ""),
            "message_id": str(context.get("trigger_message_id") or ""),
        }
        if any(str(row[key]) != value for key, value in expected.items()):
            raise PermissionError("voice invitation scope changed")

    def create(
        self,
        *,
        guild_id: str,
        invite_channel_id: str,
        voice_channel_id: str,
        participant_id: str,
        resident_bot_id: str,
        message_id: str,
        expires_seconds: int = 120,
    ) -> dict[str, Any] | None:
        if type(expires_seconds) is not int or not 30 <= expires_seconds <= 600:
            raise ValueError("voice invitation expiry must be 30..600 seconds")
        scope = {
            "guild_id": _validate_scope_id(guild_id, "guild"),
            "invite_channel_id": _validate_scope_id(invite_channel_id, "channel"),
            "voice_channel_id": _validate_scope_id(voice_channel_id, "voice channel"),
            "participant_id": _validate_scope_id(participant_id, "participant"),
            "resident_bot_id": _validate_scope_id(resident_bot_id, "resident bot"),
            "message_id": _validate_scope_id(message_id, "message"),
        }
        now = _now()
        now_text = _timestamp(now)
        expires_at = _timestamp(now + timedelta(seconds=expires_seconds))
        stale_session_before = _timestamp(now - timedelta(minutes=10))
        with self.db.connect() as connection:
            connection.execute(
                """UPDATE runtime_voice_invitations SET status='expired', updated_at=?
                   WHERE resident_id=? AND room_id=? AND status IN
                   ('pending_resident', 'resident_accepted', 'awaiting_human', 'human_approved')
                   AND expires_at<=?""",
                (now_text, self.resident_id, self.room_id, now_text),
            )
            connection.execute(
                """UPDATE runtime_voice_invitations SET status='session_failed', updated_at=?
                   WHERE resident_id=? AND room_id=? AND status='session_started'
                     AND updated_at<=?""",
                (now_text, self.resident_id, self.room_id, stale_session_before),
            )
            existing = connection.execute(
                """SELECT * FROM runtime_voice_invitations
                   WHERE guild_id=? AND invite_channel_id=? AND message_id=?""",
                (scope["guild_id"], scope["invite_channel_id"], scope["message_id"]),
            ).fetchone()
            if existing:
                return dict(existing) if existing["status"] == "pending_resident" else None
            active = connection.execute(
                """SELECT 1 FROM runtime_voice_invitations
                   WHERE resident_id=? AND room_id=? AND status IN
                   ('pending_resident', 'resident_accepted', 'awaiting_human',
                    'human_approved', 'session_started')
                   AND (status='session_started' OR expires_at>?) LIMIT 1""",
                (self.resident_id, self.room_id, now_text),
            ).fetchone()
            if active:
                return None
            invitation_id = new_id("vinvite")
            connection.execute(
                """INSERT INTO runtime_voice_invitations
                   (id, resident_id, room_id, guild_id, invite_channel_id,
                    voice_channel_id, participant_id, resident_bot_id, message_id,
                    status, decision, retain_transcript_and_room_history,
                    response_turn_id, expires_at, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending_resident', NULL, 0, NULL, ?, ?, ?)""",
                (invitation_id, self.resident_id, self.room_id,
                 scope["guild_id"], scope["invite_channel_id"], scope["voice_channel_id"],
                 scope["participant_id"], scope["resident_bot_id"], scope["message_id"],
                 expires_at, now_text, now_text),
            )
            row = connection.execute(
                "SELECT * FROM runtime_voice_invitations WHERE id=?", (invitation_id,)
            ).fetchone()
        return dict(row) if row else None

    def respond(
        self,
        invitation_id: str,
        decision: str,
        *,
        context: dict[str, Any],
        turn_id: str | None,
        retain_transcript_and_room_history: bool = False,
    ) -> dict[str, Any]:
        if decision not in {"accept", "decline"}:
            raise ValueError("voice invitation decision must be accept or decline")
        if type(retain_transcript_and_room_history) is not bool:
            raise ValueError("voice transcript retention choice must be boolean")
        if decision == "decline" and retain_transcript_and_room_history:
            raise ValueError("a declined invitation cannot retain voice history")
        self.authorize_response(invitation_id, context=context)
        invitation_context = context["voice_invitation"]

        now_text = _timestamp(_now())
        target_status = "resident_accepted" if decision == "accept" else "resident_declined"
        stale = False
        with self.db.connect() as connection:
            cursor = connection.execute(
                """UPDATE runtime_voice_invitations
                   SET status=?, decision=?, retain_transcript_and_room_history=?,
                       response_turn_id=?, updated_at=?
                   WHERE id=? AND resident_id=? AND room_id=? AND guild_id=?
                     AND invite_channel_id=? AND voice_channel_id=? AND participant_id=?
                     AND resident_bot_id=? AND message_id=?
                     AND status='pending_resident' AND expires_at>?""",
                (target_status, decision, int(retain_transcript_and_room_history),
                 str(turn_id or "") or None, now_text,
                 invitation_id, self.resident_id, self.room_id,
                 str(invitation_context.get("guild_id") or ""),
                 str(invitation_context.get("invite_channel_id") or ""),
                 str(invitation_context.get("voice_channel_id") or ""),
                 str(context.get("participant_id") or ""),
                 str(invitation_context.get("resident_bot_id") or ""),
                 str(context.get("trigger_message_id") or ""), now_text),
            )
            if cursor.rowcount != 1:
                connection.execute(
                    """UPDATE runtime_voice_invitations SET status='expired', updated_at=?
                       WHERE id=? AND status='pending_resident' AND expires_at<=?""",
                    (now_text, invitation_id, now_text),
                )
                stale = True
        if stale:
            raise PermissionError("voice invitation is no longer pending")
        return {
            "invitation_id": invitation_id,
            "decision": decision,
            "status": target_status,
            "retain_transcript_and_room_history": retain_transcript_and_room_history,
            "boundary": (
                "Resident choice recorded. Acceptance only invites the human to approve a "
                "separate bounded session; it does not join Discord or authorize microphone capture. "
                + ("The resident also opted in to transcript and room-history retention, pending "
                   "the human's separate session approval."
                   if retain_transcript_and_room_history else
                   "No voice transcript or room-history retention was requested.")
                if decision == "accept"
                else "Resident declined. No voice session was started."
            ),
        }

    def withdraw_active_session(self, *, context: dict[str, Any]) -> dict[str, str]:
        authority = context.get("voice_authority")
        scope = getattr(authority, "scope", None)
        if (context.get("interface") != "discord_voice" or
                context.get("invocation") != "voice_delegation" or
                scope is None or context.get("voice_session_id") != getattr(scope, "session_id", None) or
                context.get("resident_id") != self.resident_id or
                context.get("room_id") != self.room_id):
            raise PermissionError("voice session stop is unavailable in this turn")
        scope_values = {
            "session_id": str(getattr(scope, "session_id", "") or ""),
            "resident_id": str(getattr(scope, "resident_id", "") or ""),
            "room_id": str(getattr(scope, "room_id", "") or ""),
            "guild_id": str(getattr(scope, "guild_id", "") or ""),
            "channel_id": str(getattr(scope, "channel_id", "") or ""),
            "participant_id": str(getattr(scope, "participant_id", "") or ""),
        }
        if not _SESSION_ID.fullmatch(scope_values["session_id"]):
            raise PermissionError("voice session scope is invalid")
        now_text = _timestamp(_now())
        with self.db.connect() as connection:
            row = connection.execute(
                """SELECT * FROM runtime_voice_invitations
                   WHERE voice_session_id=? AND status='session_started'""",
                (scope_values["session_id"],),
            ).fetchone()
            if not row or any(
                str(row[key]) != value
                for key, value in {
                    "resident_id": scope_values["resident_id"],
                    "room_id": scope_values["room_id"],
                    "guild_id": scope_values["guild_id"],
                    "voice_channel_id": scope_values["channel_id"],
                    "participant_id": scope_values["participant_id"],
                }.items()
            ):
                raise PermissionError("voice session scope does not match an active invitation")
            cursor = connection.execute(
                """UPDATE runtime_voice_invitations
                   SET decision='resident_withdrawn', updated_at=?
                   WHERE id=? AND voice_session_id=? AND status='session_started'""",
                (now_text, row["id"], scope_values["session_id"]),
            )
            if cursor.rowcount != 1:
                raise PermissionError("voice session is no longer active")
        return {"status": "resident_withdrawn", "boundary": "The voice session is stopping now."}
