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


def test_gmail_sent_reconciliation_verifies_message_id_header():
    provider = Gmail({"token_env": "MAIL_TOKEN_TEST", "mailbox_email": "resident@example.com"})
    calls = []

    def request(method, path, query=None, body=None):
        calls.append((method, path, query, body))
        if path == "/messages":
            return {"messages": [{"id": "provider-1"}]}
        return {"payload": {"headers": [{"name": "Message-ID", "value": "<stable@example.com>"}]}}

    provider.request = request
    result = provider.find_sent_by_message_id("<stable@example.com>")

    assert result["supported"] is True
    assert result["observed"] is True
    assert result["provider_message_id"] == "provider-1"
    assert calls[0][2]["q"] == "in:sent rfc822msgid:<stable@example.com>"
    assert calls[1][2] == {"format": "metadata", "metadataHeaders": "Message-ID"}


def test_gmail_sent_reconciliation_fails_closed_on_truncated_search():
    provider = Gmail({"token_env": "MAIL_TOKEN_TEST", "mailbox_email": "resident@example.com"})
    provider.request = lambda *_args, **_kwargs: {"messages": [{"id": "g1"}], "nextPageToken": "more"}

    with pytest.raises(MailError, match="too many"):
        provider.find_sent_by_message_id("<stable@example.com>")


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


def test_imap_sent_reconciliation_requires_configured_folder_and_reads_headers_only():
    transport = ImapSmtp({})
    assert transport.find_sent_by_message_id("<stable@example.com>")["supported"] is False

    class SentImap(FakeImap):
        def uid(self, *args):
            self.requests.append(args)
            if args[0] == "search":
                return "OK", [b"42"]
            return "OK", [(b"headers", b"Message-ID: <stable@example.com>\r\n\r\n")]

    transport = ImapSmtp({"sent_folder": "Sent"})
    imap = SentImap()
    with patch.object(transport, "connect", return_value=imap):
        result = transport.find_sent_by_message_id("<stable@example.com>")

    assert result["supported"] is True
    assert result["observed"] is True
    assert result["sent_folder"] == "Sent"
    assert ("fetch", "42", "(BODY.PEEK[HEADER.FIELDS (MESSAGE-ID)])") in imap.requests


def test_imap_sent_reconciliation_fails_closed_on_too_many_candidates():
    class ManyCandidates(FakeImap):
        def uid(self, *args):
            self.requests.append(args)
            if args[0] == "search":
                return "OK", [b" ".join(str(uid).encode() for uid in range(21))]
            raise AssertionError("candidate lookup should stop at the bound")

    provider = ImapSmtp({"sent_folder": "Sent"})
    imap = ManyCandidates()
    with patch.object(provider, "connect", return_value=imap):
        with pytest.raises(MailError, match="too many"):
            provider.find_sent_by_message_id("<stable@example.com>")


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
