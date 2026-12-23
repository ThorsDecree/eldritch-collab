import base64
import json
from email.message import EmailMessage
from unittest.mock import patch

import pytest

from vestigia_mcp.mail.providers import Gmail, ImapSmtp, MailError, imap_search


class Response:
    def __init__(self, payload):
        self.payload = json.dumps(payload).encode()
    def __enter__(self):
        return self
    def __exit__(self, *args):
        pass
    def read(self, size):
        return self.payload[:size]


def test_gmail_validates_identity_and_reads_without_changing_flags(monkeypatch):
    monkeypatch.setenv("MAIL_TOKEN_TEST", "secret")
    message = EmailMessage()
    message["From"] = "friend@example.com"
    message["Subject"] = "Hello"
    message.set_content("A letter")
    raw = base64.urlsafe_b64encode(message.as_bytes()).decode().rstrip("=")
    responses = [Response({"emailAddress": "resident@example.com"}), Response({"id": "m1", "threadId": "t1", "labelIds": ["UNREAD"], "raw": raw})]
    with patch("urllib.request.urlopen", side_effect=responses) as call:
        provider = Gmail({"token_env": "MAIL_TOKEN_TEST", "mailbox_email": "resident@example.com"})
        result = provider.read("INBOX", {"id": "m1"})
    assert result["text"].strip() == "A letter"
    assert result["unread"] is True
    assert [entry.args[0].method for entry in call.call_args_list] == ["GET", "GET"]


def test_gmail_wrong_identity_is_denied_before_mail_access(monkeypatch):
    monkeypatch.setenv("MAIL_TOKEN_TEST", "secret")
    with patch("urllib.request.urlopen", return_value=Response({"emailAddress": "wrong@example.com"})) as call:
        provider = Gmail({"token_env": "MAIL_TOKEN_TEST", "mailbox_email": "resident@example.com"})
        with pytest.raises(MailError, match="different mailbox"):
            provider.read("INBOX", {"id": "m1"})
        assert call.call_count == 1


class FakeImap:
    def __init__(self, validity=b"123"):
        self.validity = validity
        self.requests = []
    def __enter__(self):
        return self
    def __exit__(self, *args):
        pass
    def select(self, folder, readonly):
        self.requests.append(("select", folder, readonly))
        return "OK", [b"1"]
    def response(self, name):
        return "UIDVALIDITY", [self.validity]
    def uid(self, *args):
        self.requests.append(args)
        if args[0] == "fetch" and args[2] == "(RFC822.SIZE FLAGS)":
            return "OK", [b'1 (UID 42 RFC822.SIZE 128 FLAGS ())']
        if args[0] == "fetch":
            return "OK", [(b"body", b"From: a@example.com\r\nSubject: hello\r\n\r\nHi")]
        return "OK", [b""]


def test_imap_peek_and_uidvalidity_guard():
    transport = ImapSmtp({})
    imap = FakeImap()
    with patch.object(transport, "connect", return_value=imap):
        result = transport.read("INBOX", {"id": "42", "uidvalidity": "123"})
    assert result["unread"] is True
    assert ("fetch", "42", "(BODY.PEEK[])") in imap.requests
    changed = FakeImap(b"456")
    with patch.object(transport, "connect", return_value=changed):
        with pytest.raises(MailError, match="UIDVALIDITY changed"):
            transport.read("INBOX", {"id": "42", "uidvalidity": "123"})
    assert not any(item[0] == "fetch" for item in changed.requests)


def test_smtp_uses_envelope_addresses_and_message_id(monkeypatch):
    monkeypatch.setenv("IMAP_PASS_TEST", "secret")
    class FakeSmtp:
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def login(self, username, password): self.login_args = (username, password)
        def sendmail(self, sender, recipients, raw):
            self.arguments = (sender, recipients, raw)
            return {}
    smtp = FakeSmtp()
    draft = {"from": "Resident <resident@example.com>", "to": "Friend <friend@example.com>",
             "subject": "Hi", "text": "Hello", "message_id": "<sent@example.com>"}
    provider = ImapSmtp({"smtp_host": "smtp.example.com", "username": "resident", "password_env": "IMAP_PASS_TEST"})
    with patch("smtplib.SMTP_SSL", return_value=smtp):
        result = provider.send(draft)
    assert smtp.arguments[0] == "resident@example.com"
    assert smtp.arguments[1] == ["friend@example.com"]
    assert result["message_id"] == "<sent@example.com>"


def test_imap_search_compilation_and_bad_fields():
    assert imap_search('from:friend@example.com subject:"hello world" is:unread after:2026-12-20') == [
        "FROM", '"friend@example.com"', "SUBJECT", '"hello world"', "UNSEEN", "SINCE", "20-Dec-2026"]
    with pytest.raises(MailError, match="Unknown IMAP search field"):
        imap_search("strange:value")


def test_imap_pages_keep_search_snapshot():
    class SearchImap(FakeImap):
        def uid(self, *args):
            self.requests.append(args)
            return "OK", [b"1 2 3"]
    provider = ImapSmtp({})
    first, second = SearchImap(), SearchImap()
    with patch.object(provider, "connect", side_effect=[first, second]):
        items, cursor = provider.list_page("INBOX", "is:unread", 2, None)
        rest, next_cursor = provider.list_page("INBOX", "is:unread", 2, cursor)
    assert [m["id"] for m in items] == ["3", "2"]
    assert [m["id"] for m in rest] == ["1"]
    assert next_cursor is None
    assert not any(item[0] == "search" for item in second.requests)
