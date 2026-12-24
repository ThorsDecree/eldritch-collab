"""Gmail and IMAP/SMTP mail transports. All network clients use TLS."""
from __future__ import annotations

import base64
import email
import imaplib
import json
import os
import re
import shlex
import smtplib
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from email.message import EmailMessage
from email import policy
from email.utils import getaddresses
from datetime import datetime


class MailError(ValueError):
    pass


def secret(name: str) -> str:
    value = os.environ.get(name, "")
    if not value:
        raise MailError(f"Missing configured credential: {name}")
    return value


def parse_message(raw: bytes) -> dict:
    msg = email.message_from_bytes(raw, policy=policy.default)
    parts = []
    attachments = []
    for part in msg.walk():
        if part.is_multipart():
            continue
        name = part.get_filename()
        if name or part.get_content_disposition() == "attachment":
            attachments.append({"filename": name, "content_type": part.get_content_type()})
        elif part.get_content_type() == "text/plain":
            try:
                parts.append(part.get_content())
            except (LookupError, UnicodeError):
                parts.append((part.get_payload(decode=True) or b"").decode("utf-8", errors="replace"))
    return {"from": str(msg.get("From", "")), "to": str(msg.get("To", "")),
            "cc": str(msg.get("Cc", "")), "bcc": str(msg.get("Bcc", "")),
            "subject": str(msg.get("Subject", "")),
            "date": str(msg.get("Date", "")), "message_id": str(msg.get("Message-ID", "")),
            "references": str(msg.get("References", "")), "in_reply_to": str(msg.get("In-Reply-To", "")),
            "text": "\n".join(parts), "attachments": attachments}


def compose(draft: dict, *, include_bcc_header: bool = True) -> bytes:
    msg = EmailMessage(policy=policy.SMTP)
    for key, header in (("from", "From"), ("to", "To"), ("cc", "Cc"), ("subject", "Subject"),
                        ("in_reply_to", "In-Reply-To"), ("references", "References"), ("message_id", "Message-ID")):
        if draft.get(key):
            msg[header] = draft[key]
    if include_bcc_header and draft.get("bcc"):
        msg["Bcc"] = draft["bcc"]
    msg.set_content(draft["text"])
    return msg.as_bytes()


def addresses(draft: dict) -> list[str]:
    fields = [
        value for value in (draft.get("to", ""), draft.get("cc", ""), draft.get("bcc", ""))
        if isinstance(value, str) and value.strip()
    ]
    return [address for _, address in getaddresses(fields) if address]


def imap_search(query: str) -> list[str]:
    """Compile a small safe subset of search syntax to IMAP search keys."""
    try:
        words = shlex.split(query)
    except ValueError as exc:
        raise MailError("Malformed search query") from exc
    criteria = []
    for word in words:
        if not word.isascii() or any(ord(ch) < 32 or ord(ch) == 127 for ch in word):
            raise MailError("IMAP search currently supports ASCII text")
        if word.lower() in ("is:unread", "is:read"):
            criteria.append("UNSEEN" if word.lower() == "is:unread" else "SEEN")
            continue
        key, sep, value = word.partition(":")
        key = key.lower()
        if sep and key in ("from", "to", "subject"):
            if not value:
                raise MailError("Empty search field")
            criteria.extend([key.upper(), '"' + value.replace('\\', '\\\\').replace('"', '\\"') + '"'])
        elif sep and key in ("after", "before"):
            try:
                date = datetime.strptime(value, "%Y-%m-%d").strftime("%d-%b-%Y")
            except ValueError as exc:
                raise MailError("Search dates must be YYYY-MM-DD") from exc
            criteria.extend(["SINCE" if key == "after" else "BEFORE", date])
        elif sep:
            raise MailError("Unknown IMAP search field")
        else:
            criteria.extend(["TEXT", '"' + word.replace('\\', '\\\\').replace('"', '\\"') + '"'])
    return criteria or ["ALL"]


