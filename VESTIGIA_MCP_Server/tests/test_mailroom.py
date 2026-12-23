import json
import asyncio
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from vestigia_mcp.mail.providers import MailError, parse_message, compose
from vestigia_mcp.mail.service import Mailroom


class FakeProvider:
    def __init__(self):
        self.messages = {str(i): {"id": str(i), "subject": f"Letter {i}", "from": "friend@example.com",
                         "text": "hello there", "message_id": f"<{i}@example.com>", "unread": True} for i in range(4)}
        self.sent = []
        self.fail = False

    def list_page(self, folder, query, limit, cursor):
        ids = list(self.messages)
        start = int(cursor or 0)
        return [{"id": i} for i in ids[start:start+limit]], str(start+limit) if start+limit < len(ids) else None

    def read(self, folder, locator):
        return dict(self.messages[locator["id"]])

    def folders(self):
        return [{"id": "INBOX", "name": "Inbox"}]

    def set_unread(self, folder, locator, unread):
        self.messages[locator["id"]]["unread"] = unread

    def send(self, draft):
        self.sent.append(draft)
        if self.fail:
            raise OSError("lost acknowledgement")
        return {"id": "accepted"}


@pytest.fixture
def setup_mail(tmp_path):
    config = tmp_path / "accounts.json"
    config.write_text(json.dumps({"accounts": {"liora": {"provider": "gmail", "address": "resident@example.com", "mailbox_email": "resident@example.com", "token_env": "MAIL_TOKEN", "grants": ["read", "draft", "send", "flags"]},
                                                  "other": {"provider": "gmail", "address": "other@example.com", "mailbox_email": "other@example.com", "token_env": "OTHER_TOKEN", "grants": ["read"]}}}))
    fake = FakeProvider()
    service = Mailroom(tmp_path / "state", config, provider_factory=lambda cfg: fake)
    return service, fake, config


def test_browse_continuation_bookmark_and_no_implicit_read(setup_mail, tmp_path):
    service, fake, config = setup_mail
    page = service.browse("liora", limit=2)
    assert len(page["items"]) == 2
    assert page["items"][0]["unread"] is True
    token = page["items"][0]["open_token"]
    first = service.open("liora", token, page_chars=5)
    assert first["text"] == "hello"
    assert first["coverage"] == "partially displayed"
    mark = service.bookmark("liora", first["next_cursor"], "letter")
    reopened = Mailroom(tmp_path / "state", config, provider_factory=lambda cfg: fake)
    assert reopened.bookmarks("liora")[0]["id"] == mark["id"]
    continuation = reopened.open("liora", reopened.bookmarks("liora")[0]["token"], page_chars=6)
    assert continuation["text"] == " there"
    assert fake.messages["0"]["unread"] is True
    assert len(service.browse("liora", limit=2, cursor=page["next_cursor"])["items"]) == 2
    with pytest.raises(MailError):
        service.browse("liora", query="changed", limit=2, cursor=page["next_cursor"])


def test_message_change_and_account_scope_rejected(setup_mail):
    service, fake, _ = setup_mail
    token = service.browse("liora")["items"][0]["open_token"]
    next_cursor = service.open("liora", token, page_chars=5)["next_cursor"]
    fake.messages["0"]["text"] = "different text"
    with pytest.raises(MailError, match="changed"):
        service.open("liora", next_cursor)
    with pytest.raises(MailError, match="another account"):
        service.open("other", token)


def test_flags_and_grants(setup_mail):
    service, fake, _ = setup_mail
    token = service.browse("liora")["items"][0]["open_token"]
    service.flag("liora", token, False)
    assert fake.messages["0"]["unread"] is False
    with pytest.raises(MailError, match="does not grant"):
        service.flag("other", token, True)


def test_draft_revision_and_single_send(setup_mail):
    service, fake, _ = setup_mail
    draft = service.draft("liora", "friend@example.com", "Hi", "Hello")
    edited = service.edit_draft("liora", draft["id"], draft["revision"], "friend@example.com", "Hi", "Changed")
    with pytest.raises(MailError):
        service.send("liora", draft["id"], draft["revision"])
    result = service.send("liora", draft["id"], edited["revision"])
    assert result["receipt"]["status"] == "accepted_by_provider"
    with pytest.raises(MailError):
        service.send("liora", draft["id"], edited["revision"])
    assert len(fake.sent) == 1


