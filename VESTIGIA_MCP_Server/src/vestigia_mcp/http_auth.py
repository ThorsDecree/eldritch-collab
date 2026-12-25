"""OAuth resource-server verification and resident mapping for Streamable HTTP."""
from __future__ import annotations

import base64
import json
import logging
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit, quote_plus
from urllib.request import HTTPRedirectHandler, Request, build_opener

import anyio
from mcp.server.auth.provider import AccessToken
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import AnyHttpUrl, ValidationError

from .policy import DEFAULT_CAPABILITIES

logger = logging.getLogger(__name__)
_PRINCIPAL_ID = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}\Z")
_MAX_TOKEN_BYTES = 16_384
_MAX_RESPONSE_BYTES = 256 * 1024


class _NoRedirectHandler(HTTPRedirectHandler):
    """Never forward bearer tokens or introspection credentials to a redirect target."""

    def redirect_request(self, request, file, code, message, headers, new_url):
        return None


@dataclass(frozen=True)
class AuthenticatedPrincipal:
    """VESTIGIA identity and server-level ceiling derived from a verified token."""

    principal_id: str
    capabilities: frozenset[str]

    def allows(self, capability: str) -> bool:
        return capability in self.capabilities


@dataclass(frozen=True)
class _SubjectBinding:
    subject: str
    principal_id: str
    capabilities: frozenset[str]


@dataclass(frozen=True)
class HttpAuthConfig:
    issuer_url: str
    resource_server_url: str
    introspection_url: str
    client_id: str
    client_secret: str = field(repr=False)
    required_scopes: tuple[str, ...]
    principals_by_subject: dict[str, _SubjectBinding] = field(repr=False)
    allowed_hosts: tuple[str, ...] = ()
    allowed_origins: tuple[str, ...] = ()
    timeout_seconds: float = 5.0

    def transport_security(self) -> TransportSecuritySettings:
        """Enable host/origin checks for an HTTP listener, including behind TLS proxy."""
        resource_host = urlsplit(self.resource_server_url).netloc
        hosts = list(self.allowed_hosts) or [resource_host]
        return TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=hosts,
            allowed_origins=list(self.allowed_origins),
            validate_host=True,
            validate_origin=True,
        )


def _url(value: object, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"HTTP auth config requires {label}")
    value = value.strip()
    try:
        parsed = urlsplit(value)
        validated = AnyHttpUrl(value)
    except (ValidationError, ValueError) as exc:
        raise ValueError(f"HTTP auth {label} must be an absolute HTTP(S) URL") from exc
    if not parsed.hostname or parsed.username is not None or parsed.password is not None or parsed.fragment or parsed.query:
        raise ValueError(f"HTTP auth {label} is not a safe URL")
    if parsed.scheme != "https" and parsed.hostname.lower() not in {"localhost", "127.0.0.1", "::1"}:
        raise ValueError(f"HTTP auth {label} must use HTTPS outside loopback")
    # Preserve the operator's spelling for exact issuer checks; SDK URL comparison
    # separately normalizes resource URLs.
    del validated
    return value


def _string_list(value: object, label: str, *, allow_empty: bool = False) -> tuple[str, ...]:
    if not isinstance(value, list) or any(not isinstance(item, str) or not item.strip() for item in value):
        raise ValueError(f"HTTP auth {label} must be a list of nonblank strings")
    items = tuple(item.strip() for item in value)
    if not items and not allow_empty:
        raise ValueError(f"HTTP auth {label} must not be empty")
    return items


