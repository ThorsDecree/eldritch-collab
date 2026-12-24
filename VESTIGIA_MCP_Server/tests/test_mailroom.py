import json
import asyncio
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from vestigia_mcp.mail.providers import MailError, parse_message, compose, addresses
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

    def find_sent_by_message_id(self, message_id):
        match = next((item for item in self.sent if item.get("message_id") == message_id), None)
        return {"supported": True, "observed": match is not None,
                "provider_message_id": "accepted" if match else None}


@pytest.fixture
def setup_mail(tmp_path):
    config = tmp_path / "accounts.json"
    config.write_text(json.dumps({"accounts": {
        "liora": {"provider": "gmail", "address": "resident@example.com", "mailbox_email": "resident@example.com", "token_env": "MAIL_TOKEN",
                  "owner_resident_id": "liora-gutterstar",
                  "resident_grants": {"liora-gutterstar": ["read", "draft", "send", "flags"]}},
        "other": {"provider": "gmail", "address": "other@example.com", "mailbox_email": "other@example.com", "token_env": "OTHER_TOKEN",
                  "owner_resident_id": "bob",
                  "resident_grants": {"bob": ["read"]}},
    }}))
    fake = FakeProvider()
    service = Mailroom(tmp_path / "state", config, principal_id="liora-gutterstar", provider_factory=lambda cfg: fake)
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
    reopened = Mailroom(tmp_path / "state", config, principal_id="liora-gutterstar", provider_factory=lambda cfg: fake)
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
    with pytest.raises(MailError, match="unavailable"):
        service.open("other", token)


def test_flags_and_grants(setup_mail):
    service, fake, _ = setup_mail
    token = service.browse("liora")["items"][0]["open_token"]
    service.flag("liora", token, False)
    assert fake.messages["0"]["unread"] is False
    with pytest.raises(MailError, match="unavailable"):
        service.flag("other", token, True)


def test_draft_revision_and_single_send(setup_mail):
    service, fake, _ = setup_mail
    draft = service.draft("liora", "friend@example.com", "Hi", "Hello")
    original_authorization = service.authorize_send("liora", draft["id"], draft["revision"])
    edited = service.edit_draft("liora", draft["id"], draft["revision"], "friend@example.com", "Hi", "Changed")
    with pytest.raises(MailError):
        service.send("liora", draft["id"], draft["revision"], original_authorization["id"])
    assert service.authorizations("liora", draft["id"])[0]["status"] == "invalidated"
    authorization = service.authorize_send("liora", draft["id"], edited["revision"])
    result = service.send("liora", draft["id"], edited["revision"], authorization["id"])
    assert result["receipt"]["status"] == "accepted_by_provider"
    with pytest.raises(MailError):
        service.send("liora", draft["id"], edited["revision"], authorization["id"])
    assert len(fake.sent) == 1


def test_ambiguous_send_is_not_retried(setup_mail):
    service, fake, _ = setup_mail
    draft = service.draft("liora", "friend@example.com", "Hi", "Hello")
    authorization = service.authorize_send("liora", draft["id"], draft["revision"])
    fake.fail = True
    with pytest.raises(MailError, match="unknown"):
        service.send("liora", draft["id"], draft["revision"], authorization["id"])
    assert service.inspect_draft("liora", draft["id"])["status"] == "unknown"
    with pytest.raises(MailError):
        service.send("liora", draft["id"], draft["revision"], authorization["id"])
    assert len(fake.sent) == 1


def test_reconciliation_records_sent_observation_without_claiming_delivery(setup_mail):
    service, fake, _ = setup_mail
    draft = service.draft("liora", "friend@example.com", "Hi", "Hello")
    authorization = service.authorize_send("liora", draft["id"], draft["revision"])
    fake.fail = True
    with pytest.raises(MailError, match="unknown"):
        service.send("liora", draft["id"], draft["revision"], authorization["id"])

    observed = service.reconcile("liora", draft["id"])
    assert observed["outcome"] == "observed_in_sent"
    assert observed["recipient_delivery"] == "not_verified"
    assert service.inspect_draft("liora", draft["id"])["status"] == "observed_in_sent"
    assert len(fake.sent) == 1

    fake.sent.clear()
    absent = service.reconcile("liora", draft["id"])
    assert absent["outcome"] == "not_observed"
    assert len(absent["history"]) == 2
    assert len(fake.sent) == 0


def test_reconciliation_accepts_legacy_sent_status(setup_mail):
    service, _, _ = setup_mail
    draft = service.draft("liora", "friend@example.com", "Hi", "Hello")
    authorization = service.authorize_send("liora", draft["id"], draft["revision"])
    service.send("liora", draft["id"], draft["revision"], authorization["id"])
    with service.lock, service.db:
        service.db.execute("UPDATE drafts SET status='sent' WHERE id=?", (draft["id"],))

    result = service.reconcile("liora", draft["id"])

    assert result["outcome"] == "observed_in_sent"