def test_ambiguous_send_is_not_retried(setup_mail):
    service, fake, _ = setup_mail
    draft = service.draft("liora", "friend@example.com", "Hi", "Hello")
    fake.fail = True
    with pytest.raises(MailError, match="unknown"):
        service.send("liora", draft["id"], draft["revision"])
    assert service.inspect_draft("liora", draft["id"])["status"] == "unknown"
    with pytest.raises(MailError):
        service.send("liora", draft["id"], draft["revision"])
    assert len(fake.sent) == 1


def test_config_change_invalidates_navigation_and_draft(setup_mail):
    service, _, config = setup_mail
    token = service.browse("liora")["items"][0]["open_token"]
    draft = service.draft("liora", "friend@example.com", "Hi", "Hello")
    data = json.loads(config.read_text())
    data["accounts"]["liora"]["address"] = "different@example.com"
    config.write_text(json.dumps(data))
    with pytest.raises(MailError, match="configuration changed"):
        service.open("liora", token)
    with pytest.raises(MailError, match="configuration changed"):
        service.send("liora", draft["id"], draft["revision"])


def test_message_headers_and_body():
    raw = compose({"from": "one@example.com", "to": "two@example.com", "subject": "Hi", "text": "hello",
                   "in_reply_to": "<parent@example.com>", "references": "<parent@example.com>", "message_id": "<child@example.com>"})
    message = parse_message(raw)
    assert message["in_reply_to"] == "<parent@example.com>"
    assert message["message_id"] == "<child@example.com>"
    assert message["text"].strip() == "hello"


def test_mcp_tools_wire_browse_read_draft_and_permissions(tmp_path, monkeypatch):
    from mcp import Client
    from vestigia_mcp.config import Settings
    from vestigia_mcp.server import create_server
    import vestigia_mcp.mail.service as service_module
    config = tmp_path / "mail.json"
    config.write_text(json.dumps({"accounts": {"test": {"provider": "gmail", "address": "resident@example.com", "mailbox_email": "resident@example.com", "token_env": "TEST_TOKEN", "grants": ["read", "draft"]}}}))
    fake = FakeProvider()
    monkeypatch.setattr(service_module, "Gmail", lambda config: fake)
    server = create_server(Settings(live_archive_root=None, snapshot_archive_root=None,
                                    state_dir=tmp_path / "state", deployment_id="test", mail_config_file=config))

    async def exercise():
        async with Client(server) as client:
            listed = await client.list_tools()
            assert {"mail.accounts", "mail.folders", "mail.browse", "mail.read", "mail.draft", "mail.send"}.issubset({tool.name for tool in listed.tools})
            browse = await client.call_tool("mail.browse", {"account": "test", "limit": 1})
            assert not browse.is_error
            token = browse.structured_content["items"][0]["open_token"]
            read = await client.call_tool("mail.read", {"account": "test", "token": token, "page_chars": 5})
            assert read.structured_content["text"] == "hello"
            draft = await client.call_tool("mail.draft", {"account": "test", "to": "friend@example.com", "subject": "Hi", "text": "Hello"})
            send = await client.call_tool("mail.send", {"account": "test", "draft_id": draft.structured_content["id"], "revision": draft.structured_content["revision"]})
            assert send.is_error
            assert fake.sent == []
    asyncio.run(exercise())


def test_two_service_instances_submit_only_once(setup_mail, tmp_path):
    service, fake, config = setup_mail
    second = Mailroom(tmp_path / "state", config, provider_factory=lambda cfg: fake)
    draft = service.draft("liora", "friend@example.com", "Hi", "Hello")
    service.send("liora", draft["id"], draft["revision"])
    with pytest.raises(MailError, match="already attempted"):
        second.send("liora", draft["id"], draft["revision"])
    assert len(fake.sent) == 1


def test_racing_submissions_only_one_transport_call(setup_mail, tmp_path):
    service, fake, config = setup_mail
    second = Mailroom(tmp_path / "state", config, provider_factory=lambda cfg: fake)
    draft = service.draft("liora", "friend@example.com", "Hi", "Hello")
    def submit(room):
        try:
            return room.send("liora", draft["id"], draft["revision"])["receipt"]["status"]
        except MailError:
            return "rejected"
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(submit, (service, second)))
    assert sorted(results) == ["accepted_by_provider", "rejected"]
    assert len(fake.sent) == 1


def test_malformed_grants_do_not_enable_sending(setup_mail):
    service, fake, config = setup_mail
    values = json.loads(config.read_text())
    values["accounts"]["liora"]["grants"] = "read,draft,send"
    config.write_text(json.dumps(values))
    with pytest.raises(MailError, match="grants must be a list"):
        service.account("liora", "send")