def load_http_auth_config(path: Path) -> HttpAuthConfig:
    """Read the public OAuth wiring and resident map; secrets stay in the environment."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError("Unable to read MCP HTTP auth configuration") from exc
    if not isinstance(raw, dict) or raw.get("schema_version") != "vestigia.mcp.http_auth.v0.1":
        raise ValueError("MCP HTTP auth config has an unsupported schema")

    issuer_url = _url(raw.get("issuer_url"), "issuer_url")
    resource_url = _url(raw.get("resource_server_url"), "resource_server_url")
    introspection_url = _url(raw.get("introspection_url"), "introspection_url")
    client_id = raw.get("introspection_client_id")
    secret_env = raw.get("introspection_client_secret_env")
    if not isinstance(client_id, str) or not client_id.strip():
        raise ValueError("MCP HTTP auth config requires introspection_client_id")
    if not isinstance(secret_env, str) or not secret_env.startswith("VESTIGIA_MCP_"):
        raise ValueError("MCP HTTP auth config requires a VESTIGIA_MCP_ introspection secret variable")
    secret = os.environ.get(secret_env, "")
    if not secret:
        raise ValueError(f"MCP HTTP auth introspection secret is not set: {secret_env}")

    scopes = _string_list(raw.get("required_scopes", ["vestigia:mcp"]), "required_scopes")
    known_capabilities = {capability.name for capability in DEFAULT_CAPABILITIES}
    bindings: dict[str, _SubjectBinding] = {}
    principal_entries = raw.get("principals")
    if not isinstance(principal_entries, list) or not principal_entries:
        raise ValueError("MCP HTTP auth config requires at least one principal mapping")
    for item in principal_entries:
        if not isinstance(item, dict):
            raise ValueError("MCP HTTP auth principal entries must be objects")
        subject = item.get("subject")
        principal_id = item.get("principal_id")
        if not isinstance(subject, str) or not subject or len(subject) > 512 or any(ch in subject for ch in "\r\n"):
            raise ValueError("MCP HTTP auth subjects must be bounded nonblank strings")
        if not isinstance(principal_id, str) or not _PRINCIPAL_ID.fullmatch(principal_id):
            raise ValueError("MCP HTTP auth principal_id must be a stable lowercase ID")
        raw_capabilities = _string_list(item.get("capabilities", []), "principal capabilities", allow_empty=True)
        expanded: set[str] = {"auth.identity"}
        for requested in raw_capabilities:
            if requested.endswith(".*"):
                prefix = requested[:-1]
                matches = {name for name in known_capabilities if name.startswith(prefix)}
                if not matches:
                    raise ValueError(f"Unknown MCP capability group: {requested}")
                expanded.update(matches)
            elif requested in known_capabilities:
                expanded.add(requested)
            else:
                raise ValueError(f"Unknown MCP capability: {requested}")
        if subject in bindings:
            raise ValueError("MCP HTTP auth subject mappings must be unique")
        bindings[subject] = _SubjectBinding(subject, principal_id, frozenset(expanded))

    allowed_hosts = _string_list(raw.get("allowed_hosts", []), "allowed_hosts", allow_empty=True)
    allowed_origins = _string_list(raw.get("allowed_origins", []), "allowed_origins", allow_empty=True)
    for origin in allowed_origins:
        parsed = urlsplit(origin)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc or parsed.path not in ("", "/") or parsed.query or parsed.fragment:
            raise ValueError("HTTP auth allowed_origins entries must be HTTP(S) origins")
    timeout = raw.get("timeout_seconds", 5)
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 0.1 <= timeout <= 30:
        raise ValueError("HTTP auth timeout_seconds must be between 0.1 and 30")
    return HttpAuthConfig(
        issuer_url=issuer_url,
        resource_server_url=resource_url,
        introspection_url=introspection_url,
        client_id=client_id.strip(),
        client_secret=secret,
        required_scopes=scopes,
        principals_by_subject=bindings,
        allowed_hosts=allowed_hosts,
        allowed_origins=allowed_origins,
        timeout_seconds=float(timeout),
    )


def principal_from_access_token(token: AccessToken | None) -> AuthenticatedPrincipal | None:
    """Resolve only claims minted by the configured verifier, never request arguments."""
    if token is None or not isinstance(token.claims, dict):
        return None
    principal_id = token.claims.get("vestigia_principal_id")
    capabilities = token.claims.get("vestigia_capabilities")
    if not isinstance(principal_id, str) or not _PRINCIPAL_ID.fullmatch(principal_id):
        return None
    if not isinstance(capabilities, list) or any(not isinstance(item, str) for item in capabilities):
        return None
    return AuthenticatedPrincipal(principal_id, frozenset(capabilities))


def _resource_matches(audience: object, resource: str) -> bool:
    values = audience if isinstance(audience, list) else [audience]
    for value in values:
        if not isinstance(value, str):
            continue
        try:
            candidate = str(AnyHttpUrl(value)).removesuffix("/")
            expected = str(AnyHttpUrl(resource)).removesuffix("/")
        except ValidationError:
            continue
        if candidate == expected:
            return True
    return False


class OAuthIntrospectionVerifier:
    """RFC 7662 verifier for an operator-selected OAuth/OIDC identity provider."""

    def __init__(self, config: HttpAuthConfig):
        self.config = config

    async def verify_token(self, token: str) -> AccessToken | None:
        if not isinstance(token, str) or not token or len(token.encode("utf-8")) > _MAX_TOKEN_BYTES:
            return None
        payload = await anyio.to_thread.run_sync(self._introspect, token)
        if not isinstance(payload, dict) or payload.get("active") is not True:
            return None
        response_issuer = payload.get("iss")
        if response_issuer is not None and response_issuer != self.config.issuer_url:
            return None
        audience = payload.get("aud", payload.get("resource"))
        if not _resource_matches(audience, self.config.resource_server_url):
            return None
        subject = payload.get("sub")
        if not isinstance(subject, str) or subject not in self.config.principals_by_subject:
            return None
        binding = self.config.principals_by_subject[subject]
        client_id = payload.get("client_id", payload.get("azp"))
        if not isinstance(client_id, str) or not client_id:
            return None
        raw_scopes: object = payload.get("scope", payload.get("scopes", []))
        if isinstance(raw_scopes, str):
            scopes = raw_scopes.split()
        elif isinstance(raw_scopes, list) and all(isinstance(scope, str) for scope in raw_scopes):
            scopes = raw_scopes
        else:
            return None
        if not set(self.config.required_scopes).issubset(scopes):
            return None
        expiration = payload.get("exp")
        if expiration is not None:
            if isinstance(expiration, bool) or not isinstance(expiration, (int, float)):
                return None
            if expiration <= time.time():
                return None
            expires_at = int(expiration)
        else:
            expires_at = None
        return AccessToken(
            token=token,
            client_id=client_id,
            scopes=scopes,
            expires_at=expires_at,
            resource=self.config.resource_server_url,
            subject=subject,
            claims={
                "iss": self.config.issuer_url,
                "vestigia_principal_id": binding.principal_id,
                "vestigia_capabilities": sorted(binding.capabilities),
            },
        )

    def _introspect(self, token: str) -> dict[str, Any]:
        client_auth = (
            f"{quote_plus(self.config.client_id, safe='~')}:{quote_plus(self.config.client_secret, safe='~')}"
        )
        basic = base64.b64encode(
            client_auth.encode("utf-8")
        ).decode("ascii")
        request = Request(
            self.config.introspection_url,
            data=urlencode({"token": token, "token_type_hint": "access_token"}).encode("ascii"),
            headers={
                "Authorization": f"Basic {basic}",
                "Accept": "application/json",
                "Content-Type": "application/x-www-form-urlencoded",
            },
            method="POST",
        )
        try:
            with build_opener(_NoRedirectHandler).open(request, timeout=self.config.timeout_seconds) as response:
                if response.status != 200:
                    raise RuntimeError("OAuth introspection returned an unexpected status")
                body = response.read(_MAX_RESPONSE_BYTES + 1)
        except HTTPError as exc:
            # Never include the request or token in this error path.
            raise RuntimeError(f"OAuth introspection rejected server credentials (HTTP {exc.code})") from None
        except URLError as exc:
            logger.warning("OAuth token introspection is unavailable (%s)", type(exc.reason).__name__)
            raise RuntimeError("OAuth token introspection is unavailable") from None
        except TimeoutError:
            raise RuntimeError("OAuth token introspection timed out") from None
        if len(body) > _MAX_RESPONSE_BYTES:
            raise RuntimeError("OAuth introspection response exceeded its size limit")
        try:
            result = json.loads(body)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise RuntimeError("OAuth introspection returned malformed JSON") from exc
        if not isinstance(result, dict):
            raise RuntimeError("OAuth introspection returned a non-object response")
        return result