def test_draft_only_policy_has_no_send_authorization(setup_mail):
    service, _, config = setup_mail
    values = json.loads(config.read_text())
    values["accounts"]["liora"]["resident_send_policies"] = {
        "liora-gutterstar": {"mode": "draft_only"},
    }
    config.write_text(json.dumps(values))
    draft = service.draft("liora", "friend@example.com", "Hi", "Hello")

    assert service.authorization_policy("liora")["mode"] == "draft_only"
    with pytest.raises(MailError, match="drafts only"):
        service.authorize_send("liora", draft["id"], draft["revision"])


def test_scoped_standing_grant_is_one_use_bounded_rate_limited_and_revocable(setup_mail):
    service, fake, config = setup_mail
    values = json.loads(config.read_text())
    values["accounts"]["liora"]["resident_send_policies"] = {
        "liora-gutterstar": {"mode": "scoped_standing", "standing_grant": {
            "expires_at": "2099-01-01T00:00:00Z",
            "allowed_recipients": ["friend@example.com"],
            "allowed_domains": ["example.org"],
            "max_sends": 1,
            "window_seconds": 3600,
        }},
    }
    config.write_text(json.dumps(values))
    policy = service.authorization_policy("liora")
    assert policy["mode"] == "scoped_standing"
    assert policy["standing_grant"]["revoked"] is False

    first = service.draft("liora", "friend@example.com", "Hi", "Hello")
    authorization = service.authorize_send("liora", first["id"], first["revision"])
    assert authorization["scope"] == "standing_once"
    service.send("liora", first["id"], first["revision"], authorization["id"])

    outside = service.draft("liora", "stranger@example.net", "Hi", "Hello")
    with pytest.raises(MailError, match="outside the scoped standing grant"):
        service.authorize_send("liora", outside["id"], outside["revision"])
    limited = service.draft("liora", "friend@example.com", "Again", "Hello")
    with pytest.raises(MailError, match="rate limit"):
        service.authorize_send("liora", limited["id"], limited["revision"])
    assert len(fake.sent) == 1


def test_revoked_standing_authorization_cannot_send(setup_mail):
    service, fake, config = setup_mail
    values = json.loads(config.read_text())
    values["accounts"]["liora"]["resident_send_policies"] = {
        "liora-gutterstar": {"mode": "scoped_standing", "standing_grant": {
            "expires_at": "2099-01-01T00:00:00Z",
            "allowed_recipients": ["friend@example.com"],
            "max_sends": 5,
            "window_seconds": 3600,
        }},
    }
    config.write_text(json.dumps(values))
    draft = service.draft("liora", "friend@example.com", "Hi", "Hello")
    authorization = service.authorize_send("liora", draft["id"], draft["revision"])
    revoked = service.revoke_standing_grant("liora")

    assert revoked["status"] == "revoked"
    assert service.authorization_policy("liora")["standing_grant"]["revoked"] is True
    with pytest.raises(MailError, match="revoked"):
        service.send("liora", draft["id"], draft["revision"], authorization["id"])
    assert fake.sent == []


def test_external_approval_is_separate_and_binds_exact_draft(setup_mail):
    service, fake, config = setup_mail
    values = json.loads(config.read_text())
    values["accounts"]["liora"]["resident_grants"]["palim"] = ["approve"]
    values["accounts"]["liora"]["resident_send_policies"] = {
        "liora-gutterstar": {"mode": "external_approval", "approver_principal_ids": ["palim"]},
    }
    config.write_text(json.dumps(values))
    approver = service.bind_principal("palim")
    draft = service.draft("liora", "friend@example.com", "Hi", "Hello")

    pending = service.authorize_send("liora", draft["id"], draft["revision"])
    assert pending["status"] == "pending_approval"
    queue = approver.approval_queue("liora")
    assert [item["id"] for item in queue] == [pending["id"]]
    review = approver.review_authorization("liora", pending["id"])
    assert review["draft"]["text"] == "Hello"
    assert review["envelope_sha256"] == pending["envelope_sha256"]
    approved = approver.approve_authorization("liora", pending["id"])
    assert approved["approved_by"] == "palim"
    service.send("liora", draft["id"], draft["revision"], pending["id"])
    assert service.authorizations("liora", draft["id"])[0]["approved_by"] == "palim"
    assert len(fake.sent) == 1

    rejected_draft = service.draft("liora", "friend@example.com", "No", "Do not send")
    rejected = service.authorize_send("liora", rejected_draft["id"], rejected_draft["revision"])
    assert approver.reject_authorization("liora", rejected["id"])["status"] == "rejected"
    with pytest.raises(MailError, match="rejected"):
        service.send("liora", rejected_draft["id"], rejected_draft["revision"], rejected["id"])
    assert len(fake.sent) == 1


