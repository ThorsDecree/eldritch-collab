"""Small opt-in mailroom with persistent navigation and outward-action receipts."""
from __future__ import annotations

import hashlib
import inspect
import json
import os
import re
import sqlite3
import threading
import uuid
from copy import copy
from datetime import datetime, timedelta, timezone
from email.utils import make_msgid
from pathlib import Path

from .providers import Gmail, ImapSmtp, MailError, addresses
from .credentials import CredentialVault


_MAIL_GRANTS = frozenset({"read", "draft", "flags", "send", "approve"})
_PRINCIPAL_ID = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}\Z")


def digest(value: dict) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


class Mailroom:
    """A resident-bound mailroom with operator-configured mailbox grants."""
    def __init__(self, state_dir: Path, config_file: Path | None, *, principal_id: str | None,
                 provider_factory=None, credential_vault: CredentialVault | None = None,
                 credential_namespace: str | None = None):
        if principal_id is not None and (
            not isinstance(principal_id, str) or not _PRINCIPAL_ID.fullmatch(principal_id)
        ):
            raise MailError("Mailroom requires a valid deployment-bound resident principal")
        self.principal_id = principal_id
        self.config_file = config_file
        self._custom_provider_factory = provider_factory
        self.lock = threading.RLock()
        state_dir.mkdir(parents=True, exist_ok=True)
        if os.name != "nt":
            state_dir.chmod(0o700)
        self.db = sqlite3.connect(state_dir / "mailroom.sqlite3", timeout=30, check_same_thread=False)
        if os.name != "nt":
            (state_dir / "mailroom.sqlite3").chmod(0o600)
        self.credential_vault = credential_vault or CredentialVault(
            state_dir / "credentials.json",
            credential_namespace or os.getenv("VESTIGIA_MCP_DEPLOYMENT_ID", "local-desktop").strip() or "local-desktop",
        )
        self._provider_lock = threading.RLock()
        self._provider_cache: dict[tuple[str, str], object] = {}
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS cursors (id TEXT PRIMARY KEY, state TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS bookmarks (id TEXT PRIMARY KEY, account TEXT NOT NULL, state TEXT NOT NULL, principal_id TEXT NOT NULL DEFAULT '');
        CREATE TABLE IF NOT EXISTS drafts (id TEXT PRIMARY KEY, account TEXT NOT NULL, data TEXT NOT NULL, digest TEXT NOT NULL, status TEXT NOT NULL, receipt TEXT, principal_id TEXT NOT NULL DEFAULT '');
        CREATE TABLE IF NOT EXISTS send_authorizations (
            id TEXT PRIMARY KEY, account TEXT NOT NULL, draft_id TEXT NOT NULL,
            principal_id TEXT NOT NULL, revision TEXT NOT NULL, envelope_digest TEXT NOT NULL,
            summary TEXT NOT NULL, scope TEXT NOT NULL, status TEXT NOT NULL,
            created_at TEXT NOT NULL, expires_at TEXT NOT NULL,
            revoked_at TEXT, consumed_at TEXT, approved_by TEXT,
            standing_grant_id TEXT
        );
        CREATE TABLE IF NOT EXISTS standing_grant_revocations (
            account TEXT NOT NULL, principal_id TEXT NOT NULL, grant_id TEXT NOT NULL,
            revoked_at TEXT NOT NULL, PRIMARY KEY(account, principal_id, grant_id)
        );
        CREATE TABLE IF NOT EXISTS delivery_reconciliations (
            id TEXT PRIMARY KEY, account TEXT NOT NULL, draft_id TEXT NOT NULL,
            principal_id TEXT NOT NULL, requested_at TEXT NOT NULL,
            outcome TEXT NOT NULL, evidence TEXT NOT NULL
        );
        """)
        # Old unowned records cannot be safely assigned to a resident. The empty migration
        # owner keeps them hidden from every principal instead of guessing who owns them.
        for table in ("bookmarks", "drafts"):
            columns = {row[1] for row in self.db.execute(f"PRAGMA table_info({table})")}
            if "principal_id" not in columns:
                self.db.execute(f"ALTER TABLE {table} ADD COLUMN principal_id TEXT NOT NULL DEFAULT ''")
        authorization_columns = {row[1] for row in self.db.execute("PRAGMA table_info(send_authorizations)")}
        if "approved_by" not in authorization_columns:
            self.db.execute("ALTER TABLE send_authorizations ADD COLUMN approved_by TEXT")
        if "standing_grant_id" not in authorization_columns:
            self.db.execute("ALTER TABLE send_authorizations ADD COLUMN standing_grant_id TEXT")
        self.db.execute("CREATE INDEX IF NOT EXISTS mail_bookmarks_owner ON bookmarks(account, principal_id)")
        self.db.execute("CREATE INDEX IF NOT EXISTS mail_drafts_owner ON drafts(account, principal_id)")
        self.db.execute("CREATE INDEX IF NOT EXISTS mail_authorizations_owner ON send_authorizations(account, principal_id, draft_id)")
        self.db.execute("CREATE INDEX IF NOT EXISTS mail_reconciliations_owner ON delivery_reconciliations(account, principal_id, draft_id)")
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

    @property
    def provider_factory(self):
        return self._custom_provider_factory

    @provider_factory.setter
    def provider_factory(self, value) -> None:
        self._custom_provider_factory = value
        if hasattr(self, "_provider_cache"):
            with self._provider_lock:
                self._provider_cache.clear()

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

    def _send_policy(self, entry: dict, principal_id: str | None = None, account_name: str = "") -> dict:
        resident_id = principal_id or self.principal_id
        configured = entry.get("resident_send_policies", {})
        if not isinstance(configured, dict):
            raise MailError("Resident send authorization policy is unavailable")
        policy = configured.get(resident_id, {})
        if not isinstance(policy, dict):
            raise MailError("Resident send authorization policy is unavailable")
        mode = policy.get("mode", "resident_authorization")
        if mode not in {"draft_only", "resident_authorization", "external_approval", "scoped_standing"}:
            raise MailError("Resident send authorization policy is unavailable")
        result = {"mode": mode}
        if mode == "external_approval":
            approvers = policy.get("approver_principal_ids")
            if (not isinstance(approvers, list) or not approvers
                    or any(not isinstance(item, str) or not _PRINCIPAL_ID.fullmatch(item) or item == resident_id
                           for item in approvers)
                    or len(set(approvers)) != len(approvers)):
                raise MailError("External approval principals are not configured safely")
            result["approver_principal_ids"] = approvers
        if mode == "scoped_standing":
            standing = policy.get("standing_grant")
            if not isinstance(standing, dict):
                raise MailError("Scoped standing grant is unavailable")
            raw_expiry = standing.get("expires_at")
            if not isinstance(raw_expiry, str):
                raise MailError("Scoped standing grant expiry is invalid")
            try:
                expiry = datetime.fromisoformat(raw_expiry.replace("Z", "+00:00"))
            except ValueError as exc:
                raise MailError("Scoped standing grant expiry is invalid") from exc
            if expiry.tzinfo is None:
                raise MailError("Scoped standing grant expiry must include a timezone")
            recipients = standing.get("allowed_recipients", [])
            domains = standing.get("allowed_domains", [])
            maximum = standing.get("max_sends")
            window = standing.get("window_seconds")
            domain_pattern = r"(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
            address_pattern = r"[^@\s<>]+@" + domain_pattern
            if (not isinstance(recipients, list) or any(not isinstance(item, str) or not re.fullmatch(address_pattern, item.strip()) for item in recipients)
                    or not isinstance(domains, list) or any(not isinstance(item, str) or not re.fullmatch(domain_pattern, item) for item in domains)
                    or (not recipients and not domains)
                    or isinstance(maximum, bool) or not isinstance(maximum, int) or not 1 <= maximum <= 1000
                    or isinstance(window, bool) or not isinstance(window, int) or not 60 <= window <= 31_536_000):
                raise MailError("Scoped standing grant limits are invalid")
            normalized = {
                "expires_at": expiry.astimezone(timezone.utc).isoformat(),
                "allowed_recipients": sorted({item.strip().casefold() for item in recipients}),
                "allowed_domains": sorted({item.strip().casefold() for item in domains}),
                "max_sends": maximum,
                "window_seconds": window,
            }
            result["standing_grant"] = normalized
            result["standing_grant_id"] = digest({"account": account_name, "resident_id": resident_id, **normalized})
        return result

    def authorization_policy(self, account: str) -> dict:
        cfg = self.account(account, "draft")
        policy = self._send_policy(cfg, account_name=account)
        response = {"account": account, "principal_id": self.principal_id, "mode": policy["mode"],
                    "send_granted": "send" in self._resident_grants(cfg),
                    "next_action": self._send_policy_next_action(cfg, account)}
        if policy["mode"] == "external_approval":
            response["approver_principal_ids"] = policy["approver_principal_ids"]
        if policy["mode"] == "scoped_standing":
            grant_id = policy["standing_grant_id"]
            with self.lock:
                revoked = self.db.execute(
                    "SELECT revoked_at FROM standing_grant_revocations WHERE account=? AND principal_id=? AND grant_id=?",
                    (account, self.principal_id, grant_id),
                ).fetchone()
            response["standing_grant"] = {"id": grant_id, **policy["standing_grant"],
                                          "revoked": revoked is not None,
                                          "revoked_at": revoked[0] if revoked else None}
        return response

    def revoke_standing_grant(self, account: str) -> dict:
        cfg = self.account(account, "draft")
        policy = self._send_policy(cfg, account_name=account)
        if policy["mode"] != "scoped_standing":
            raise MailError("This resident has no scoped standing grant")
        grant_id = policy["standing_grant_id"]
        now = datetime.now(timezone.utc).isoformat()
        with self.lock, self.db:
            self.db.execute(
                "INSERT OR REPLACE INTO standing_grant_revocations(account,principal_id,grant_id,revoked_at) VALUES (?,?,?,?)",
                (account, self.principal_id, grant_id, now),
            )
            self.db.execute(
                "UPDATE send_authorizations SET status='revoked',revoked_at=? WHERE account=? AND principal_id=? AND standing_grant_id=? AND status IN ('authorized','pending_approval')",
                (now, account, self.principal_id, grant_id),
            )
        return {"account": account, "principal_id": self.principal_id, "standing_grant_id": grant_id,
                "status": "revoked", "revoked_at": now}

    def _provider(self, account_name: str, config: dict):
        if self._custom_provider_factory is not None:
            return self._custom_provider_factory(config)
        key = (account_name, digest(config))
        with self._provider_lock:
            provider = self._provider_cache.get(key)
            if provider is None:
                factory = Gmail if config["provider"] == "gmail" else ImapSmtp
                parameters = inspect.signature(factory).parameters.values()
                supports_vault = any(
                    item.name == "credential_vault" or item.kind == inspect.Parameter.VAR_KEYWORD
                    for item in parameters
                )
                provider = (factory(config, credential_vault=self.credential_vault)
                            if supports_vault else factory(config))
                # Discard stale instances for the same account. This also drops cached
                # access tokens after a grant, revocation, or credential generation change.
                for stale_key in [item for item in self._provider_cache if item[0] == account_name]:
                    self._provider_cache.pop(stale_key, None)
                self._provider_cache[key] = provider
            return provider

    def account(self, name: str, grant: str) -> dict:
        entry = self.config().get(name)
        if not isinstance(entry, dict):
            raise MailError("Account unavailable")
        grants = self._resident_grants(entry)
        if grant not in grants:
            raise MailError("Account unavailable")
        if entry.get("provider") not in ("gmail", "imap_smtp"):
            raise MailError("Account configuration is incomplete")
        required = ["address", "mailbox_email"] if entry["provider"] == "gmail" else ["address", "username", "imap_host", "smtp_host"]
        if any(not isinstance(entry.get(key), str) or not entry[key].strip() for key in required):
            raise MailError("Account configuration is incomplete")
        refs = entry.get("credential_refs", {})
        if not isinstance(refs, dict) or any(
            not isinstance(key, str) or key not in {"access_token", "refresh_token", "client_id", "client_secret", "password"}
            or not isinstance(value, str) or not value
            for key, value in refs.items()
        ):
            raise MailError("Account configuration is incomplete")
        if entry["provider"] == "gmail":
            static_name = entry.get("token_env")
            static_reference = refs.get("access_token")
            static_token = bool(isinstance(static_name, str) and static_name.strip()) or bool(static_reference)
            if static_name and static_reference:
                raise MailError("Gmail credential configuration is ambiguous")
            refresh_keys = (("refresh_token_env", "refresh_token"),
                            ("client_id_env", "client_id"),
                            ("client_secret_env", "client_secret"))
            refresh_values = []
            for env_key, ref_key in refresh_keys:
                env_value, ref_value = entry.get(env_key), refs.get(ref_key)
                if env_value and ref_value:
                    raise MailError("Gmail credential configuration is ambiguous")
                refresh_values.append(bool(isinstance(env_value, str) and env_value.strip()) or bool(ref_value))
            refresh_configured = any(refresh_values)
            refresh_valid = all(refresh_values)
            if static_token == refresh_valid or (refresh_configured and not refresh_valid):
                raise MailError("Gmail must configure either one access token or all three OAuth refresh credentials")
        else:
            password_env = entry.get("password_env")
            password_ref = refs.get("password")
            if bool(password_env) == bool(password_ref) or (password_env and not isinstance(password_env, str)):
                raise MailError("IMAP/SMTP must configure exactly one password credential")
        return entry

    def _route_digest(self, entry: dict, principal_id: str | None = None) -> str:
        """Bind local IDs to this resident's grant plus mailbox credential generation."""
        active_principal = principal_id or self.principal_id
        material = {key: value for key, value in entry.items()
                    if key not in {"resident_grants", "resident_access_epochs", "access_epoch", "resident_send_policies"}}
        residents = entry.get("resident_grants", {})
        epochs = entry.get("resident_access_epochs", {})
        policies = entry.get("resident_send_policies", {})
        material["active_principal_id"] = active_principal
        material["active_resident_grants"] = residents.get(active_principal, []) if isinstance(residents, dict) else []
        material["active_resident_send_policy"] = policies.get(active_principal, {}) if isinstance(policies, dict) else {}
        material["active_resident_access_epoch"] = (
            epochs.get(active_principal, entry.get("access_epoch", 0)) if isinstance(epochs, dict)
            else entry.get("access_epoch", 0)
        )
        return digest(material)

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
            try:
                send_mode = self._send_policy(entry, account_name=name)["mode"]
            except MailError:
                continue
            visible.append({"id": name, "provider": entry.get("provider"),
                            "address": entry.get("address"),
                            "owner_resident_id": entry.get("owner_resident_id"),
                            "grants": grants, "send_mode": send_mode})
        return visible

    def folders(self, account: str) -> list:
        return self._provider(account, self.account(account, "read")).folders()

    def thread(self, account: str, token: str, offset: int = 0, limit: int = 10) -> dict:
        cfg = self.account(account, "read")
        state = self.cursor(token)
        if state.get("kind") != "message" or state.get("account") != account:
            raise MailError("Invalid message reference")
        if not 1 <= limit <= 50 or offset < 0:
            raise MailError("Invalid thread range")
        provider = self._provider(account, cfg)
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
                 "config_digest": self._route_digest(self.account(state["account"], "read"))}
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
        if state.get("config_digest") != self._route_digest(self.account(state["account"], "read")):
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
        provider = self._provider(account, cfg)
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
        message = self._provider(account, cfg).read(state["folder"], state["locator"])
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
        self._provider(account, cfg).set_unread(state["folder"], state["locator"], unread)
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
        visible = []
        for item in rows:
            bookmark = json.loads(item[1])
            try:
                self.cursor(bookmark["token"])
            except (MailError, KeyError):
                continue
            visible.append({"id": item[0], **bookmark})
        return visible

    @staticmethod
    def _validate_draft_fields(to: str, cc: str, bcc: str, subject: str, text: str) -> None:
        if any(not isinstance(value, str) for value in (to, cc, bcc, subject, text)):
            raise MailError("Invalid draft fields")
        if (not to or not subject or len(text) > 100_000
                or any("\n" in value or "\r" in value for value in (to, cc, bcc, subject))):
            raise MailError("Invalid draft fields")

    def _send_policy_next_action(self, cfg: dict, account: str) -> str:
        """Describe the resident's next safe step without broadening their grants."""
        grants = set(self._resident_grants(cfg))
        if "send" not in grants:
            return "This resident can save and review drafts, but does not have a send grant for this mailbox."
        try:
            policy = self._send_policy(cfg, account_name=account)
        except MailError:
            return "The active send policy could not be read; ask the mailbox operator to review its configuration."
        mode = policy["mode"]
        if mode == "draft_only":
            return "This mailbox is draft-only; review or edit the draft, and ask the operator if sending should be enabled."
        if mode == "external_approval":
            return "Review every recipient and the message, then call mail.authorize; a listed approver must review and approve this exact revision before its owner can call mail.send."
        if mode == "scoped_standing":
            grant_id = policy["standing_grant_id"]
            with self.lock:
                revoked = self.db.execute(
                    "SELECT 1 FROM standing_grant_revocations WHERE account=? AND principal_id=? AND grant_id=?",
                    (account, self.principal_id, grant_id),
                ).fetchone()
            if revoked:
                return "This scoped standing grant was revoked; ask the operator to configure a new grant before authorizing a send."
            if datetime.fromisoformat(policy["standing_grant"]["expires_at"]) <= datetime.now(timezone.utc):
                return "This scoped standing grant has expired; ask the operator to configure a new grant before authorizing a send."
            return "Review every recipient against the scoped grant, then call mail.authorize to create a one-use authorization; the standing grant never sends by itself."
        return "Review every recipient and the message, then call mail.authorize for this exact revision; call mail.send only with the returned authorization ID."

    def _latest_authorization(self, account: str, draft_id: str) -> dict | None:
        with self.lock:
            row = self.db.execute(
                "SELECT id,status,expires_at,scope,approved_by FROM send_authorizations "
                "WHERE account=? AND draft_id=? AND principal_id=? ORDER BY rowid DESC LIMIT 1",
                (account, draft_id, self.principal_id),
            ).fetchone()
        if not row:
            return None
        status = row[1]
        if status in {"authorized", "pending_approval"} and row[2] <= datetime.now(timezone.utc).isoformat():
            status = "expired"
        return {"id": row[0], "status": status, "expires_at": row[2],
                "scope": row[3], "approved_by": row[4]}

    def _draft_next_action(self, cfg: dict, status: str, authorization: dict | None = None,
                           account: str = "") -> str:
        if status in {"sending", "unknown"}:
            return "Call mail.reconcile to check provider Sent. Do not call mail.send again or create a replacement while the outcome is uncertain."
        if status in {"accepted_by_provider", "sent"}:
            return "The provider accepted this submission. Optionally call mail.reconcile to check Sent; do not resend, and remember that recipient delivery is not verified."
        if status == "observed_in_sent":
            return "A copy was observed in provider Sent. No resend is needed; recipient delivery is still not verified."
        if status != "draft":
            return "Inspect the receipt and authorization history before taking another action."
        if authorization:
            auth_status = authorization.get("status")
            if auth_status == "pending_approval":
                return "This exact revision is awaiting external approval. Check mail.authorizations for its state; send only after approval changes it to authorized."
            if auth_status == "authorized":
                return "Review the current draft, then call mail.send with this revision and the active authorization ID."
            if auth_status in {"expired", "revoked", "invalidated", "superseded", "rejected"}:
                return "Review the current draft and request a fresh authorization before sending."
        return self._send_policy_next_action(cfg, account)

    def _send_envelope(self, account: str, draft_id: str, revision: str, draft: dict,
                       *, scope: str = "send_once", principal_id: str | None = None) -> tuple[str, dict]:
        attachments = draft.get("attachments", [])
        if not isinstance(attachments, list) or attachments:
            raise MailError("Attachments are not supported by this mailroom")
        recipients = addresses(draft)
        if not recipients:
            raise MailError("Draft requires at least one recipient")
        body_digest = hashlib.sha256(draft.get("text", "").encode("utf-8")).hexdigest()
        summary = {
            "scope": scope,
            "principal_id": principal_id or self.principal_id,
            "account": account,
            "draft_id": draft_id,
            "revision": revision,
            "recipients": recipients,
            "to": draft.get("to", ""),
            "cc": draft.get("cc", ""),
            "bcc": draft.get("bcc", ""),
            "subject": draft.get("subject", ""),
            "body_sha256": body_digest,
            "attachments": [],
        }
        material = {
            **summary,
            "from": draft.get("from", ""),
            "message_id": draft.get("message_id", ""),
            "in_reply_to": draft.get("in_reply_to", ""),
            "references": draft.get("references", ""),
            "thread_id": draft.get("thread_id", ""),
            "config_digest": draft.get("config_digest", ""),
        }
        return digest(material), summary

    def draft(self, account: str, to: str, subject: str, text: str, cc: str = "", reply_token: str | None = None, bcc: str = "") -> dict:
        cfg = self.account(account, "draft")
        self._validate_draft_fields(to, cc, bcc, subject, text)
        draft = {"from": cfg["address"], "to": to, "cc": cc, "bcc": bcc, "subject": subject, "text": text,
                 "message_id": make_msgid(), "config_digest": self._route_digest(cfg)}
        if not addresses(draft):
            raise MailError("Draft requires at least one recipient")
        if reply_token:
            state = self.cursor(reply_token)
            if state.get("account") != account or state.get("kind") != "message":
                raise MailError("Invalid reply reference")
            self.account(account, "read")
            original = self._provider(account, cfg).read(state["folder"], state["locator"])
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
        return {"id": draft_id, "revision": revision, "status": "draft", "draft": draft,
                "next_action": self._draft_next_action(cfg, "draft", account=account)}

    def inspect_draft(self, account: str, draft_id: str) -> dict:
        cfg = self.account(account, "draft")
        with self.lock:
            row = self.db.execute("SELECT data,digest,status,receipt FROM drafts WHERE id=? AND account=? AND principal_id=?",
                                  (draft_id, account, self.principal_id)).fetchone()
        if not row:
            raise MailError("Draft unavailable")
        draft = json.loads(row[0])
        if draft.get("config_digest") != self._route_digest(cfg):
            raise MailError("Mailbox authorization changed; draft route is stale")
        authorization = self._latest_authorization(account, draft_id)
        return {"id": draft_id, "draft": draft, "revision": row[1], "status": row[2],
                "receipt": json.loads(row[3]) if row[3] else None,
                "authorization": authorization,
                "next_action": self._draft_next_action(cfg, row[2], authorization, account)}

    def drafts(self, account: str) -> list:
        cfg = self.account(account, "draft")
        with self.lock:
            rows = self.db.execute("SELECT id,data,digest,status,receipt FROM drafts WHERE account=? AND principal_id=? ORDER BY rowid DESC LIMIT 100",
                                   (account, self.principal_id)).fetchall()
        current = self._route_digest(cfg)
        visible = []
        for row in rows:
            draft = json.loads(row[1])
            if draft.get("config_digest") != current:
                continue
            authorization = self._latest_authorization(account, row[0])
            receipt = json.loads(row[4]) if row[4] else None
            visible.append({
                "id": row[0], "revision": row[2], "status": row[3],
                "to": draft.get("to", ""), "cc": draft.get("cc", ""),
                "subject": draft.get("subject", ""), "has_bcc": bool(draft.get("bcc")),
                "receipt_status": receipt.get("status") if receipt else None,
                "authorization": authorization,
                "next_action": self._draft_next_action(cfg, row[3], authorization, account),
            })
        return visible

    def edit_draft(self, account: str, draft_id: str, revision: str, to: str, subject: str, text: str, cc: str = "", bcc: str = "") -> dict:
        cfg = self.account(account, "draft")
        self._validate_draft_fields(to, cc, bcc, subject, text)
        with self.lock, self.db:
            row = self.db.execute("SELECT data,digest,status FROM drafts WHERE id=? AND account=? AND principal_id=?",
                                  (draft_id, account, self.principal_id)).fetchone()
            if not row or row[1] != revision or row[2] != "draft":
                raise MailError("Draft revision is stale or submission was already attempted")
            draft = json.loads(row[0])
            if draft["config_digest"] != self._route_digest(cfg):
                raise MailError("Mailbox configuration changed; create a new draft")
            draft.update(to=to, subject=subject, text=text, cc=cc, bcc=bcc)
            if not addresses(draft):
                raise MailError("Draft requires at least one recipient")
            new_revision = digest(draft)
            self.db.execute("UPDATE drafts SET data=?,digest=? WHERE id=? AND account=? AND principal_id=?",
                            (json.dumps(draft), new_revision, draft_id, account, self.principal_id))
            self.db.execute("UPDATE send_authorizations SET status='invalidated' WHERE account=? AND draft_id=? AND principal_id=? AND status IN ('authorized','pending_approval')",
                            (account, draft_id, self.principal_id))
        authorization = self._latest_authorization(account, draft_id)
        return {"id": draft_id, "revision": new_revision, "status": "draft", "draft": draft,
                "authorization": authorization,
                "next_action": self._draft_next_action(cfg, "draft", authorization, account)}

    def _create_authorization(self, account: str, draft_id: str, revision: str, draft: dict, *,
                              scope: str, status: str, expires_at: str,
                              standing_grant_id: str | None = None) -> dict:
        envelope_digest, summary = self._send_envelope(account, draft_id, revision, draft, scope=scope)
        now = datetime.now(timezone.utc).isoformat()
        authorization_id = uuid.uuid4().hex
        self.db.execute(
            "UPDATE send_authorizations SET status='superseded' WHERE account=? AND draft_id=? AND principal_id=? AND status IN ('authorized','pending_approval')",
            (account, draft_id, self.principal_id),
        )
        self.db.execute(
            "INSERT INTO send_authorizations(id,account,draft_id,principal_id,revision,envelope_digest,summary,scope,status,created_at,expires_at,standing_grant_id) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (authorization_id, account, draft_id, self.principal_id, revision, envelope_digest,
             json.dumps(summary), scope, status, now, expires_at, standing_grant_id),
        )
        return {"id": authorization_id, **summary, "envelope_sha256": envelope_digest,
                "created_at": now, "expires_at": expires_at, "status": status,
                "standing_grant_id": standing_grant_id}

    def authorize_send(self, account: str, draft_id: str, revision: str, expires_in_seconds: int = 900) -> dict:
        draft_cfg = self.account(account, "draft")
        policy = self._send_policy(draft_cfg, account_name=account)
        if policy["mode"] == "draft_only":
            raise MailError("This mailbox is configured for drafts only")
        cfg = self.account(account, "send")
        policy = self._send_policy(cfg, account_name=account)
        if isinstance(expires_in_seconds, bool) or not isinstance(expires_in_seconds, int) or not 60 <= expires_in_seconds <= 3600:
            raise MailError("Authorization expiry must be between 60 and 3600 seconds")
        now = datetime.now(timezone.utc)
        expiry = now + timedelta(seconds=expires_in_seconds)
        scope = "send_once"
        status = "authorized"
        standing_grant_id = None
        if policy["mode"] == "external_approval":
            scope = "external_approval"
            status = "pending_approval"
        else:
            if policy["mode"] == "scoped_standing":
                standing = policy["standing_grant"]
                standing_expiry = datetime.fromisoformat(standing["expires_at"])
                if standing_expiry <= now:
                    raise MailError("Scoped standing grant has expired")
                standing_grant_id = policy["standing_grant_id"]
                with self.lock:
                    revoked = self.db.execute(
                        "SELECT 1 FROM standing_grant_revocations WHERE account=? AND principal_id=? AND grant_id=?",
                        (account, self.principal_id, standing_grant_id),
                    ).fetchone()
                if revoked:
                    raise MailError("Scoped standing grant has been revoked")
                scope = "standing_once"
                expiry = min(expiry, standing_expiry)
                if (expiry - now).total_seconds() < 60:
                    raise MailError("Standing grant expires too soon for a one-use authorization")
        with self.lock, self.db:
            row = self.db.execute("SELECT data,digest,status FROM drafts WHERE id=? AND account=? AND principal_id=?",
                                  (draft_id, account, self.principal_id)).fetchone()
            if not row or row[1] != revision or row[2] != "draft":
                raise MailError("Draft revision is stale or submission was already attempted")
            draft = json.loads(row[0])
            expected_route = self._route_digest(cfg)
            if draft.get("config_digest") != expected_route:
                raise MailError("Mailbox configuration changed; create a new draft")
            envelope_digest, summary = self._send_envelope(account, draft_id, revision, draft, scope=scope)
            if policy["mode"] == "scoped_standing":
                standing = policy["standing_grant"]
                allowed = set(standing["allowed_recipients"])
                domains = set(standing["allowed_domains"])
                for recipient in summary["recipients"]:
                    address = recipient.casefold()
                    domain = address.rsplit("@", 1)[-1] if "@" in address else ""
                    if address not in allowed and domain not in domains:
                        raise MailError("A recipient is outside the scoped standing grant")
                window_start = (now - timedelta(seconds=standing["window_seconds"])).isoformat()
                attempts = self.db.execute(
                    "SELECT COUNT(*) FROM send_authorizations WHERE account=? AND principal_id=? AND standing_grant_id=? AND consumed_at>=?",
                    (account, self.principal_id, standing_grant_id, window_start),
                ).fetchone()[0]
                if attempts >= standing["max_sends"]:
                    raise MailError("Scoped standing grant send-rate limit has been reached")
            authorization = self._create_authorization(
                account, draft_id, revision, draft, scope=scope, status=status,
                expires_at=expiry.isoformat(), standing_grant_id=standing_grant_id,
            )
        authorization["next_action"] = (
            "Wait for a listed approver to review this exact draft; check mail.authorizations for the decision, then send only after it is authorized."
            if status == "pending_approval"
            else "Review the exact recipient list and message, then call mail.send with this authorization ID and the same draft revision."
        )
        return authorization

    def approval_queue(self, account: str) -> list:
        cfg = self.account(account, "approve")
        now = datetime.now(timezone.utc).isoformat()
        with self.lock, self.db:
            self.db.execute(
                "UPDATE send_authorizations SET status='expired' WHERE account=? AND status='pending_approval' AND expires_at<=?",
                (account, now),
            )
            rows = self.db.execute(
                "SELECT id,draft_id,principal_id,revision,summary,envelope_digest,expires_at "
                "FROM send_authorizations WHERE account=? AND status='pending_approval' ORDER BY rowid DESC LIMIT 100",
                (account,),
            ).fetchall()
        pending = []
        for row in rows:
            try:
                owner_policy = self._send_policy(cfg, principal_id=row[2], account_name=account)
            except MailError:
                continue
            if owner_policy["mode"] != "external_approval" or self.principal_id not in owner_policy["approver_principal_ids"]:
                continue
            pending.append({"id": row[0], "draft_id": row[1], "principal_id": row[2],
                            "revision": row[3], **json.loads(row[4]),
                            "envelope_sha256": row[5], "expires_at": row[6],
                            "next_action": "review exact draft before approving or rejecting"})
        return pending

    def review_authorization(self, account: str, authorization_id: str) -> dict:
        cfg = self.account(account, "approve")
        with self.lock:
            authorization = self.db.execute(
                "SELECT draft_id,principal_id,revision,envelope_digest,scope,status,expires_at "
                "FROM send_authorizations WHERE id=? AND account=?",
                (authorization_id, account),
            ).fetchone()
            if not authorization or authorization[5] != "pending_approval":
                raise MailError("Pending approval unavailable")
            owner = authorization[1]
            draft_row = self.db.execute(
                "SELECT data,digest,status FROM drafts WHERE id=? AND account=? AND principal_id=?",
                (authorization[0], account, owner),
            ).fetchone()
        if authorization[6] <= datetime.now(timezone.utc).isoformat():
            with self.lock, self.db:
                self.db.execute(
                    "UPDATE send_authorizations SET status='expired' WHERE id=? AND account=? AND status='pending_approval'",
                    (authorization_id, account),
                )
            raise MailError("Approval request expired")
        policy = self._send_policy(cfg, principal_id=owner, account_name=account)
        if policy["mode"] != "external_approval" or self.principal_id not in policy["approver_principal_ids"]:
            raise MailError("This resident is not an authorized approver")
        if not draft_row or draft_row[1] != authorization[2] or draft_row[2] != "draft":
            raise MailError("Draft changed or was submitted; approval is no longer available")
        draft = json.loads(draft_row[0])
        if draft.get("config_digest") != self._route_digest(cfg, owner):
            raise MailError("Mailbox authorization changed; approval is no longer available")
        envelope_digest, summary = self._send_envelope(
            account, authorization[0], authorization[2], draft,
            scope=authorization[4], principal_id=owner,
        )
        if envelope_digest != authorization[3]:
            raise MailError("Draft envelope changed; approval is no longer available")
        return {"authorization_id": authorization_id, **summary,
                "envelope_sha256": envelope_digest, "expires_at": authorization[6],
                "status": "pending_approval", "draft": draft,
                "next_action": "approve or reject this exact revision"}

    def approve_authorization(self, account: str, authorization_id: str) -> dict:
        review = self.review_authorization(account, authorization_id)
        now = datetime.now(timezone.utc).isoformat()
        if review["expires_at"] <= now:
            raise MailError("Approval request expired")
        with self.lock, self.db:
            changed = self.db.execute(
                "UPDATE send_authorizations SET status='authorized',approved_by=? WHERE id=? AND account=? AND status='pending_approval' AND expires_at>?",
                (self.principal_id, authorization_id, account, now),
            ).rowcount
        if changed != 1:
            raise MailError("Approval request changed before approval was recorded")
        return {"authorization_id": authorization_id, "status": "authorized",
                "approved_by": self.principal_id, "envelope_sha256": review["envelope_sha256"],
                "next_action": "The draft owner can now submit this unchanged revision with mail.send and this authorization ID."}

    def reject_authorization(self, account: str, authorization_id: str) -> dict:
        self.review_authorization(account, authorization_id)
        now = datetime.now(timezone.utc).isoformat()
        with self.lock, self.db:
            changed = self.db.execute(
                "UPDATE send_authorizations SET status='rejected',revoked_at=? WHERE id=? AND account=? AND status='pending_approval'",
                (now, authorization_id, account),
            ).rowcount
        if changed != 1:
            raise MailError("Approval request changed before rejection was recorded")
        return {"authorization_id": authorization_id, "status": "rejected", "rejected_by": self.principal_id,
                "next_action": "The draft owner may revise the draft and request approval for the new revision."}

    def authorizations(self, account: str, draft_id: str | None = None) -> list:
        self.account(account, "send")
        now = datetime.now(timezone.utc)
        with self.lock, self.db:
            self.db.execute("UPDATE send_authorizations SET status='expired' WHERE account=? AND principal_id=? AND status IN ('authorized','pending_approval') AND expires_at<=?",
                            (account, self.principal_id, now.isoformat()))
            if draft_id:
                rows = self.db.execute(
                    "SELECT id,draft_id,revision,envelope_digest,summary,scope,status,created_at,expires_at,revoked_at,consumed_at,approved_by,standing_grant_id "
                    "FROM send_authorizations WHERE account=? AND principal_id=? AND draft_id=? ORDER BY rowid DESC LIMIT 100",
                    (account, self.principal_id, draft_id),
                ).fetchall()
            else:
                rows = self.db.execute(
                    "SELECT id,draft_id,revision,envelope_digest,summary,scope,status,created_at,expires_at,revoked_at,consumed_at,approved_by,standing_grant_id "
                    "FROM send_authorizations WHERE account=? AND principal_id=? ORDER BY rowid DESC LIMIT 100",
                    (account, self.principal_id),
                ).fetchall()
        return [{"id": row[0], "draft_id": row[1], "revision": row[2],
                 "envelope_sha256": row[3], **json.loads(row[4]), "scope": row[5],
                 "status": row[6], "created_at": row[7], "expires_at": row[8],
                 "revoked_at": row[9], "consumed_at": row[10],
                 "approved_by": row[11], "standing_grant_id": row[12]} for row in rows]

    def revoke_authorization(self, account: str, authorization_id: str) -> dict:
        self.account(account, "send")
        now = datetime.now(timezone.utc).isoformat()
        with self.lock, self.db:
            row = self.db.execute(
                "SELECT status FROM send_authorizations WHERE id=? AND account=? AND principal_id=?",
                (authorization_id, account, self.principal_id),
            ).fetchone()
            if row is None:
                raise MailError("Authorization unavailable")
            if row[0] in {"authorized", "pending_approval"}:
                self.db.execute(
                    "UPDATE send_authorizations SET status='revoked',revoked_at=? WHERE id=? AND account=? AND principal_id=? AND status IN ('authorized','pending_approval')",
                    (now, authorization_id, account, self.principal_id),
                )
                status = "revoked"
            else:
                status = row[0]
        return {"id": authorization_id, "status": status, "revoked_at": now if status == "revoked" else None}

    def reconcile(self, account: str, draft_id: str) -> dict:
        """Record one read-only provider Sent lookup; this method never resubmits mail."""
        cfg = self.account(account, "draft")
        with self.lock:
            row = self.db.execute(
                "SELECT data,digest,status,receipt FROM drafts WHERE id=? AND account=? AND principal_id=?",
                (draft_id, account, self.principal_id),
            ).fetchone()
        if not row:
            raise MailError("Draft unavailable")
        draft = json.loads(row[0])
        if draft.get("config_digest") != self._route_digest(cfg):
            raise MailError("Mailbox configuration changed; create a new draft")
        if row[2] not in {"sending", "unknown", "sent", "accepted_by_provider", "observed_in_sent"}:
            raise MailError("Only a submitted or uncertain draft can be reconciled")
        message_id = draft.get("message_id")
        if not isinstance(message_id, str) or not message_id or "\n" in message_id or "\r" in message_id:
            raise MailError("Draft has no usable Message-ID for reconciliation")
        provider = self._provider(account, cfg)
        error_type = None
        try:
            finder = getattr(provider, "find_sent_by_message_id", None)
            evidence = finder(message_id) if callable(finder) else {
                "supported": False, "observed": None, "reason": "provider_search_unavailable",
            }
            if not isinstance(evidence, dict) or not isinstance(evidence.get("supported"), bool):
                raise MailError("Provider returned an invalid reconciliation result")
            if not evidence["supported"]:
                outcome = "unsupported"
            elif evidence.get("observed") is True:
                outcome = "observed_in_sent"
            elif evidence.get("observed") is False:
                outcome = "not_observed"
            else:
                raise MailError("Provider returned an invalid Sent observation")
        except Exception as exc:
            outcome = "search_failed"
            evidence = {"supported": True, "observed": None}
            error_type = type(exc).__name__
        requested_at = datetime.now(timezone.utc).isoformat()
        reconciliation_id = uuid.uuid4().hex
        next_action = {
            "observed_in_sent": "Do not resend. A copy was found in provider Sent, but recipient delivery is not verified.",
            "not_observed": "Do not resend solely because no Sent copy was found. Check the provider UI later or confirm with the recipient before composing a new message.",
            "unsupported": "This provider cannot perform the Sent lookup. Check its mail UI manually; do not resend based only on this result.",
            "search_failed": "The Sent lookup failed. Retry reconciliation later or check the provider UI; do not send the message again.",
        }[outcome]
        details = {
            "evidence": evidence,
            "recipient_delivery": "not_verified",
            "error_type": error_type,
            "next_action": next_action,
        }
        record = {
            "id": reconciliation_id,
            "account": account,
            "draft_id": draft_id,
            "principal_id": self.principal_id,
            "requested_at": requested_at,
            "outcome": outcome,
            "message_id": message_id,
            **details,
        }
        with self.lock, self.db:
            self.db.execute(
                "INSERT INTO delivery_reconciliations(id,account,draft_id,principal_id,requested_at,outcome,evidence) VALUES (?,?,?,?,?,?,?)",
                (reconciliation_id, account, draft_id, self.principal_id, requested_at, outcome,
                 json.dumps(details)),
            )
            receipt = json.loads(row[3]) if row[3] else {"status": row[2]}
            receipt["latest_reconciliation"] = record
            new_status = "observed_in_sent" if outcome == "observed_in_sent" else row[2]
            self.db.execute(
                "UPDATE drafts SET status=?,receipt=? WHERE id=? AND account=? AND principal_id=?",
                (new_status, json.dumps(receipt), draft_id, account, self.principal_id),
            )
            history_rows = self.db.execute(
                "SELECT id,requested_at,outcome,evidence FROM delivery_reconciliations WHERE account=? AND draft_id=? AND principal_id=? ORDER BY rowid DESC LIMIT 100",
                (account, draft_id, self.principal_id),
            ).fetchall()
        history = [{"id": item[0], "requested_at": item[1], "outcome": item[2], **json.loads(item[3])}
                   for item in history_rows]
        return {**record, "history": history}

    def send(self, account: str, draft_id: str, revision: str, authorization_id: str) -> dict:
        cfg = self.account(account, "send")
        policy = self._send_policy(cfg, account_name=account)
        if policy["mode"] == "draft_only":
            raise MailError("This mailbox is configured for drafts only")
        now_dt = datetime.now(timezone.utc)
        now = now_dt.isoformat()
        with self.lock, self.db:
            self.db.execute("BEGIN IMMEDIATE")
            row = self.db.execute("SELECT data,digest,status,receipt FROM drafts WHERE id=? AND account=? AND principal_id=?",
                                  (draft_id, account, self.principal_id)).fetchone()
            if not row or row[1] != revision or row[2] != "draft":
                raise MailError("Draft revision is stale or submission was already attempted")
            draft = json.loads(row[0])
            if draft.get("config_digest") != self._route_digest(cfg):
                raise MailError("Mailbox configuration changed; create a new draft")
            authorization = self.db.execute(
                "SELECT revision,envelope_digest,scope,status,expires_at,approved_by,standing_grant_id FROM send_authorizations "
                "WHERE id=? AND account=? AND draft_id=? AND principal_id=?",
                (authorization_id, account, draft_id, self.principal_id),
            ).fetchone()
            if not authorization:
                raise MailError("A current one-use send authorization is required")
            if authorization[3] != "authorized":
                raise MailError(f"Send authorization is {authorization[3]}")
            if authorization[4] <= now:
                raise MailError("Send authorization expired; review and authorize the draft again")
            expected_scope = {
                "resident_authorization": "send_once",
                "external_approval": "external_approval",
                "scoped_standing": "standing_once",
            }[policy["mode"]]
            if authorization[0] != revision or authorization[2] != expected_scope:
                raise MailError("Send authorization does not match this draft revision")
            if policy["mode"] == "external_approval" and authorization[5] not in policy["approver_principal_ids"]:
                raise MailError("External approval is missing or no longer authorized")
            if policy["mode"] == "scoped_standing":
                standing = policy["standing_grant"]
                standing_id = policy["standing_grant_id"]
                if authorization[6] != standing_id:
                    raise MailError("Standing grant changed; request a new authorization")
                if datetime.fromisoformat(standing["expires_at"]) <= now_dt:
                    raise MailError("Scoped standing grant has expired")
                revoked = self.db.execute(
                    "SELECT 1 FROM standing_grant_revocations WHERE account=? AND principal_id=? AND grant_id=?",
                    (account, self.principal_id, standing_id),
                ).fetchone()
                if revoked:
                    raise MailError("Scoped standing grant has been revoked")
                window_start = (now_dt - timedelta(seconds=standing["window_seconds"])).isoformat()
                attempts = self.db.execute(
                    "SELECT COUNT(*) FROM send_authorizations WHERE account=? AND principal_id=? AND standing_grant_id=? AND consumed_at>=?",
                    (account, self.principal_id, standing_id, window_start),
                ).fetchone()[0]
                if attempts >= standing["max_sends"]:
                    raise MailError("Scoped standing grant send-rate limit has been reached")
            envelope_digest, _summary = self._send_envelope(
                account, draft_id, revision, draft, scope=authorization[2]
            )
            if authorization[1] != envelope_digest:
                raise MailError("Send authorization does not match the current message envelope")
            consumed = self.db.execute(
                "UPDATE send_authorizations SET status='consumed',consumed_at=? WHERE id=? AND account=? AND principal_id=? AND status='authorized'",
                (now, authorization_id, account, self.principal_id),
            ).rowcount
            if consumed != 1:
                raise MailError("Send authorization was already used")
            changed = self.db.execute("UPDATE drafts SET status='sending' WHERE id=? AND account=? AND principal_id=? AND digest=? AND status='draft'",
                                      (draft_id, account, self.principal_id, revision)).rowcount
            if changed != 1:
                raise MailError("Draft submission was already attempted")
            self.db.execute("UPDATE send_authorizations SET status='invalidated' WHERE account=? AND draft_id=? AND principal_id=? AND status IN ('authorized','pending_approval')",
                            (account, draft_id, self.principal_id))
        try:
            result = self._provider(account, cfg).send(draft)
        except Exception as exc:
            receipt = {"status": "unknown", "at": datetime.now(timezone.utc).isoformat(),
                       "actor_principal_id": self.principal_id, "authorization_id": authorization_id,
                       "envelope_sha256": authorization[1], "message_id": draft.get("message_id"),
                       "error_type": type(exc).__name__}
            with self.lock, self.db:
                self.db.execute("UPDATE drafts SET status='unknown',receipt=? WHERE id=? AND account=? AND principal_id=?",
                                (json.dumps(receipt), draft_id, account, self.principal_id))
            raise MailError("Delivery outcome is unknown; check Sent before taking any further action") from exc
        receipt = {"status": "accepted_by_provider", "at": datetime.now(timezone.utc).isoformat(),
                   "actor_principal_id": self.principal_id, "authorization_id": authorization_id,
                   "envelope_sha256": authorization[1], "provider_result": result}
        with self.lock, self.db:
            self.db.execute("UPDATE drafts SET status='accepted_by_provider',receipt=? WHERE id=? AND account=? AND principal_id=?",
                            (json.dumps(receipt), draft_id, account, self.principal_id))
        return {"id": draft_id, "revision": revision, "receipt": receipt,
                "next_action": "The provider accepted this submission. Optionally call mail.reconcile to check Sent; do not resend, and remember that recipient delivery is not verified."}

