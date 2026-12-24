from __future__ import annotations

import json
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from argparse import Namespace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from vestigia_mcp.mail import admin
from vestigia_mcp.mail.credentials import CredentialVault
from vestigia_mcp.mail.providers import Gmail, MailError
from vestigia_mcp.mail.service import Mailroom


class JsonResponse:
    def __init__(self, value):
        self.data = json.dumps(value).encode()

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return None

    def read(self, size=-1):
        return self.data if size < 0 else self.data[:size]


def test_file_vault_is_explicit_private_and_round_trips(tmp_path):
    path = tmp_path / "private" / "credentials.json"
    vault = CredentialVault(path, "home-a")
    reference = vault.put("file", "liora", "g1", "password", "not-for-config")

    assert vault.get(reference) == "not-for-config"
    assert reference.startswith("file://home-a/liora/g1/password")
    if os.name != "nt":
        assert path.stat().st_mode & 0o777 == 0o600
        assert path.parent.stat().st_mode & 0o777 == 0o700
    assert "not-for-config" not in json.dumps({"credential_refs": {"password": reference}})

    vault.delete(reference)
    assert not vault.exists(reference)


@pytest.mark.skipif(os.name == "nt", reason="Windows ACLs do not use POSIX chmod permission bits")
def test_file_vault_rejects_broadened_permissions(tmp_path):
    path = tmp_path / "credentials.json"
    path.write_text(json.dumps({"file://home/a/g1/password": "secret"}))
    path.chmod(0o644)
    vault = CredentialVault(path, "home")

    with pytest.raises(MailError, match="permissions are too broad"):
        vault.get("file://home/a/g1/password")


def test_keyring_vault_namespaces_items_and_never_uses_file_fallback(tmp_path, monkeypatch):
    calls = {}

    class Keyring:
        def set_password(self, service, username, value):
            calls[(service, username)] = value

        def get_password(self, service, username):
            return calls.get((service, username))

        def delete_password(self, service, username):
            calls.pop((service, username), None)

    fake = Keyring()
    monkeypatch.setattr(CredentialVault, "_keyring_api", staticmethod(lambda: (fake, fake)))
    vault = CredentialVault(tmp_path / "must-not-exist.json", "runtime-a")
    ref = vault.put("keyring", "liora", "g2", "refresh_token", "secret-value")

    assert vault.get(ref) == "secret-value"
    assert calls == {("vestigia-mcp/mailroom/runtime-a/liora/g2", "refresh_token"): "secret-value"}
    assert not vault.file_path.exists()
    vault.delete(ref)
    assert calls == {}


def test_keyring_fails_closed_for_unknown_backend(monkeypatch):
    class InsecureBackend:
        __module__ = "keyring.backends.file"

    class Keyring:
        @staticmethod
        def get_keyring():
            return InsecureBackend()

    monkeypatch.setitem(__import__("sys").modules, "keyring", Keyring)
    with pytest.raises(MailError, match="refusing an insecure"):
        CredentialVault(Path("unused"), "test")._keyring_api()


def test_google_loopback_rejects_wrong_state_then_accepts_matching_state():
    def open_callback(redirect_uri):
        def request(state):
            url = redirect_uri + "?" + urllib.parse.urlencode({"code": "auth-code", "state": state})
            try:
                urllib.request.urlopen(url, timeout=2).read()
            except urllib.error.HTTPError:
                pass

        threading.Thread(target=request, args=("attacker-state",), daemon=True).start()
        time.sleep(0.03)
        threading.Thread(target=request, args=("expected-state",), daemon=True).start()
        return True

    code, redirect = admin._loopback_code("expected-state", 1, open_callback)
    assert code == "auth-code"
    assert redirect.startswith("http://127.0.0.1:")


def test_google_loopback_expires_without_a_valid_callback():
    with pytest.raises(MailError, match="callback expired"):
        admin._loopback_code("state", 0.03, lambda _redirect: True)