def test_external_approval_requires_owner_send_grant_before_queueing(setup_mail):
    service, _, config = setup_mail
    values = json.loads(config.read_text())
    values["accounts"]["liora"]["resident_grants"]["liora-gutterstar"] = ["read", "draft"]
    values["accounts"]["liora"]["resident_grants"]["palim"] = ["approve"]
    values["accounts"]["liora"]["resident_send_policies"] = {
        "liora-gutterstar": {"mode": "external_approval", "approver_principal_ids": ["palim"]},
    }
    config.write_text(json.dumps(values))
    approver = service.bind_principal("palim")
    draft = service.draft("liora", "friend@example.com", "Hi", "Hello")

    with pytest.raises(MailError, match="Account unavailable"):
        service.authorize_send("liora", draft["id"], draft["revision"])
    assert approver.approval_queue("liora") == []


def test_config_change_invalidates_navigation_and_draft(setup_mail):
    service, _, config = setup_mail
    token = service.browse("liora")["items"][0]["open_token"]
    draft = service.draft("liora", "friend@example.com", "Hi", "Hello")
    authorization = service.authorize_send("liora", draft["id"], draft["revision"])
    data = json.loads(config.read_text())
    data["accounts"]["liora"]["address"] = "different@example.com"
    config.write_text(json.dumps(data))
    with pytest.raises(MailError, match="configuration changed"):
        service.open("liora", token)
    with pytest.raises(MailError, match="configuration changed"):
        service.send("liora", draft["id"], draft["revision"], authorization["id"])


def test_shared_mailbox_grants_and_local_state_are_resident_scoped(setup_mail, tmp_path):
    service, fake, config = setup_mail
    values = json.loads(config.read_text())
    values["accounts"]["liora"]["resident_grants"]["palim"] = ["read", "draft"]
    config.write_text(json.dumps(values))

    token = service.browse("liora")["items"][0]["open_token"]
    bookmark = service.bookmark("liora", token, "Liora's return point")
    liora_draft = service.draft("liora", "friend@example.com", "Private draft", "Liora's text")
    palim = service.bind_principal("palim")

    assert service.principal_id == "liora-gutterstar"
    assert palim.principal_id == "palim"
    assert [item["id"] for item in palim.accounts()] == ["liora"]
    assert palim.bookmarks("liora") == []
    assert palim.drafts("liora") == []
    assert service.bookmarks("liora")[0]["id"] == bookmark["id"]
    with pytest.raises(MailError, match="another resident"):
        palim.open("liora", token)
    with pytest.raises(MailError, match="Draft unavailable"):
        palim.inspect_draft("liora", liora_draft["id"])
    with pytest.raises(MailError, match="stale or submission was already attempted"):
        palim.edit_draft("liora", liora_draft["id"], liora_draft["revision"],
                         "friend@example.com", "Changed", "Palim cannot rewrite this")

    palim_draft = palim.draft("liora", "friend@example.com", "Palim's draft", "Palim's text")
    assert [item["id"] for item in service.drafts("liora")] == [liora_draft["id"]]
    assert [item["id"] for item in palim.drafts("liora")] == [palim_draft["id"]]
    with pytest.raises(MailError, match="Draft unavailable"):
        service.inspect_draft("liora", palim_draft["id"])
    with pytest.raises(MailError, match="Account unavailable"):
        palim.send("liora", palim_draft["id"], palim_draft["revision"], "missing")
    assert fake.sent == []


def test_unauthorized_mailbox_is_denied_before_provider_lookup(setup_mail, monkeypatch):
    service, _, _ = setup_mail

    def should_not_contact_provider(_config):
        pytest.fail("Unauthorized mailbox reached its provider")

    monkeypatch.setattr(service, "provider_factory", should_not_contact_provider)
    with pytest.raises(MailError, match="Account unavailable"):
        service.folders("other")


def test_message_headers_and_body():
    raw = compose({"from": "one@example.com", "to": "two@example.com", "bcc": "hidden@example.com", "subject": "Hi", "text": "hello",
                   "in_reply_to": "<parent@example.com>", "references": "<parent@example.com>", "message_id": "<child@example.com>"})
    message = parse_message(raw)
    assert message["in_reply_to"] == "<parent@example.com>"
    assert message["message_id"] == "<child@example.com>"
    assert message["bcc"] == "hidden@example.com"
    assert message["text"].strip() == "hello"
    assert addresses({"to": "two@example.com", "cc": "", "bcc": ""}) == ["two@example.com"]
    assert addresses({"to": "two@example.com", "cc": "copy@example.com", "bcc": "hidden@example.com"}) == [
        "two@example.com", "copy@example.com", "hidden@example.com"
    ]


