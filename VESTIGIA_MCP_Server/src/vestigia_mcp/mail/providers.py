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
            "cc": str(msg.get("Cc", "")), "subject": str(msg.get("Subject", "")),
            "date": str(msg.get("Date", "")), "message_id": str(msg.get("Message-ID", "")),
            "references": str(msg.get("References", "")), "in_reply_to": str(msg.get("In-Reply-To", "")),
            "text": "\n".join(parts), "attachments": attachments}


def compose(draft: dict) -> bytes:
    msg = EmailMessage(policy=policy.SMTP)
    for key, header in (("from", "From"), ("to", "To"), ("cc", "Cc"), ("subject", "Subject"),
                        ("in_reply_to", "In-Reply-To"), ("references", "References"), ("message_id", "Message-ID")):
        if draft.get(key):
            msg[header] = draft[key]
    msg.set_content(draft["text"])
    return msg.as_bytes()


def addresses(draft: dict) -> list[str]:
    return [address for _, address in getaddresses([draft.get("to", ""), draft.get("cc", "")]) if address]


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
    def __init__(self, config: dict):
        self.config = config
        self.verified = False
        self._oauth_lock = threading.Lock()
        self._cached_access_token = ""
        self._access_token_expires_at = 0.0

    def _uses_refresh_token(self) -> bool:
        return all(self.config.get(key) for key in (
            "refresh_token_env", "client_id_env", "client_secret_env"
        ))

    def _access_token(self, *, refresh: bool = False) -> str:
        if not self._uses_refresh_token():
            return secret(self.config["token_env"])
        with self._oauth_lock:
            now = time.monotonic()
            if not refresh and self._cached_access_token and now < self._access_token_expires_at:
                return self._cached_access_token
            form = urllib.parse.urlencode({
                "client_id": secret(self.config["client_id_env"]),
                "client_secret": secret(self.config["client_secret_env"]),
                "refresh_token": secret(self.config["refresh_token_env"]),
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


class ImapSmtp:
    def __init__(self, config: dict):
        self.config = config

    def connect(self):
        c = imaplib.IMAP4_SSL(self.config["imap_host"], self.config.get("imap_port", 993),
                              ssl_context=ssl.create_default_context(), timeout=25)
        c.login(self.config["username"], secret(self.config["password_env"]))
        return c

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
            c.login(self.config["username"], secret(self.config["password_env"]))
            sender = getaddresses([draft["from"]])
            if len(sender) != 1 or not sender[0][1]:
                raise MailError("Configured sender address is invalid")
            refused = c.sendmail(sender[0][1], addresses(draft), compose(draft))
            if refused:
                raise MailError("SMTP refused one or more recipients; delivery may be partial")
        return {"message_id": draft["message_id"]}