class Gmail:
    def __init__(self, config: dict, *, credential_vault=None, credential_values: dict[str, str] | None = None):
        self.config = config
        self.credential_vault = credential_vault
        self.credential_values = credential_values or {}
        self.verified = False
        self._oauth_lock = threading.Lock()
        self._cached_access_token = ""
        self._access_token_expires_at = 0.0

    def _uses_refresh_token(self) -> bool:
        refs = self.config.get("credential_refs", {})
        configured = []
        for field, env_key in (("refresh_token", "refresh_token_env"),
                               ("client_id", "client_id_env"),
                               ("client_secret", "client_secret_env")):
            env_name = self.config.get(env_key)
            reference = refs.get(field) if isinstance(refs, dict) else None
            if bool(env_name) == bool(reference):
                return False
            configured.append(bool(env_name or reference))
        return all(configured)

    def _credential(self, field: str, env_key: str) -> str:
        if field in self.credential_values:
            value = self.credential_values[field]
            if isinstance(value, str) and value:
                return value
        refs = self.config.get("credential_refs", {})
        reference = refs.get(field) if isinstance(refs, dict) else None
        env_name = self.config.get(env_key)
        if reference and env_name:
            raise MailError("Mail credential configuration is ambiguous")
        if reference:
            if self.credential_vault is None:
                raise MailError("Mail credential store is unavailable")
            return self.credential_vault.get(reference)
        if isinstance(env_name, str) and env_name.strip():
            return secret(env_name)
        raise MailError("Mail credential configuration is incomplete")

    def _access_token(self, *, refresh: bool = False) -> str:
        if not self._uses_refresh_token():
            return self._credential("access_token", "token_env")
        with self._oauth_lock:
            now = time.monotonic()
            if not refresh and self._cached_access_token and now < self._access_token_expires_at:
                return self._cached_access_token
            form = urllib.parse.urlencode({
                "client_id": self._credential("client_id", "client_id_env"),
                "client_secret": self._credential("client_secret", "client_secret_env"),
                "refresh_token": self._credential("refresh_token", "refresh_token_env"),
                "grant_type": "refresh_token",
            }).encode("ascii")
            req = urllib.request.Request(
                "https://oauth2.googleapis.com/token",
                method="POST",
                data=form,
                headers={"Content-Type": "application/x-www-form-urlencoded"},
            )
            try:
                with urllib.request.urlopen(req, timeout=25) as response:
                    data = response.read(65_537)
                    if len(data) > 65_536:
                        raise MailError("Gmail OAuth response exceeds the size limit")
                    result = json.loads(data)
            except urllib.error.HTTPError as exc:
                raise MailError(f"Gmail OAuth token refresh returned HTTP {exc.code}") from exc
            except (OSError, json.JSONDecodeError) as exc:
                raise MailError("Gmail OAuth token refresh failed") from exc
            token = result.get("access_token") if isinstance(result, dict) else None
            token_type = result.get("token_type", "Bearer") if isinstance(result, dict) else ""
            try:
                expires_in = int(result.get("expires_in", 0)) if isinstance(result, dict) else 0
            except (TypeError, ValueError):
                expires_in = 0
            if not isinstance(token, str) or not token or str(token_type).casefold() != "bearer" or expires_in <= 0:
                raise MailError("Gmail OAuth response did not contain a usable bearer token")
            self._cached_access_token = token
            # Refresh one minute early to avoid handing a nearly expired token to a request.
            self._access_token_expires_at = time.monotonic() + max(0, expires_in - 60)
            return token

    def request(self, method: str, path: str, query: dict | None = None, body: dict | None = None) -> dict:
        if path != "/profile" and not self.verified:
            expected = self.config.get("mailbox_email", "").strip()
            if not expected:
                raise MailError("Gmail mailbox_email must be configured")
            actual = self.request("GET", "/profile").get("emailAddress", "")
            if actual.casefold() != expected.casefold():
                raise MailError("Gmail credential belongs to a different mailbox")
            self.verified = True
        url = "https://gmail.googleapis.com/gmail/v1/users/me" + path
        if query:
            url += "?" + urllib.parse.urlencode(query)
        retried_after_refresh = False
        while True:
            access_token = self._access_token(refresh=retried_after_refresh)
            req = urllib.request.Request(url, method=method, data=json.dumps(body).encode() if body is not None else None,
                headers={"Authorization": "Bearer " + access_token, "Content-Type": "application/json"})
            try:
                with urllib.request.urlopen(req, timeout=25) as response:
                    data = response.read(8_000_001)
                    if len(data) > 8_000_000:
                        raise MailError("Provider response exceeds the 8 MB limit")
                    return json.loads(data)
            except urllib.error.HTTPError as exc:
                if exc.code == 401 and self._uses_refresh_token() and not retried_after_refresh:
                    retried_after_refresh = True
                    continue
                raise MailError(f"Gmail returned HTTP {exc.code}") from exc
            except (OSError, json.JSONDecodeError) as exc:
                raise MailError("Gmail connection failed") from exc

    def list_page(self, folder: str, query: str, limit: int, cursor: str | None) -> tuple[list, str | None]:
        args = {"q": query, "maxResults": limit}
        if folder:
            args["labelIds"] = folder
        if cursor:
            args["pageToken"] = cursor
        result = self.request("GET", "/messages", args)
        return result.get("messages", []), result.get("nextPageToken")

    def folders(self) -> list:
        return [{"id": label["id"], "name": label.get("name", label["id"])}
                for label in self.request("GET", "/labels").get("labels", [])]

    def thread_messages(self, thread_id: str) -> list:
        result = self.request("GET", "/threads/" + urllib.parse.quote(thread_id, safe=""), {"format": "minimal"})
        return [{"id": message["id"]} for message in result.get("messages", [])]

    def read(self, folder: str, locator: dict) -> dict:
        msg_id = locator["id"]
        result = self.request("GET", "/messages/" + urllib.parse.quote(msg_id, safe=""), {"format": "raw"})
        raw = result.get("raw", "")
        if not isinstance(raw, str) or not raw:
            raise MailError("Gmail response did not contain message data")
        message = parse_message(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)))
        message.update({"id": msg_id, "thread_id": result.get("threadId"),
                        "unread": "UNREAD" in result.get("labelIds", []), "labels": result.get("labelIds", [])})
        return message

    def set_unread(self, folder: str, locator: dict, unread: bool) -> None:
        self.request("POST", "/messages/" + urllib.parse.quote(locator["id"], safe="") + "/modify",
                     body={"addLabelIds" if unread else "removeLabelIds": ["UNREAD"]})

    def send(self, draft: dict) -> dict:
        raw = base64.urlsafe_b64encode(compose(draft)).decode().rstrip("=")
        body = {"raw": raw}
        if draft.get("thread_id"):
            body["threadId"] = draft["thread_id"]
        return self.request("POST", "/messages/send", body=body)

    def find_sent_by_message_id(self, message_id: str) -> dict:
        """Search Gmail Sent and verify the exact Message-ID header without reading bodies."""
        if not isinstance(message_id, str) or not message_id or any(ord(ch) < 32 for ch in message_id):
            raise MailError("Message-ID is invalid for reconciliation")
        result = self.request("GET", "/messages", {
            "q": f"in:sent rfc822msgid:{message_id}",
            "maxResults": "20",
        })
        if not isinstance(result, dict):
            raise MailError("Gmail returned an invalid Sent search result")
        candidates = result.get("messages", [])
        if not isinstance(candidates, list):
            raise MailError("Gmail returned an invalid Sent search result")
        if result.get("nextPageToken"):
            raise MailError("Gmail Sent search returned too many Message-ID candidates")
        checked = 0
        for candidate in candidates[:20]:
            provider_id = candidate.get("id") if isinstance(candidate, dict) else None
            if not isinstance(provider_id, str) or not provider_id:
                raise MailError("Gmail returned an invalid Sent message reference")
            detail = self.request(
                "GET", "/messages/" + urllib.parse.quote(provider_id, safe=""),
                {"format": "metadata", "metadataHeaders": "Message-ID"},
            )
            payload = detail.get("payload", {}) if isinstance(detail, dict) else {}
            headers = payload.get("headers", []) if isinstance(payload, dict) else []
            if not isinstance(headers, list):
                raise MailError("Gmail returned invalid Message-ID metadata")
            checked += 1
            message_id_headers = [item.get("value", "") for item in headers
                                  if isinstance(item, dict) and str(item.get("name", "")).casefold() == "message-id"]
            if not message_id_headers:
                raise MailError("Gmail omitted Message-ID metadata during Sent reconciliation")
            observed = message_id_headers[0]
            if isinstance(observed, str) and observed.strip().casefold() == message_id.strip().casefold():
                return {"supported": True, "observed": True, "provider_message_id": provider_id,
                        "search": "Gmail Sent header match", "candidates_checked": checked}
        return {"supported": True, "observed": False, "search": "Gmail Sent header search",
                "candidates_checked": checked}


