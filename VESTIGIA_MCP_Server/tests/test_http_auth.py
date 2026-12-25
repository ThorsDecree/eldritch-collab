from __future__ import annotations

import asyncio
import base64
import json
import time
from pathlib import Path
from urllib.parse import parse_qs, quote_plus

import pytest
from mcp import Client
from mcp.server.auth.middleware.auth_context import AuthContextMiddleware, get_access_token
from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser
from mcp.server.auth.provider import AccessToken

from vestigia_mcp.http_auth import (
    OAuthIntrospectionVerifier,
    _NoRedirectHandler,
    load_http_auth_config,
    principal_from_access_token,
)


ISSUER = "https://identity.example.test/tenant"
RESOURCE = "https://mail.example.test/mcp"
SUBJECTS = [
    {"subject": "opaque-liora", "principal_id": "liora-gutterstar", "capabilities": ["mail.*"]},
    {"subject": "opaque-palim", "principal_id": "palim", "capabilities": ["mail.read", "mail.draft"]},
]


def make_config(tmp_path: Path, monkeypatch, *, principals=None) -> Path:
    monkeypatch.setenv("VESTIGIA_MCP_AUTH_TEST_SECRET", "never-log-this")
    path = tmp_path / "http-auth.json"
    path.write_text(json.dumps({
        "schema_version": "vestigia.mcp.http_auth.v0.1",
        "issuer_url": ISSUER,
        "resource_server_url": RESOURCE,
        "introspection_url": f"{ISSUER}/introspect",
        "introspection_client_id": "vestigia-mcp",
        "introspection_client_secret_env": "VESTIGIA_MCP_AUTH_TEST_SECRET",
        "required_scopes": ["vestigia:mcp"],
        "principals": SUBJECTS if principals is None else principals,
        "allowed_hosts": ["mail.example.test", "127.0.0.1:8000"],
        "allowed_origins": ["https://chatgpt.com"],
    }), encoding="utf-8")
    return path


class FixtureVerifier(OAuthIntrospectionVerifier):
    def __init__(self, config, responses):
        super().__init__(config)
        self.responses = responses

    def _introspect(self, token: str):
        return self.responses.get(token, {"active": False})


def response(subject="opaque-liora", **overrides):
    return {
        "active": True,
        "iss": ISSUER,
        "aud": ["other-resource", RESOURCE],
        "sub": subject,
        "client_id": "chatgpt-client",
        "scope": "vestigia:mcp",
        "exp": int(time.time()) + 120,
        **overrides,
    }


def test_introspection_maps_external_subject_to_scoped_resident(tmp_path, monkeypatch):
    config = load_http_auth_config(make_config(tmp_path, monkeypatch))
    verifier = FixtureVerifier(config, {"bearer-liora": response()})

    token = asyncio.run(verifier.verify_token("bearer-liora"))

    assert token is not None
    assert token.subject == "opaque-liora"
    principal = principal_from_access_token(token)
    assert principal is not None
    assert principal.principal_id == "liora-gutterstar"
    assert principal.allows("mail.read")
    assert principal.allows("mail.send")
    assert not principal.allows("archive.read_text")
    assert "auth.identity" in principal.capabilities
    assert config.client_secret not in repr(config)


@pytest.mark.parametrize("overrides", [
    {"active": False},
    {"iss": "https://attacker.example.test"},
    {"aud": "https://other.example.test/mcp"},
    {"scope": "profile email"},
    {"sub": "unmapped-subject"},
    {"exp": int(time.time()) - 1},
])
def test_introspection_rejects_inactive_or_mismatched_tokens(tmp_path, monkeypatch, overrides):
    config = load_http_auth_config(make_config(tmp_path, monkeypatch))
    verifier = FixtureVerifier(config, {"bad-token": response(**overrides)})

    assert asyncio.run(verifier.verify_token("bad-token")) is None


def test_missing_introspection_secret_fails_closed(tmp_path, monkeypatch):
    path = make_config(tmp_path, monkeypatch)
    monkeypatch.delenv("VESTIGIA_MCP_AUTH_TEST_SECRET")

    with pytest.raises(ValueError, match="secret is not set"):
        load_http_auth_config(path)


def test_empty_principal_map_fails_closed(tmp_path, monkeypatch):
    with pytest.raises(ValueError, match="at least one principal mapping"):
        load_http_auth_config(make_config(tmp_path, monkeypatch, principals=[]))


def test_http_auth_transport_has_strict_host_and_origin_checks(tmp_path, monkeypatch):
    config = load_http_auth_config(make_config(tmp_path, monkeypatch))

    security = config.transport_security()

    assert security.enable_dns_rebinding_protection is True
    assert security.allowed_hosts == ["mail.example.test", "127.0.0.1:8000"]
    assert security.allowed_origins == ["https://chatgpt.com"]


def test_introspection_authenticates_and_does_not_forward_credentials_on_redirect(tmp_path, monkeypatch):
    path = make_config(tmp_path, monkeypatch)
    monkeypatch.setenv("VESTIGIA_MCP_AUTH_TEST_SECRET", "secret with:delimiter")
    config = load_http_auth_config(path)
    captured = {}

    class Response:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def read(self, _limit):
            return b'{"active":false}'

    class Opener:
        def open(self, request, timeout):
            captured["request"] = request
            captured["timeout"] = timeout
            return Response()

    monkeypatch.setattr(
        "vestigia_mcp.http_auth.build_opener",
        lambda handler: (captured.update(handler=handler) or Opener()),
    )
    result = OAuthIntrospectionVerifier(config)._introspect("opaque token")

    request = captured["request"]
    encoded_credentials = base64.b64decode(request.get_header("Authorization")[6:]).decode()
    assert encoded_credentials == (
        f"{quote_plus('vestigia-mcp', safe='~')}:{quote_plus('secret with:delimiter', safe='~')}"
    )
    assert parse_qs(request.data.decode()) == {"token": ["opaque token"], "token_type_hint": ["access_token"]}
    assert captured["handler"] is _NoRedirectHandler
    assert _NoRedirectHandler().redirect_request(None, None, 302, "Found", {}, "https://attacker.invalid") is None
    assert result == {"active": False}