def test_mcp_tools_wire_browse_read_draft_and_permissions(tmp_path, monkeypatch):
    from mcp import Client
    from vestigia_mcp.config import Settings
    from vestigia_mcp.server import create_server
    import vestigia_mcp.mail.service as service_module
    config = tmp_path / "mail.json"
    config.write_text(json.dumps({"accounts": {"test": {
        "provider": "gmail", "address": "resident@example.com", "mailbox_email": "resident@example.com", "token_env": "TEST_TOKEN",
        "owner_resident_id": "liora-gutterstar",
        "resident_grants": {"liora-gutterstar": ["read", "draft"]},
    }}}))
    fake = FakeProvider()
    monkeypatch.setattr(service_module, "Gmail", lambda config: fake)
    server = create_server(Settings(live_archive_root=None, snapshot_archive_root=None,
                                    state_dir=tmp_path / "state", deployment_id="test", mail_config_file=config,
                                    mail_principal_id="liora-gutterstar"))

    async def exercise():
        async with Client(server) as client:
            listed = await client.list_tools()
            assert {"mail.accounts", "mail.folders", "mail.browse", "mail.read", "mail.draft", "mail.authorize", "mail.authorizations", "mail.authorization_revoke", "mail.authorization_policy", "mail.standing_grant_revoke", "mail.approval_queue", "mail.authorization_review", "mail.authorization_approve", "mail.authorization_reject", "mail.send", "mail.reconcile"}.issubset({tool.name for tool in listed.tools})
            browse_contract = next(tool.model_dump(by_alias=True, exclude_none=True)
                                   for tool in listed.tools if tool.name == "mail.browse")
            assert "principal_id" not in browse_contract["inputSchema"]["properties"]
            assert "resident_id" not in browse_contract["inputSchema"]["properties"]
            accounts = await client.call_tool("mail.accounts", {})
            assert accounts.structured_content["principal_id"] == "liora-gutterstar"
            browse = await client.call_tool("mail.browse", {"account": "test", "limit": 1})
            assert not browse.is_error
            token = browse.structured_content["items"][0]["open_token"]
            read = await client.call_tool("mail.read", {"account": "test", "token": token, "page_chars": 5})
            assert read.structured_content["text"] == "hello"
            draft = await client.call_tool("mail.draft", {"account": "test", "to": "friend@example.com", "subject": "Hi", "text": "Hello"})
            send = await client.call_tool("mail.send", {"account": "test", "draft_id": draft.structured_content["id"], "revision": draft.structured_content["revision"], "authorization_id": "missing"})
            assert send.is_error
            assert fake.sent == []
    asyncio.run(exercise())


def test_mailroom_server_requires_deployment_bound_principal(tmp_path):
    from vestigia_mcp.config import Settings
    from vestigia_mcp.server import create_server

    with pytest.raises(ValueError, match="MAIL_PRINCIPAL_ID is required"):
        create_server(Settings(live_archive_root=None, snapshot_archive_root=None,
                              state_dir=tmp_path / "state", deployment_id="unbound",
                              mail_config_file=tmp_path / "mail.json"))


def test_two_service_instances_submit_only_once(setup_mail, tmp_path):
    service, fake, config = setup_mail
    second = Mailroom(tmp_path / "state", config, principal_id="liora-gutterstar", provider_factory=lambda cfg: fake)
    draft = service.draft("liora", "friend@example.com", "Hi", "Hello")
    authorization = service.authorize_send("liora", draft["id"], draft["revision"])
    service.send("liora", draft["id"], draft["revision"], authorization["id"])
    with pytest.raises(MailError, match="already attempted"):
        second.send("liora", draft["id"], draft["revision"], authorization["id"])
    assert len(fake.sent) == 1


def test_racing_submissions_only_one_transport_call(setup_mail, tmp_path):
    service, fake, config = setup_mail
    second = Mailroom(tmp_path / "state", config, principal_id="liora-gutterstar", provider_factory=lambda cfg: fake)
    draft = service.draft("liora", "friend@example.com", "Hi", "Hello")
    authorization = service.authorize_send("liora", draft["id"], draft["revision"])
    def submit(room):
        try:
            return room.send("liora", draft["id"], draft["revision"], authorization["id"])["receipt"]["status"]
        except MailError:
            return "rejected"
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(submit, (service, second)))
    assert sorted(results) == ["accepted_by_provider", "rejected"]
    assert len(fake.sent) == 1


def test_malformed_grants_do_not_enable_sending(setup_mail):
    service, fake, config = setup_mail
    values = json.loads(config.read_text())
    values["accounts"]["liora"]["resident_grants"]["liora-gutterstar"] = "read,draft,send"
    config.write_text(json.dumps(values))
    with pytest.raises(MailError, match="unavailable"):
        service.account("liora", "send")