def test_google_oauth_uses_pkce_state_loopback_and_stores_only_refresh_result(monkeypatch):
    captured = {}

    def browser_open(url):
        parsed = urllib.parse.urlsplit(url)
        params = urllib.parse.parse_qs(parsed.query)
        captured.update(params=params)

        def callback():
            callback_url = params["redirect_uri"][0] + "?" + urllib.parse.urlencode({
                "code": "temporary-code", "state": params["state"][0],
            })
            urllib.request.urlopen(callback_url, timeout=2).read()

        threading.Thread(target=callback, daemon=True).start()
        return True

    def exchange(request, timeout):
        captured["form"] = urllib.parse.parse_qs(request.data.decode())
        captured["timeout"] = timeout
        return JsonResponse({"access_token": "access", "refresh_token": "refresh", "expires_in": 3600,
                             "token_type": "Bearer"})

    tokens = admin.google_oauth("client-id", "client-secret", ["openid", "email", admin._GOOGLE_READ],
                                browser_open=browser_open, token_exchange=exchange)
    params, form = captured["params"], captured["form"]
    import base64
    challenge = base64.urlsafe_b64encode(__import__("hashlib").sha256(form["code_verifier"][0].encode()).digest()).decode().rstrip("=")
    assert params["code_challenge_method"] == ["S256"]
    assert params["code_challenge"] == [challenge]
    assert params["state"] and form["code"] == ["temporary-code"]
    assert form["client_secret"] == ["client-secret"]
    assert tokens["refresh_token"] == "refresh"


def test_gmail_enrollment_writes_refs_but_does_not_grant_owner(tmp_path, monkeypatch):
    path = tmp_path / "accounts.json"
    vault = CredentialVault(tmp_path / "credentials.json", "deployment")
    args = Namespace(account="liora", email="liora@example.com", owner_resident_id="liora-gutterstar",
                     client_secrets=tmp_path / "desktop.json", provider_scopes=["read"], store="file",
                     allow_plaintext_file=True, replace=False)
    args.client_secrets.write_text(json.dumps({"installed": {"client_id": "id", "client_secret": "secret"}}))
    monkeypatch.setattr(admin, "google_oauth", lambda *_args: {"access_token": "access", "refresh_token": "refresh"})
    monkeypatch.setattr(Gmail, "request", lambda *_args: {"emailAddress": "liora@example.com"})

    admin.enroll_gmail(args, path, vault)

    stored = json.loads(path.read_text())["accounts"]["liora"]
    assert stored["owner_resident_id"] == "liora-gutterstar"
    assert stored["resident_grants"] == {}
    assert stored["credential_refs"].keys() == {"client_id", "client_secret", "refresh_token"}
    assert '"secret"' not in path.read_text()
    assert vault.get(stored["credential_refs"]["refresh_token"]) == "refresh"


def test_grant_revoke_regrant_invalidates_old_cursor_and_draft(tmp_path):
    path = tmp_path / "accounts.json"
    config = {
        "version": 1,
        "accounts": {"shared": {
            "provider": "gmail", "address": "resident@example.com", "mailbox_email": "resident@example.com",
            "token_env": "MAIL_TOKEN", "owner_resident_id": "liora-gutterstar",
            "resident_grants": {"alice": ["read", "draft", "send"]},
            "provider_permissions": ["read", "send"], "access_epoch": 1,
        }},
    }
    path.write_text(json.dumps(config))
    service = Mailroom(tmp_path / "state", path, principal_id="alice", provider_factory=lambda _cfg: _FakeMail())
    browse = service.browse("shared")
    old_cursor = browse["items"][0]["open_token"]
    draft = service.draft("shared", "friend@example.com", "hello", "body")
    authorization = service.authorize_send("shared", draft["id"], draft["revision"])
    args = Namespace(account="shared", resident_id="alice", yes=True)

    admin.revoke_account(Namespace(**vars(args), credentials=False), path, CredentialVault(tmp_path / "creds", "test"))
    admin.grant_account(Namespace(account="shared", resident_id="alice", permissions="read,draft,send", yes=True), path)

    with pytest.raises(MailError, match="configuration changed"):
        service.open("shared", old_cursor)
    with pytest.raises(MailError, match="configuration changed"):
        service.send("shared", draft["id"], draft["revision"], authorization["id"])
    with pytest.raises(MailError, match="draft route is stale"):
        service.inspect_draft("shared", draft["id"])
    assert service.drafts("shared") == []