def test_auth_enabled_server_requires_request_identity_and_exposes_no_switch_argument(tmp_path, monkeypatch):
    from vestigia_mcp.config import Settings
    from vestigia_mcp.server import create_server

    auth_path = make_config(tmp_path, monkeypatch)
    mail_path = tmp_path / "mail.json"
    mail_path.write_text('{"accounts":{}}', encoding="utf-8")
    server = create_server(Settings(
        live_archive_root=None,
        snapshot_archive_root=None,
        state_dir=tmp_path / "state",
        deployment_id="http-auth-test",
        mail_config_file=mail_path,
        http_auth_config_file=auth_path,
    ))

    async def exercise():
        async with Client(server) as client:
            listed = await client.list_tools()
            tools = {tool.name: tool for tool in listed.tools}
            assert "auth.identity" in tools
            assert "mail.accounts" in tools
            schema = tools["mail.browse"].model_dump(by_alias=True, exclude_none=True)["inputSchema"]
            assert "principal_id" not in schema["properties"]
            assert "resident_id" not in schema["properties"]
            identity = await client.call_tool("auth.identity", {})
            assert identity.is_error

    asyncio.run(exercise())


def make_access_token(subject: str, principal_id: str, capabilities=None) -> AccessToken:
    return AccessToken(
        token=f"token-for-{subject}",
        client_id="client",
        scopes=["vestigia:mcp"],
        resource=RESOURCE,
        subject=subject,
        claims={
            "iss": ISSUER,
            "vestigia_principal_id": principal_id,
            "vestigia_capabilities": capabilities or ["auth.identity", "mail.read"],
        },
    )


def test_sdk_auth_context_keeps_concurrent_request_principals_separate():
    first = make_access_token("opaque-liora", "liora-gutterstar")
    second = make_access_token("opaque-palim", "palim")
    barrier = asyncio.Barrier(2)
    seen = {}

    async def app(scope, receive, send):
        await barrier.wait()
        await asyncio.sleep(0)
        principal = principal_from_access_token(get_access_token())
        seen[scope["request_name"]] = principal.principal_id if principal else None

    middleware = AuthContextMiddleware(app)

    async def request(name, token):
        async def receive():
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(message):
            return None

        await middleware({
            "type": "http",
            "request_name": name,
            "user": AuthenticatedUser(token),
        }, receive, send)
        return get_access_token()

    async def exercise():
        after = await asyncio.gather(request("liora", first), request("palim", second))
        assert after == [None, None]

    asyncio.run(exercise())
    assert seen == {"liora": "liora-gutterstar", "palim": "palim"}


def test_server_binds_mailroom_and_capabilities_to_the_request_principal(tmp_path, monkeypatch):
    from vestigia_mcp.config import Settings
    from vestigia_mcp.server import create_server

    principals = [
        {"subject": "opaque-liora", "principal_id": "liora-gutterstar", "capabilities": ["mail.accounts", "mail.draft"]},
        {"subject": "opaque-palim", "principal_id": "palim", "capabilities": ["mail.accounts", "mail.read"]},
    ]
    auth_path = make_config(tmp_path, monkeypatch, principals=principals)
    mail_path = tmp_path / "mail.json"
    mail_path.write_text(json.dumps({"accounts": {"shared": {
        "provider": "gmail",
        "address": "resident@example.com",
        "mailbox_email": "resident@example.com",
        "token_env": "VESTIGIA_MCP_TEST_MAIL_TOKEN",
        "owner_resident_id": "liora-gutterstar",
        "resident_grants": {
            "liora-gutterstar": ["read", "draft"],
            "palim": ["read", "draft"],
        },
    }}}), encoding="utf-8")
    server = create_server(Settings(
        live_archive_root=None,
        snapshot_archive_root=None,
        state_dir=tmp_path / "state",
        deployment_id="http-principal-isolation",
        mail_config_file=mail_path,
        http_auth_config_file=auth_path,
    ))

    async def invoke(token: AccessToken, name: str, arguments: dict):
        result = {}

        async def app(_scope, _receive, _send):
            async with Client(server) as client:
                result["call"] = await client.call_tool(name, arguments)

        async def receive():
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(_message):
            return None

        await AuthContextMiddleware(app)({
            "type": "http",
            "user": AuthenticatedUser(token),
        }, receive, send)
        return result["call"]

    async def exercise():
        liora_token = make_access_token(
            "opaque-liora", "liora-gutterstar", ["auth.identity", "mail.accounts", "mail.draft"]
        )
        palim_token = make_access_token(
            "opaque-palim", "palim", ["auth.identity", "mail.accounts", "mail.read"]
        )
        liora_accounts = await invoke(liora_token, "mail.accounts", {})
        palim_accounts = await invoke(palim_token, "mail.accounts", {})
        assert liora_accounts.structured_content["principal_id"] == "liora-gutterstar"
        assert palim_accounts.structured_content["principal_id"] == "palim"

        created = await invoke(liora_token, "mail.draft", {
            "account": "shared", "to": "friend@example.com", "subject": "Hi", "text": "Hello",
        })
        assert not created.is_error
        denied = await invoke(palim_token, "mail.draft", {
            "account": "shared", "to": "friend@example.com", "subject": "Hi", "text": "Hello",
        })
        assert denied.is_error

    asyncio.run(exercise())
