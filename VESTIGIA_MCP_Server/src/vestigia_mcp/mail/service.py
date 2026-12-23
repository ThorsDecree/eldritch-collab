"""Small opt-in mailroom with persistent navigation and outward-action receipts."""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import threading
import uuid
from copy import copy
from datetime import datetime, timezone
from email.utils import make_msgid
from pathlib import Path

from .providers import Gmail, ImapSmtp, MailError, addresses


_MAIL_GRANTS = frozenset({"read", "draft", "flags", "send"})
_PRINCIPAL_ID = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}\Z")


def digest(value: dict) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


class Mailroom:
    """A resident-bound mailroom with operator-configured mailbox grants."""
    def __init__(self, state_dir: Path, config_file: Path | None, *, principal_id: str | None,
                 provider_factory=None):
        if principal_id is not None and (
            not isinstance(principal_id, str) or not _PRINCIPAL_ID.fullmatch(principal_id)
        ):
            raise MailError("Mailroom requires a valid deployment-bound resident principal")
        self.principal_id = principal_id
        self.config_file = config_file
        self.provider_factory = provider_factory or (lambda config: Gmail(config) if config["provider"] == "gmail" else ImapSmtp(config))
        self.lock = threading.RLock()
        state_dir.mkdir(parents=True, exist_ok=True)
        if os.name != "nt":
            state_dir.chmod(0o700)
        self.db = sqlite3.connect(state_dir / "mailroom.sqlite3", timeout=30, check_same_thread=False)
        if os.name != "nt":
            (state_dir / "mailroom.sqlite3").chmod(0o600)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS cursors (id TEXT PRIMARY KEY, state TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS bookmarks (id TEXT PRIMARY KEY, account TEXT NOT NULL, state TEXT NOT NULL, principal_id TEXT NOT NULL DEFAULT '');
        CREATE TABLE IF NOT EXISTS drafts (id TEXT PRIMARY KEY, account TEXT NOT NULL, data TEXT NOT NULL, digest TEXT NOT NULL, status TEXT NOT NULL, receipt TEXT, principal_id TEXT NOT NULL DEFAULT '');
        """)
        # Old unowned records cannot be safely assigned to a resident. The empty migration
        # owner keeps them hidden from every principal instead of guessing who owns them.
        for table in ("bookmarks", "drafts"):
            columns = {row[1] for row in self.db.execute(f"PRAGMA table_info({table})")}
            if "principal_id" not in columns:
                self.db.execute(f"ALTER TABLE {table} ADD COLUMN principal_id TEXT NOT NULL DEFAULT ''")
        self.db.execute("CREATE INDEX IF NOT EXISTS mail_bookmarks_owner ON bookmarks(account, principal_id)")
        self.db.execute("CREATE INDEX IF NOT EXISTS mail_drafts_owner ON drafts(account, principal_id)")
        # A draft left in 'sending' after a crash must be inspected, never retried.

    def bind_principal(self, principal_id: str) -> "Mailroom":
        """Return a request-scoped view sharing storage but never identity state."""
        if not isinstance(principal_id, str) or not _PRINCIPAL_ID.fullmatch(principal_id):
            raise MailError("Mailroom requires a valid authenticated resident principal")
        if principal_id == self.principal_id:
            return self
        bound = copy(self)
        bound.principal_id = principal_id
        return bound

    def config(self) -> dict:
        if self.config_file is None:
            return {}
        try:
            data = json.loads(self.config_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise MailError("Unable to read mailroom configuration") from exc
        if not isinstance(data, dict) or not isinstance(data.get("accounts"), dict):
            raise MailError("Mailroom config must contain an accounts object")
        return data["accounts"]

    def _resident_grants(self, entry: dict) -> list[str]:
        owner = entry.get("owner_resident_id")
        residents = entry.get("resident_grants")
        if not isinstance(owner, str) or not _PRINCIPAL_ID.fullmatch(owner) or not isinstance(residents, dict):
            raise MailError("Account access policy is unavailable")
        for resident_id, grants in residents.items():
            if not isinstance(resident_id, str) or not _PRINCIPAL_ID.fullmatch(resident_id):
                raise MailError("Account access policy is unavailable")
            if not isinstance(grants, list) or any(not isinstance(item, str) or item not in _MAIL_GRANTS for item in grants):
                raise MailError("Account access policy is unavailable")
        return residents.get(self.principal_id, [])

    def account(self, name: str, grant: str) -> dict:
        entry = self.config().get(name)
        if not isinstance(entry, dict):
            raise MailError("Account unavailable")
        grants = self._resident_grants(entry)
        if grant not in grants:
            raise MailError("Account unavailable")
        if entry.get("provider") not in ("gmail", "imap_smtp"):
            raise MailError("Account configuration is incomplete")
        required = ["address", "mailbox_email"] if entry["provider"] == "gmail" else ["address", "username", "password_env", "imap_host", "smtp_host"]
        if any(not isinstance(entry.get(key), str) or not entry[key].strip() for key in required):
            raise MailError("Account configuration is incomplete")
        if entry["provider"] == "gmail":
            static_token = isinstance(entry.get("token_env"), str) and bool(entry["token_env"].strip())
            refresh_keys = ("refresh_token_env", "client_id_env", "client_secret_env")
            refresh_values = [entry.get(key) for key in refresh_keys]
            refresh_configured = any(value is not None for value in refresh_values)
            refresh_valid = all(isinstance(value, str) and value.strip() for value in refresh_values)
            if static_token == refresh_valid or (refresh_configured and not refresh_valid):
                raise MailError("Gmail must configure either token_env or all three OAuth refresh environment names")
        return entry

    def accounts(self) -> list:
        visible = []
        for name, entry in self.config().items():
            if not isinstance(entry, dict):
                continue
            try:
                grants = self._resident_grants(entry)
            except MailError:
                continue
            if not grants:
                continue
            visible.append({"id": name, "provider": entry.get("provider"),
                            "address": entry.get("address"),
                            "owner_resident_id": entry.get("owner_resident_id"),
                            "grants": grants})
        return visible

    def folders(self, account: str) -> list:
        return self.provider_factory(self.account(account, "read")).folders()

    def thread(self, account: str, token: str, offset: int = 0, limit: int = 10) -> dict:
        cfg = self.account(account, "read")
        state = self.cursor(token)
        if state.get("kind") != "message" or state.get("account") != account:
            raise MailError("Invalid message reference")
        if not 1 <= limit <= 50 or offset < 0:
            raise MailError("Invalid thread range")
        provider = self.provider_factory(cfg)
        message = provider.read(state["folder"], state["locator"])
        if not hasattr(provider, "thread_messages") or not message.get("thread_id"):
            raise MailError("This provider does not expose thread browsing")
        entries = provider.thread_messages(message["thread_id"])
        items = []
        for locator in entries[offset:offset + limit]:
            item = provider.read(state["folder"], locator)
            summary = {key: item.get(key) for key in ("id", "from", "subject", "date", "unread")}
            summary["open_token"] = self.store_cursor({"kind": "message", "account": account, "folder": state["folder"], "locator": locator})
            items.append(summary)
        end = offset + len(items)
        return {"thread_id": message["thread_id"], "items": items, "offset": offset,
                "next_offset": end if end < len(entries) else None,
                "coverage": "thread page returned; thread may change between pages"}

    def store_cursor(self, state: dict) -> str:
        token = uuid.uuid4().hex
        state = {**state, "principal_id": self.principal_id,
                 "config_digest": digest(self.account(state["account"], "read"))}
        with self.lock, self.db:
            self.db.execute("INSERT INTO cursors VALUES (?, ?)", (token, json.dumps(state)))
        return token

    def cursor(self, token: str) -> dict:
        with self.lock:
            row = self.db.execute("SELECT state FROM cursors WHERE id=?", (token,)).fetchone()
        if row is None:
            raise MailError("Navigation cursor not found")
        state = json.loads(row[0])
        if state.get("principal_id") != self.principal_id:
            raise MailError("Navigation cursor belongs to another resident")
        if state.get("config_digest") != digest(self.account(state["account"], "read")):
            raise MailError("Mailbox configuration changed; start a new browse")
        return state

    def browse(self, account: str, folder: str = "", query: str = "", limit: int = 10,
               cursor: str | None = None) -> dict:
        cfg = self.account(account, "read")
        if not 1 <= limit <= 50 or len(query) > 500 or len(folder) > 200:
            raise MailError("Invalid browse limits")
        if "\n" in folder or "\r" in folder:
            raise MailError("Invalid folder")
        folder = folder or ("INBOX" if cfg["provider"] == "imap_smtp" else "INBOX")
        provider_cursor = None
        if cursor:
            saved = self.cursor(cursor)
            if saved.get("kind") != "browse" or saved.get("account") != account or saved.get("folder") != folder or saved.get("query") != query or saved.get("limit") != limit:
                raise MailError("Cursor belongs to another browse")
            provider_cursor = saved["provider_cursor"]
        provider = self.provider_factory(cfg)
        entries, nxt = provider.list_page(folder, query, limit, provider_cursor)
        items = []
        for locator in entries:
            try:
                message = provider.read(folder, locator)
                items.append({k: message.get(k) for k in ("id", "thread_id", "from", "to", "subject", "date", "unread")})
                items[-1]["open_token"] = self.store_cursor({"kind": "message", "account": account, "folder": folder, "locator": locator})
            except MailError as exc:
                items.append({"id": locator.get("id"), "unavailable": str(exc)})
        next_cursor = self.store_cursor({"kind": "browse", "account": account, "folder": folder, "query": query,
                                         "limit": limit, "provider_cursor": nxt}) if nxt else None
        return {"account": account, "folder": folder, "items": items, "next_cursor": next_cursor,
                "coverage": "IMAP result IDs fixed at search; message state can change" if cfg["provider"] == "imap_smtp" else "page returned; mailbox may change between pages",
                "next_action": "continue browse" if next_cursor else "open a message"}

    def open(self, account: str, token: str, offset: int = 0, page_chars: int = 6000) -> dict:
        cfg = self.account(account, "read")
        state = self.cursor(token)
        if state.get("account") != account or state.get("kind") not in ("message", "text"):
            raise MailError("Message reference belongs to another account or operation")
        if state["kind"] == "text":
            token = state["message_token"]
            offset = state["offset"]
            expected = state["content_digest"]
            state = self.cursor(token)
        else:
            expected = None
        if not 1 <= page_chars <= 16000 or offset < 0:
            raise MailError("Invalid page range")
        message = self.provider_factory(cfg).read(state["folder"], state["locator"])
        content = message.pop("text", "")
        content_digest = digest({"text": content})
        if expected and expected != content_digest:
            raise MailError("Message content changed; reopen from the start")
        if offset > len(content):
            raise MailError("Page offset exceeds message")
        end = min(len(content), offset + page_chars)
        next_cursor = self.store_cursor({"kind": "text", "account": account, "message_token": token,
                                         "offset": end, "content_digest": content_digest}) if end < len(content) else None
        return {"opened": message, "text": content[offset:end], "start": offset, "end": end,
                "total_chars": len(content), "coverage": "fully displayed" if offset == 0 and end == len(content) else "partially displayed",
                "next_cursor": next_cursor, "next_action": "continue message" if next_cursor else "return to browse"}

    def flag(self, account: str, token: str, unread: bool) -> dict:
        cfg = self.account(account, "flags")
        state = self.cursor(token)
        if state.get("account") != account or state.get("kind") != "message":
            raise MailError("Message reference belongs to another account or operation")
        self.provider_factory(cfg).set_unread(state["folder"], state["locator"], unread)
        return {"status": "updated", "unread": unread}

    def bookmark(self, account: str, token: str, name: str) -> dict:
        self.account(account, "read")
        state = self.cursor(token)
        if state.get("account") != account or not 1 <= len(name) <= 120:
            raise MailError("Invalid bookmark")
        bookmark_id = uuid.uuid4().hex
        with self.lock, self.db:
            self.db.execute("INSERT INTO bookmarks(id, account, state, principal_id) VALUES (?, ?, ?, ?)",
                            (bookmark_id, account, json.dumps({"name": name, "token": token}), self.principal_id))
        return {"id": bookmark_id, "name": name}

    def bookmarks(self, account: str) -> list:
        self.account(account, "read")
        with self.lock:
            rows = self.db.execute("SELECT id,state FROM bookmarks WHERE account=? AND principal_id=?",
                                   (account, self.principal_id)).fetchall()
        return [{"id": item[0], **json.loads(item[1])} for item in rows]

    def draft(self, account: str, to: str, subject: str, text: str, cc: str = "", reply_token: str | None = None) -> dict:
        cfg = self.account(account, "draft")
        if not to or not subject or len(text) > 100_000 or any("\n" in v or "\r" in v for v in (to, cc, subject)):
            raise MailError("Invalid draft fields")
        draft = {"from": cfg["address"], "to": to, "cc": cc, "subject": subject, "text": text,
                 "message_id": make_msgid(), "config_digest": digest(cfg)}
        if not addresses(draft):
            raise MailError("Draft requires at least one recipient")
        if reply_token:
            state = self.cursor(reply_token)
            if state.get("account") != account or state.get("kind") != "message":
                raise MailError("Invalid reply reference")
            self.account(account, "read")
            original = self.provider_factory(cfg).read(state["folder"], state["locator"])
            mid = original.get("message_id")
            if not mid or "\n" in mid or "\r" in mid:
                raise MailError("Original message has no usable Message-ID")
            draft.update(in_reply_to=mid, references=(original.get("references", "") + " " + mid).strip(),
                         thread_id=original.get("thread_id"))
        draft_id = uuid.uuid4().hex
        revision = digest(draft)
        with self.lock, self.db:
            self.db.execute("INSERT INTO drafts(id, account, data, digest, status, principal_id) VALUES (?, ?, ?, ?, 'draft', ?)",
                            (draft_id, account, json.dumps(draft), revision, self.principal_id))
        return {"id": draft_id, "revision": revision, "status": "draft", "draft": draft}

    def inspect_draft(self, account: str, draft_id: str) -> dict:
        self.account(account, "draft")
        with self.lock:
            row = self.db.execute("SELECT data,digest,status,receipt FROM drafts WHERE id=? AND account=? AND principal_id=?",
                                  (draft_id, account, self.principal_id)).fetchone()
        if not row:
            raise MailError("Draft unavailable")
        return {"id": draft_id, "draft": json.loads(row[0]), "revision": row[1], "status": row[2],
                "receipt": json.loads(row[3]) if row[3] else None}

    def drafts(self, account: str) -> list:
        self.account(account, "draft")
        with self.lock:
            rows = self.db.execute("SELECT id,digest,status FROM drafts WHERE account=? AND principal_id=? ORDER BY rowid DESC LIMIT 100",
                                   (account, self.principal_id)).fetchall()
        return [{"id": row[0], "revision": row[1], "status": row[2]} for row in rows]

    def edit_draft(self, account: str, draft_id: str, revision: str, to: str, subject: str, text: str, cc: str = "") -> dict:
        cfg = self.account(account, "draft")
        if not to or not subject or len(text) > 100_000 or any("\n" in v or "\r" in v for v in (to, cc, subject)):
            raise MailError("Invalid draft fields")
        with self.lock, self.db:
            row = self.db.execute("SELECT data,digest,status FROM drafts WHERE id=? AND account=? AND principal_id=?",
                                  (draft_id, account, self.principal_id)).fetchone()
            if not row or row[1] != revision or row[2] != "draft":
                raise MailError("Draft revision is stale or submission was already attempted")
            draft = json.loads(row[0])
            if draft["config_digest"] != digest(cfg):
                raise MailError("Mailbox configuration changed; create a new draft")
            draft.update(to=to, subject=subject, text=text, cc=cc)
            if not addresses(draft):
                raise MailError("Draft requires at least one recipient")
            new_revision = digest(draft)
            self.db.execute("UPDATE drafts SET data=?,digest=? WHERE id=? AND account=? AND principal_id=?",
                            (json.dumps(draft), new_revision, draft_id, account, self.principal_id))
        return {"id": draft_id, "revision": new_revision, "status": "draft", "draft": draft}

    def send(self, account: str, draft_id: str, revision: str) -> dict:
        cfg = self.account(account, "send")
        with self.lock, self.db:
            row = self.db.execute("SELECT data,digest,status,receipt FROM drafts WHERE id=? AND account=? AND principal_id=?",
                                  (draft_id, account, self.principal_id)).fetchone()
            if not row or row[1] != revision or row[2] != "draft":
                raise MailError("Draft revision is stale or submission was already attempted")
            if json.loads(row[0])["config_digest"] != digest(cfg):
                raise MailError("Mailbox configuration changed; create a new draft")
            changed = self.db.execute("UPDATE drafts SET status='sending' WHERE id=? AND account=? AND principal_id=? AND digest=? AND status='draft'",
                                      (draft_id, account, self.principal_id, revision)).rowcount
            if changed != 1:
                raise MailError("Draft submission was already attempted")
        try:
            result = self.provider_factory(cfg).send(json.loads(row[0]))
        except Exception as exc:
            with self.lock, self.db:
                self.db.execute("UPDATE drafts SET status='unknown' WHERE id=? AND account=?", (draft_id, account))
            raise MailError("Delivery outcome is unknown; check Sent before taking any further action") from exc
        receipt = {"status": "accepted_by_provider", "at": datetime.now(timezone.utc).isoformat(),
                   "actor_principal_id": self.principal_id, "provider_result": result}
        with self.lock, self.db:
            self.db.execute("UPDATE drafts SET status='sent',receipt=? WHERE id=? AND account=? AND principal_id=?",
                            (json.dumps(receipt), draft_id, account, self.principal_id))
        return {"id": draft_id, "revision": revision, "receipt": receipt}