def test_grant_change_for_another_resident_does_not_invalidate_alice_routes(tmp_path):
    path = tmp_path / "accounts.json"
    path.write_text(json.dumps({"accounts": {"shared": {
        "provider": "gmail", "address": "resident@example.com", "mailbox_email": "resident@example.com",
        "token_env": "MAIL_TOKEN", "owner_resident_id": "alice",
        "resident_grants": {"alice": ["read"]}, "access_epoch": 1,
    }}}))
    service = Mailroom(tmp_path / "state", path, principal_id="alice", provider_factory=lambda _cfg: _FakeMail())
    token = service.browse("shared")["items"][0]["open_token"]

    admin.grant_account(Namespace(account="shared", resident_id="bob", permissions="read", yes=True), path)

    assert service.open("shared", token)["text"] == "hello"


def test_grant_command_keeps_legacy_environment_accounts_supported(tmp_path):
    path = tmp_path / "accounts.json"
    path.write_text(json.dumps({"accounts": {"legacy": {
        "provider": "gmail", "address": "resident@example.com", "mailbox_email": "resident@example.com",
        "refresh_token_env": "REFRESH", "client_id_env": "CLIENT_ID", "client_secret_env": "CLIENT_SECRET",
        "owner_resident_id": "alice", "resident_grants": {},
    }}}))

    admin.grant_account(Namespace(account="legacy", resident_id="alice", permissions="read,draft,send", yes=True), path)

    stored = json.loads(path.read_text())["accounts"]["legacy"]
    assert stored["resident_grants"]["alice"] == ["draft", "read", "send"]


def test_approve_mailbox_grant_does_not_require_provider_send_scope(tmp_path):
    path = tmp_path / "accounts.json"
    path.write_text(json.dumps({"accounts": {"shared": {
        "provider": "gmail", "address": "resident@example.com", "mailbox_email": "resident@example.com",
        "token_env": "MAIL_TOKEN", "owner_resident_id": "alice", "resident_grants": {},
        "provider_permissions": ["read"],
    }}}))

    admin.grant_account(Namespace(account="shared", resident_id="palim", permissions="approve", yes=True), path)

    stored = json.loads(path.read_text())["accounts"]["shared"]
    assert stored["resident_grants"]["palim"] == ["approve"]


class _FakeMail:
    def folders(self):
        return []

    def list_page(self, *_args):
        return [{"id": "m1"}], None

    def read(self, _folder, locator):
        return {"id": locator["id"], "text": "hello", "from": "friend@example.com", "subject": "hi", "date": "today"}

    def thread_messages(self, _thread_id):
        return []

    def send(self, _draft):
        return {"message_id": "sent"}

    def set_unread(self, *_args):
        return None


def test_mailroom_reuses_default_gmail_provider_for_shared_refresh_lock(tmp_path):
    config_path = tmp_path / "accounts.json"
    config_path.write_text(json.dumps({"accounts": {"g": {
        "provider": "gmail", "address": "a@example.com", "mailbox_email": "a@example.com",
        "token_env": "MAIL_TOKEN", "owner_resident_id": "alice", "resident_grants": {"alice": ["read"]},
        "access_epoch": 1,
    }}}))
    service = Mailroom(tmp_path / "state", config_path, principal_id="alice")
    cfg = service.account("g", "read")
    first = service._provider("g", cfg)
    assert first is service._provider("g", cfg)
    config_path.write_text(json.dumps({"accounts": {"g": {**cfg, "access_epoch": 2}}}))
    assert first is not service._provider("g", service.account("g", "read"))


def test_gmail_refresh_lock_is_shared_by_concurrent_requests(monkeypatch):
    for name, value in (("CLIENT_ID", "id"), ("CLIENT_SECRET", "secret"), ("REFRESH_TOKEN", "refresh")):
        monkeypatch.setenv(name, value)
    calls = []

    def refresh(_request, timeout):
        calls.append(timeout)
        time.sleep(0.05)
        return JsonResponse({"access_token": "access", "expires_in": 3600, "token_type": "Bearer"})

    provider = Gmail({"client_id_env": "CLIENT_ID", "client_secret_env": "CLIENT_SECRET",
                      "refresh_token_env": "REFRESH_TOKEN"})
    monkeypatch.setattr("urllib.request.urlopen", refresh)
    results = []
    threads = [threading.Thread(target=lambda: results.append(provider._access_token())) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=2)

    assert results == ["access"] * 8
    assert calls == [25]


