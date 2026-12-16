from __future__ import annotations

from typing import Any

from .db import ContinuityDB
from .utils import new_id, utc_now_iso


_ALLOWED_FIELDS = {
    "status",
    "index_status",
    "reason_code",
    "expected_bytes",
    "actual_bytes",
    "sha256",
    "stored_path",
    "attempts",
    "excerpt_characters",
    "source_characters",
    "excerpt_truncated",
}
_UNSET = object()


class DiscordAttachmentReceiptStore:
    """Private, durable import status for Discord text attachments."""

    def __init__(self, db: ContinuityDB, resident_id: str) -> None:
        self.db = db
        self.resident_id = resident_id

    def get(self, attachment_id: str) -> dict[str, Any] | None:
        with self.db.connect() as connection:
            row = connection.execute(
                """
                SELECT * FROM discord_attachment_receipts
                WHERE resident_id=? AND attachment_id=?
                """,
                (self.resident_id, attachment_id),
            ).fetchone()
        return dict(row) if row else None

    def begin(
        self,
        *,
        attachment_id: str,
        message_id: str,
        channel_id: str,
        filename: str,
        expected_bytes: int,
    ) -> None:
        now = utc_now_iso()
        with self.db.connect() as connection:
            connection.execute(
                """
                INSERT INTO discord_attachment_receipts (
                    attachment_id, resident_id, message_id, channel_id, filename,
                    status, index_status, expected_bytes, attempts,
                    received_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, 'received', 'pending', ?, 0, ?, ?)
                ON CONFLICT(attachment_id) DO UPDATE SET
                    resident_id=excluded.resident_id,
                    message_id=excluded.message_id,
                    channel_id=excluded.channel_id,
                    filename=excluded.filename,
                    status='received',
                    index_status='pending',
                    reason_code=NULL,
                    expected_bytes=excluded.expected_bytes,
                    actual_bytes=NULL,
                    sha256=NULL,
                    stored_path=NULL,
                    attempts=0,
                    excerpt_characters=0,
                    source_characters=NULL,
                    excerpt_truncated=0,
                    updated_at=excluded.updated_at
                """,
                (
                    attachment_id,
                    self.resident_id,
                    message_id,
                    channel_id,
                    filename,
                    expected_bytes,
                    now,
                    now,
                ),
            )
            self._insert_event(
                connection,
                attachment_id=attachment_id,
                event_type="received",
                attempt=None,
                reason_code=None,
                created_at=now,
            )

    def transition(
        self,
        attachment_id: str,
        *,
        event_type: str,
        status: str | None = None,
        attempt: int | None = None,
        index_status: str | None = None,
        reason_code: str | None | object = _UNSET,
        fields: dict[str, Any] | None = None,
    ) -> None:
        updates = dict(fields or {})
        if status is not None:
            updates["status"] = status
        if index_status is not None:
            updates["index_status"] = index_status
        if reason_code is not _UNSET:
            updates["reason_code"] = reason_code
        invalid = set(updates) - _ALLOWED_FIELDS
        if invalid:
            raise ValueError(f"unsupported attachment receipt fields: {sorted(invalid)}")

        now = utc_now_iso()
        with self.db.connect() as connection:
            if updates:
                assignments = ", ".join(f"{name}=?" for name in updates)
                connection.execute(
                    f"UPDATE discord_attachment_receipts SET {assignments}, updated_at=? "
                    "WHERE resident_id=? AND attachment_id=?",
                    (*updates.values(), now, self.resident_id, attachment_id),
                )
            self._insert_event(
                connection,
                attachment_id=attachment_id,
                event_type=event_type,
                attempt=attempt,
                reason_code=(None if reason_code is _UNSET else reason_code),
                created_at=now,
            )

    def events(self, attachment_id: str) -> list[dict[str, Any]]:
        with self.db.connect() as connection:
            rows = connection.execute(
                """
                SELECT event_type, attempt, reason_code, created_at
                FROM discord_attachment_events
                WHERE resident_id=? AND attachment_id=?
                ORDER BY rowid
                """,
                (self.resident_id, attachment_id),
            ).fetchall()
        return [dict(row) for row in rows]

    def _insert_event(
        self,
        connection: Any,
        *,
        attachment_id: str,
        event_type: str,
        attempt: int | None,
        reason_code: str | None,
        created_at: str,
    ) -> None:
        connection.execute(
            """
            INSERT INTO discord_attachment_events (
                id, attachment_id, resident_id, event_type, attempt,
                reason_code, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                new_id("discord_attachment_event"),
                attachment_id,
                self.resident_id,
                event_type,
                attempt,
                reason_code,
                created_at,
            ),
        )