class ImapSmtp:
    def __init__(self, config: dict, *, credential_vault=None, credential_values: dict[str, str] | None = None):
        self.config = config
        self.credential_vault = credential_vault
        self.credential_values = credential_values or {}

    def _password(self) -> str:
        if isinstance(self.credential_values.get("password"), str) and self.credential_values["password"]:
            return self.credential_values["password"]
        refs = self.config.get("credential_refs", {})
        reference = refs.get("password") if isinstance(refs, dict) else None
        env_name = self.config.get("password_env")
        if reference and env_name:
            raise MailError("Mail credential configuration is ambiguous")
        if reference:
            if self.credential_vault is None:
                raise MailError("Mail credential store is unavailable")
            return self.credential_vault.get(reference)
        if isinstance(env_name, str) and env_name.strip():
            return secret(env_name)
        raise MailError("Mail credential configuration is incomplete")

    def connect(self):
        c = imaplib.IMAP4_SSL(self.config["imap_host"], self.config.get("imap_port", 993),
                              ssl_context=ssl.create_default_context(), timeout=25)
        c.login(self.config["username"], self._password())
        return c

    def verify_credentials(self) -> None:
        """Authenticate to both TLS endpoints without reading or sending mail."""
        try:
            with self.connect() as imap:
                status, _ = imap.noop()
                if status != "OK":
                    raise MailError("IMAP authentication check failed")
            with smtplib.SMTP_SSL(self.config["smtp_host"], self.config.get("smtp_port", 465),
                                  context=ssl.create_default_context(), timeout=25) as smtp:
                smtp.login(self.config["username"], self._password())
                code, _ = smtp.noop()
                if code != 250:
                    raise MailError("SMTP authentication check failed")
        except MailError:
            raise
        except Exception as exc:
            raise MailError("IMAP/SMTP authentication check failed; verify the TLS hosts and credentials") from exc

    def select(self, c, folder: str):
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in folder):
            raise MailError("Invalid folder")
        quoted = '"' + folder.replace('\\', '\\\\').replace('"', '\\"') + '"'
        status, _ = c.select(quoted, readonly=True)
        if status != "OK":
            raise MailError("Unable to open IMAP folder")
        typ, data = c.response("UIDVALIDITY")
        if typ != "UIDVALIDITY" or not data or not data[0]:
            raise MailError("IMAP server did not provide UIDVALIDITY")
        return data[0].decode()

    def folders(self) -> list:
        with self.connect() as c:
            status, rows = c.list()
            if status != "OK":
                raise MailError("Cannot list IMAP folders")
            result = []
            for row in rows or []:
                if not isinstance(row, bytes):
                    continue
                match = re.match(rb'^\([^)]*\) (?:"(?:[^"\\]|\\.)*"|NIL) (.*)$', row)
                if not match:
                    continue
                raw = match.group(1).strip()
                if raw.startswith(b'"') and raw.endswith(b'"'):
                    raw = re.sub(rb'\\(.)', rb'\1', raw[1:-1])
                name = raw.decode("ascii", errors="replace")
                result.append({"id": name, "name": name})
            return result

    def list_page(self, folder: str, query: str, limit: int, cursor: str | None) -> tuple[list, str | None]:
        with self.connect() as c:
            validity = self.select(c, folder)
            if cursor:
                saved = json.loads(cursor)
                if saved["validity"] != validity:
                    raise MailError("Mailbox UIDVALIDITY changed; restart your browse")
                ids, start = saved["ids"], saved["offset"]
            else:
                status, data = c.uid("search", None, *imap_search(query))
                if status != "OK":
                    raise MailError("IMAP search failed")
                ids = data[0].decode().split()[::-1]
                if len(ids) > 10_000:
                    raise MailError("More than 10,000 IMAP results; narrow your search")
                start = 0
        next_cursor = json.dumps({"ids": ids, "offset": start + limit, "validity": validity}) if start + limit < len(ids) else None
        return [{"id": uid, "uidvalidity": validity} for uid in ids[start:start + limit]], next_cursor

    def read(self, folder: str, locator: dict) -> dict:
        with self.connect() as c:
            validity = self.select(c, folder)
            if validity != locator.get("uidvalidity"):
                raise MailError("Mailbox UIDVALIDITY changed; restart your browse")
            status, data = c.uid("fetch", locator["id"], "(RFC822.SIZE FLAGS)")
            if status != "OK" or not data or not isinstance(data[0], bytes):
                raise MailError("Message no longer available")
            match = re.search(rb"RFC822.SIZE (\d+)", data[0])
            if not match or int(match.group(1)) > 5_000_000:
                raise MailError("Message exceeds the 5 MB limit")
            unread = b"\\Seen" not in data[0]
            status, body = c.uid("fetch", locator["id"], "(BODY.PEEK[])")
            if status != "OK" or not body or not isinstance(body[0], tuple):
                raise MailError("Message no longer available")
            msg = parse_message(body[0][1])
        return {**msg, "id": locator["id"], "uidvalidity": validity, "unread": unread}

    def set_unread(self, folder: str, locator: dict, unread: bool) -> None:
        with self.connect() as c:
            if self.select(c, folder) != locator.get("uidvalidity"):
                raise MailError("Mailbox UIDVALIDITY changed; restart your browse")
            quoted = '"' + folder.replace('\\', '\\\\').replace('"', '\\"') + '"'
            status, _ = c.select(quoted, readonly=False)
            if status != "OK":
                raise MailError("Cannot modify IMAP folder")
            typ, current = c.response("UIDVALIDITY")
            if typ != "UIDVALIDITY" or not current or not current[0] or current[0].decode() != locator["uidvalidity"]:
                raise MailError("Mailbox UIDVALIDITY changed; restart your browse")
            status, _ = c.uid("store", locator["id"], "-FLAGS.SILENT" if unread else "+FLAGS.SILENT", "(\\Seen)")
            if status != "OK":
                raise MailError("Unable to update message flag")

    def send(self, draft: dict) -> dict:
        with smtplib.SMTP_SSL(self.config["smtp_host"], self.config.get("smtp_port", 465),
                              context=ssl.create_default_context(), timeout=25) as c:
            c.login(self.config["username"], self._password())
            sender = getaddresses([draft["from"]])
            if len(sender) != 1 or not sender[0][1]:
                raise MailError("Configured sender address is invalid")
            # Bcc recipients belong in the SMTP envelope, never in the delivered headers.
            refused = c.sendmail(sender[0][1], addresses(draft), compose(draft, include_bcc_header=False))
            if refused:
                raise MailError("SMTP refused one or more recipients; delivery may be partial")
        return {"message_id": draft["message_id"]}

    def find_sent_by_message_id(self, message_id: str) -> dict:
        """Search one explicitly configured Sent folder; never infer mailbox folder names."""
        sent_folder = self.config.get("sent_folder")
        if not isinstance(sent_folder, str) or not sent_folder.strip():
            return {"supported": False, "observed": None, "reason": "sent_folder_not_configured"}
        if (not isinstance(message_id, str) or not message_id or len(message_id) > 998
                or any(ord(ch) < 32 or ch in {'"', "\\"} for ch in message_id)):
            raise MailError("Message-ID is invalid for reconciliation")
        quoted_id = '"' + message_id + '"'
        with self.connect() as c:
            validity = self.select(c, sent_folder)
            status, data = c.uid("search", None, "HEADER", "Message-ID", quoted_id)
            if status != "OK":
                raise MailError("IMAP Sent search failed")
            raw_ids = (data[0] if data and data[0] else b"").split()
            if len(raw_ids) > 20:
                raise MailError("IMAP Sent search returned too many Message-ID candidates")
            checked = 0
            for uid in raw_ids[:20]:
                status, body = c.uid("fetch", uid.decode("ascii"), "(BODY.PEEK[HEADER.FIELDS (MESSAGE-ID)])")
                if status != "OK" or not body or not isinstance(body[0], tuple):
                    raise MailError("IMAP could not verify a Sent Message-ID candidate")
                checked += 1
                observed = parse_message(body[0][1]).get("message_id", "").strip()
                if not observed:
                    raise MailError("IMAP omitted Message-ID metadata during Sent reconciliation")
                if observed.casefold() == message_id.strip().casefold():
                    return {"supported": True, "observed": True, "sent_folder": sent_folder,
                            "uidvalidity": validity, "uid": uid.decode("ascii"),
                            "search": "IMAP Sent header match", "candidates_checked": checked}
        return {"supported": True, "observed": False, "sent_folder": sent_folder,
                "uidvalidity": validity, "search": "IMAP Sent header search",
                "candidates_checked": checked}

