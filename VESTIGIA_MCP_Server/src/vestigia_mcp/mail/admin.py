"""One-shot local CLI for mail enrollment, grants, and credential maintenance."""
from __future__ import annotations

import argparse
import base64
import getpass
import hashlib
import hmac
import http.server
import json
import os
import re
import secrets
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from pathlib import Path

from .credentials import CredentialVault
from .providers import Gmail, ImapSmtp, MailError


_RESIDENT = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}\Z")
_ACCOUNT = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}\Z")
_GRANTS = frozenset({"read", "draft", "flags", "send", "approve"})
_GOOGLE_READ = "https://www.googleapis.com/auth/gmail.readonly"
_GOOGLE_MODIFY = "https://www.googleapis.com/auth/gmail.modify"
_GOOGLE_SEND = "https://www.googleapis.com/auth/gmail.send"


def _prompt(label: str, current: str | None = None, *, hidden: bool = False) -> str:
    prompt = f"{label}{f' [{current}]' if current else ''}: "
    value = getpass.getpass(prompt) if hidden else input(prompt)
    value = value.strip()
    return value or (current or "")


def _confirm(message: str, *, assume_yes: bool = False) -> bool:
    if assume_yes:
        return True
    if not sys.stdin.isatty():
        return False
    return input(f"{message} [y/N] ").strip().casefold() in {"y", "yes"}


def _valid_account(value: str) -> str:
    if not isinstance(value, str) or not _ACCOUNT.fullmatch(value):
        raise MailError("Account ID must be lowercase letters, numbers, dot, underscore, or hyphen")
    return value


def _valid_resident(value: str) -> str:
    if not isinstance(value, str) or not _RESIDENT.fullmatch(value):
        raise MailError("Resident ID must be a stable lowercase ID")
    return value


def _read_config(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"version": 1, "accounts": {}}
    except (OSError, json.JSONDecodeError) as exc:
        raise MailError("Unable to read the mail account configuration") from exc
    if not isinstance(value, dict) or value.get("version", 1) != 1 or not isinstance(value.get("accounts"), dict):
        raise MailError("Mail account configuration must contain version 1 and an accounts object")
    return {"version": 1, "accounts": value["accounts"]}


def _write_config(path: Path, value: dict) -> None:
    try:
        parent_existed = path.parent.exists()
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        if os.name != "nt":
            metadata = path.parent.stat()
            if metadata.st_uid != os.getuid():
                raise MailError("Mail account directory must be owned by the current OS user")
            if parent_existed and metadata.st_mode & 0o077:
                raise MailError("Mail account directory permissions are too broad")
            if not parent_existed:
                path.parent.chmod(0o700)
        temporary = path.with_name(f".{path.name}.{secrets.token_hex(8)}.tmp")
        with temporary.open("x", encoding="utf-8") as stream:
            if os.name != "nt":
                os.chmod(temporary, 0o600)
            json.dump(value, stream, indent=2, sort_keys=True)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        if os.name != "nt":
            path.chmod(0o600)
    except MailError:
        try:
            temporary.unlink(missing_ok=True)
        except (OSError, UnboundLocalError):
            pass
        raise
    except OSError as exc:
        try:
            temporary.unlink(missing_ok=True)
        except (OSError, UnboundLocalError):
            pass
        raise MailError("Unable to safely write the mail account configuration") from exc


def _generation() -> str:
    return secrets.token_hex(12)


def _provider_scopes(permissions: set[str]) -> tuple[list[str], list[str]]:
    permissions = set(permissions) | {"read"}
    if "read" not in permissions:
        raise MailError("Gmail enrollment needs the read provider scope to verify the mailbox")
    scopes = ["openid", "email", _GOOGLE_MODIFY if "flags" in permissions else _GOOGLE_READ]
    if "send" in permissions:
        scopes.append(_GOOGLE_SEND)
    granted = ["read"]
    if "flags" in permissions:
        granted.append("flags")
    if "send" in permissions:
        granted.append("send")
    return scopes, granted


def _load_desktop_client(path: Path) -> tuple[str, str]:
    try:
        raw = path.read_bytes()
        if len(raw) > 65_536:
            raise MailError("Google desktop client file exceeds the 64 KB limit")
        document = json.loads(raw)
    except MailError:
        raise
    except (OSError, json.JSONDecodeError) as exc:
        raise MailError("Unable to read the Google OAuth client file") from exc
    installed = document.get("installed") if isinstance(document, dict) else None
    client_id = installed.get("client_id") if isinstance(installed, dict) else None
    client_secret = installed.get("client_secret") if isinstance(installed, dict) else None
    if not isinstance(client_id, str) or not client_id or not isinstance(client_secret, str) or not client_secret:
        raise MailError("Google OAuth needs a Desktop app client JSON file")
    return client_id, client_secret


def _loopback_code(state: str, timeout_seconds: float, open_browser) -> tuple[str, str]:
    result: dict[str, str] = {}

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *_args) -> None:
            return

        def do_GET(self) -> None:
            parsed = urllib.parse.urlsplit(self.path)
            params = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
            status, message = 400, "Authorization callback was not accepted. Return to the CLI."
            if parsed.path in {"", "/"}:
                states, codes, errors = params.get("state", []), params.get("code", []), params.get("error", [])
                if len(states) == 1 and hmac.compare_digest(states[0], state):
                    if len(errors) == 1 and errors[0]:
                        result["error"] = errors[0]
                        status, message = 200, "Authorization was not completed. You may close this window."
                    elif len(codes) == 1 and codes[0]:
                        result["code"] = codes[0]
                        status, message = 200, "Authorization completed. You may close this window and return to the CLI."
                    else:
                        result["error"] = "invalid_response"
                else:
                    message = "Authorization state did not match. Return to the CLI and retry."
            body = message.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    server.timeout = 0.25
    # Google Desktop clients support dynamic loopback ports; keep the redirect URI
    # to the standard host/port form rather than adding a custom callback path.
    redirect_uri = f"http://127.0.0.1:{server.server_address[1]}"
    authorization_url = open_browser(redirect_uri)
    if not authorization_url:
        server.server_close()
        raise MailError("Unable to open or display the Google consent URL")
    deadline = time.monotonic() + timeout_seconds
    try:
        while not result and time.monotonic() < deadline:
            server.handle_request()
    finally:
        server.server_close()
    if not result:
        raise MailError("Google authorization callback expired")
    if result.get("error"):
        raise MailError("Google authorization was declined or returned an invalid callback")
    return result["code"], redirect_uri


def google_oauth(client_id: str, client_secret: str, scopes: list[str], *, timeout_seconds: int = 300,
                 browser_open=webbrowser.open, token_exchange=None) -> dict:
    """Run a short-lived loopback OAuth flow with PKCE and state validation."""
    if not 30 <= timeout_seconds <= 600:
        raise MailError("Google authorization timeout must be from 30 to 600 seconds")
    state = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).decode("ascii").rstrip("=")

    def open_authorization(redirect_uri: str) -> bool:
        query = urllib.parse.urlencode({
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": " ".join(scopes),
            "access_type": "offline",
            "prompt": "consent",
            "include_granted_scopes": "true",
            "state": state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        })
        url = "https://accounts.google.com/o/oauth2/v2/auth?" + query
        if browser_open(url):
            return True
        if sys.stdin.isatty():
            print("Open this Google consent URL in a browser to continue:\n" + url, file=sys.stderr)
            return True
        return False

    code, redirect_uri = _loopback_code(state, timeout_seconds, open_authorization)
    form = urllib.parse.urlencode({
        "client_id": client_id,
        "client_secret": client_secret,
        "code": code,
        "code_verifier": verifier,
        "grant_type": "authorization_code",
        "redirect_uri": redirect_uri,
    }).encode("ascii")
    request = urllib.request.Request(
        "https://oauth2.googleapis.com/token", data=form, method="POST",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    try:
        exchange = token_exchange or urllib.request.urlopen
        with exchange(request, timeout=25) as response:
            raw = response.read(65_537)
        if len(raw) > 65_536:
            raise MailError("Google token response exceeds the size limit")
        tokens = json.loads(raw)
    except MailError:
        raise
    except urllib.error.HTTPError as exc:
        raise MailError(f"Google OAuth token exchange returned HTTP {exc.code}") from exc
    except (OSError, json.JSONDecodeError) as exc:
        raise MailError("Google OAuth token exchange failed") from exc
    if not isinstance(tokens, dict) or not isinstance(tokens.get("access_token"), str) or not tokens["access_token"]:
        raise MailError("Google OAuth response did not include an access token")
    if not isinstance(tokens.get("refresh_token"), str) or not tokens["refresh_token"]:
        raise MailError("Google did not issue a refresh token; retry consent with the Desktop app")
    try:
        valid_expiry = int(tokens.get("expires_in", 0)) > 0
    except (TypeError, ValueError):
        valid_expiry = False
    if not valid_expiry or str(tokens.get("token_type", "Bearer")).casefold() != "bearer":
        raise MailError("Google OAuth response did not include a usable bearer token")
    return tokens


def _store_values(vault: CredentialVault, backend: str, account: str, generation: str,
                  values: dict[str, str]) -> dict[str, str]:
    references = {}
    try:
        for field, value in values.items():
            references[field] = vault.put(backend, account, generation, field, value)
    except Exception:
        for reference in references.values():
            try:
                vault.delete(reference)
            except MailError:
                pass
        raise
    return references


def _delete_references(vault: CredentialVault, entry: dict) -> list[str]:
    errors = []
    refs = entry.get("credential_refs") or {}
    if not isinstance(refs, dict):
        return ["credential references are malformed"]
    for reference in refs.values():
        if not isinstance(reference, str):
            errors.append("one credential reference was malformed")
            continue
        try:
            vault.delete(reference)
        except MailError:
            errors.append("one credential item could not be removed")
    return errors


def _finish_enrollment(path: Path, document: dict, account: str, entry: dict, vault: CredentialVault,
                       *, replace: bool) -> None:
    old = document["accounts"].get(account)
    if old is not None and not isinstance(old, dict):
        _delete_references(vault, entry)
        raise MailError("Existing account configuration is malformed")
    if old and not replace:
        _delete_references(vault, entry)
        raise MailError("Account already exists; use --replace after reviewing the replacement")
    entry["credential_epoch"] = int(old.get("credential_epoch", 0)) + 1 if old else 1
    entry["access_epoch"] = int(old.get("access_epoch", 0)) + 1 if old else 1
    document["accounts"][account] = entry
    try:
        _write_config(path, document)
    except Exception:
        _delete_references(vault, entry)
        raise
    if old:
        if old.get("provider") == "gmail":
            refresh_ref = (old.get("credential_refs") or {}).get("refresh_token")
            if refresh_ref:
                try:
                    _revoke_google_token(vault.get(refresh_ref))
                except Exception:
                    print("Warning: Google did not confirm revocation of the replaced credential.", file=sys.stderr)
        warnings = _delete_references(vault, old)
        if warnings:
            print("Warning: previous credential items could not all be removed.", file=sys.stderr)


def _select_store(requested: str | None, *, allow_plaintext_file: bool) -> str:
    backend = requested or "keyring"
    if backend == "file" and not allow_plaintext_file:
        raise MailError("File credential storage is unencrypted; pass --allow-plaintext-file to select it explicitly")
    return backend


def _revoke_google_token(token: str) -> None:
    request = urllib.request.Request(
        "https://oauth2.googleapis.com/revoke", data=urllib.parse.urlencode({"token": token}).encode(),
        method="POST", headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    with urllib.request.urlopen(request, timeout=15) as response:
        response.read(1024)


def enroll_gmail(args, path: Path, vault: CredentialVault) -> None:
    account = _valid_account(args.account or _prompt("Account ID"))
    current_document = _read_config(path)
    if account in current_document["accounts"] and not args.replace:
        raise MailError("Account already exists; use --replace after reviewing the replacement")
    mailbox = args.email or _prompt("Mailbox email")
    owner = _valid_resident(args.owner_resident_id or _prompt("Descriptive owner resident ID"))
    client_file = args.client_secrets or Path(_prompt("Google Desktop OAuth client JSON path"))
    client_id, client_secret = _load_desktop_client(Path(client_file).expanduser())
    if args.provider_scopes is not None:
        scopes_choice = set(args.provider_scopes)
    elif sys.stdin.isatty():
        scopes_choice = {"read"}
        if _confirm("Allow Gmail label/read-state changes through the Gmail API?", assume_yes=False):
            scopes_choice.add("flags")
        if _confirm("Allow the Gmail API send scope for this connection?", assume_yes=False):
            scopes_choice.add("send")
    else:
        scopes_choice = {"read"}
    if not scopes_choice.issubset({"read", "flags", "send"}):
        raise MailError("Google provider scopes may contain only read, flags, and send")
    scopes, provider_permissions = _provider_scopes(scopes_choice)
    backend = _select_store(args.store, allow_plaintext_file=args.allow_plaintext_file)
    if backend == "keyring" and not vault.keyring_status()["available"]:
        raise MailError("No supported OS credential store is available; run doctor or explicitly select the file store")
    tokens = google_oauth(client_id, client_secret, scopes)
    verifier = Gmail({"token_env": "VESTIGIA_MCP_MAIL_ENROLLMENT_TOKEN", "mailbox_email": mailbox},
                     credential_vault=vault, credential_values={"access_token": tokens["access_token"]})
    profile = verifier.request("GET", "/profile")
    if str(profile.get("emailAddress", "")).casefold() != mailbox.casefold():
        raise MailError("Google credential belongs to a different mailbox")
    generation = _generation()
    refs = _store_values(vault, backend, account, generation, {
        "client_id": client_id, "client_secret": client_secret, "refresh_token": tokens["refresh_token"],
    })
    entry = {
        "provider": "gmail", "address": mailbox, "mailbox_email": mailbox,
        "credential_refs": refs, "provider_permissions": provider_permissions,
        "owner_resident_id": owner, "resident_grants": {}, "credential_generation": generation,
    }
    _finish_enrollment(path, _read_config(path), account, entry, vault, replace=args.replace)
    print(f"Enrolled {account} ({mailbox}). No resident was granted mailbox access.")
    print(f"Account config: {path}")
    print("Next: vestigia-mcp mail grant", account, "--resident-id", owner, "--permissions read,draft")


def enroll_imap(args, path: Path, vault: CredentialVault) -> None:
    account = _valid_account(args.account or _prompt("Account ID"))
    current_document = _read_config(path)
    if account in current_document["accounts"] and not args.replace:
        raise MailError("Account already exists; use --replace after reviewing the replacement")
    address = args.email or _prompt("Mailbox address")
    owner = _valid_resident(args.owner_resident_id or _prompt("Descriptive owner resident ID"))
    imap_host = args.imap_host or _prompt("IMAP host")
    smtp_host = args.smtp_host or _prompt("SMTP host")
    username = args.username or _prompt("Username", address)
    password = getpass.getpass("Mailbox/app password: ").strip()
    if not password:
        raise MailError("Mailbox password cannot be empty")
    config = {"imap_host": imap_host, "imap_port": args.imap_port, "smtp_host": smtp_host,
              "smtp_port": args.smtp_port, "username": username}
    ImapSmtp(config, credential_values={"password": password}).verify_credentials()
    backend = _select_store(args.store, allow_plaintext_file=args.allow_plaintext_file)
    if backend == "keyring" and not vault.keyring_status()["available"]:
        raise MailError("No supported OS credential store is available; run doctor or explicitly select the file store")
    generation = _generation()
    refs = _store_values(vault, backend, account, generation, {"password": password})
    entry = {"provider": "imap_smtp", "address": address, "username": username,
             "imap_host": imap_host, "imap_port": args.imap_port, "smtp_host": smtp_host,
             "smtp_port": args.smtp_port, "credential_refs": refs,
             "provider_permissions": ["read", "flags", "send"],
             "owner_resident_id": owner, "resident_grants": {}, "credential_generation": generation}
    _finish_enrollment(path, _read_config(path), account, entry, vault, replace=args.replace)
    print(f"Enrolled {account} ({address}). IMAP and SMTP authentication passed; no email was sent.")
    print(f"Account config: {path}")
    print("Next: vestigia-mcp mail grant", account, "--resident-id", owner, "--permissions read,draft")


def grant_account(args, path: Path) -> None:
    account = _valid_account(args.account)
    resident = _valid_resident(args.resident_id)
    requested = {item.strip() for item in args.permissions.split(",") if item.strip()}
    if not requested or not requested.issubset(_GRANTS):
        raise MailError("Permissions must be a comma-separated subset of read,draft,flags,send,approve")
    document = _read_config(path)
    entry = document["accounts"].get(account)
    if not isinstance(entry, dict):
        raise MailError("Account is not enrolled")
    configured_provider_permissions = entry.get("provider_permissions")
    if configured_provider_permissions is not None:
        provider_permissions = set(configured_provider_permissions)
        missing = requested - provider_permissions - {"draft", "approve"}
        if missing:
            raise MailError("Provider did not authorize requested permissions: " + ", ".join(sorted(missing)))
    if not _confirm(f"Grant {','.join(sorted(requested))} on {account} to resident {resident}?", assume_yes=args.yes):
        print("Grant cancelled.")
        return
    residents = entry.setdefault("resident_grants", {})
    if not isinstance(residents, dict):
        raise MailError("Account resident grants are malformed")
    epochs = entry.setdefault("resident_access_epochs", {})
    if not isinstance(epochs, dict):
        raise MailError("Account resident access epochs are malformed")
    previous_epoch = int(entry.get("access_epoch", 0))
    for resident_id in residents:
        if isinstance(resident_id, str):
            epochs.setdefault(resident_id, previous_epoch)
    residents[resident] = sorted(requested)
    epochs[resident] = int(epochs.get(resident, previous_epoch)) + 1
    entry["access_epoch"] = int(entry.get("access_epoch", 0)) + 1
    _write_config(path, document)
    print(f"Granted {','.join(sorted(requested))} on {account} to {resident}.")


def revoke_account(args, path: Path, vault: CredentialVault) -> None:
    account = _valid_account(args.account)
    document = _read_config(path)
    entry = document["accounts"].get(account)
    if not isinstance(entry, dict):
        raise MailError("Account is not enrolled")
    if args.credentials:
        if not _confirm(f"Remove account {account} and its local credential references?", assume_yes=args.yes):
            print("Revocation cancelled.")
            return
        remote = "not applicable"
        if entry.get("provider") == "gmail":
            refresh_ref = (entry.get("credential_refs") or {}).get("refresh_token")
            if refresh_ref:
                try:
                    token = vault.get(refresh_ref)
                    _revoke_google_token(token)
                    remote = "Google revocation accepted"
                except Exception:
                    remote = "Google revocation could not be confirmed; remove access in the Google Account security page"
        elif entry.get("provider") == "imap_smtp":
            remote = "rotate the mailbox/app password at the provider to revoke it remotely"
        document["accounts"].pop(account)
        _write_config(path, document)
        warnings = _delete_references(vault, entry)
        print(f"Removed {account} from this MCP deployment; local credentials removed where possible.")
        print(remote + ".")
        if warnings:
            print("Warning: a credential-store item could not be removed.", file=sys.stderr)
        return
    if not args.resident_id:
        raise MailError("Use --resident-id to revoke one resident or --credentials to remove the whole account")
    resident = _valid_resident(args.resident_id)
    if not _confirm(f"Revoke resident {resident} from account {account}?", assume_yes=args.yes):
        print("Revocation cancelled.")
        return
    residents = entry.get("resident_grants")
    if not isinstance(residents, dict):
        raise MailError("Account resident grants are malformed")
    epochs = entry.setdefault("resident_access_epochs", {})
    if not isinstance(epochs, dict):
        raise MailError("Account resident access epochs are malformed")
    previous_epoch = int(entry.get("access_epoch", 0))
    for resident_id in residents:
        if isinstance(resident_id, str):
            epochs.setdefault(resident_id, previous_epoch)
    residents.pop(resident, None)
    epochs[resident] = int(epochs.get(resident, previous_epoch)) + 1
    entry["access_epoch"] = int(entry.get("access_epoch", 0)) + 1
    _write_config(path, document)
    print(f"Revoked resident {resident} from {account}.")


def list_accounts(path: Path) -> None:
    document = _read_config(path)
    if not document["accounts"]:
        print("No mail accounts are enrolled.")
        return
    for account, entry in sorted(document["accounts"].items()):
        if not isinstance(entry, dict):
            print(f"{account}: invalid entry")
            continue
        grants = entry.get("resident_grants", {})
        print(f"{account}: {entry.get('provider', 'unknown')} {entry.get('address', '')}")
        print(f"  owner: {entry.get('owner_resident_id', '(unset)')}")
        print(f"  resident grants: {json.dumps(grants, sort_keys=True)}")
        print(f"  credential refs: {len(entry.get('credential_refs', {}))}; no values displayed")


def doctor(path: Path, vault: CredentialVault) -> None:
    document = _read_config(path)
    print(f"Account config: {path} ({'present' if path.exists() else 'not created'})")
    print(f"Credential file fallback path: {vault.file_path}")
    status = vault.keyring_status()
    print(f"OS credential store: {status['backend']} ({'available' if status['available'] else 'unavailable'})")
    if status.get("reason"):
        print(f"  {status['reason']}")
    for account, entry in sorted(document["accounts"].items()):
        refs = entry.get("credential_refs", {}) if isinstance(entry, dict) else {}
        states = []
        for field, reference in refs.items():
            if not isinstance(reference, str):
                states.append(f"{field}=invalid reference")
            else:
                states.append(f"{field}={'available' if vault.exists(reference) else 'unavailable'} ({reference.split(':', 1)[0]})")
        if not refs:
            states.append("no credential references")
        print(f"{account}: " + ", ".join(states))


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="vestigia-mcp mail", description="Provision resident-gated mail accounts")
    parser.add_argument("--config", type=Path, help="Mail account JSON (defaults to VESTIGIA_MCP_MAIL_CONFIG_FILE or ~/.vestigia-mcp/mail-accounts.json)")
    parser.add_argument("--state-dir", type=Path, help="MCP state directory used for the explicit file credential store")
    parser.add_argument("--deployment-id", help="Namespace used for OS credential store items")
    commands = parser.add_subparsers(dest="command", required=True)
    enroll = commands.add_parser("enroll", help="Connect and verify a Gmail or IMAP/SMTP account")
    providers = enroll.add_subparsers(dest="provider", required=True)
    gmail = providers.add_parser("gmail")
    imap = providers.add_parser("imap")
    for current in (gmail, imap):
        current.add_argument("--account")
        current.add_argument("--email")
        current.add_argument("--owner-resident-id")
        current.add_argument("--store", choices=("keyring", "file"), default="keyring")
        current.add_argument("--allow-plaintext-file", action="store_true")
        current.add_argument("--replace", action="store_true")
    gmail.add_argument("--client-secrets", type=Path)
    gmail.add_argument("--provider-scopes", nargs="+", choices=("read", "flags", "send"))
    imap.add_argument("--username")
    imap.add_argument("--imap-host")
    imap.add_argument("--imap-port", type=int, default=993)
    imap.add_argument("--smtp-host")
    imap.add_argument("--smtp-port", type=int, default=465)
    accounts = commands.add_parser("accounts", help="List local account grants without showing credentials")
    grant = commands.add_parser("grant", help="Grant a resident explicit account permissions")
    grant.add_argument("account")
    grant.add_argument("--resident-id", required=True)
    grant.add_argument("--permissions", required=True, help="Comma-separated read,draft,flags,send,approve")
    grant.add_argument("--yes", action="store_true")
    revoke = commands.add_parser("revoke", help="Remove a resident grant or all local account credentials")
    revoke.add_argument("account")
    revoke.add_argument("--resident-id")
    revoke.add_argument("--credentials", action="store_true")
    revoke.add_argument("--yes", action="store_true")
    commands.add_parser("doctor", help="Check config and credential availability without displaying values")
    return parser


def main(argv: list[str] | None = None) -> None:
    parser = _parser()
    args = parser.parse_args(argv)
    config_path = args.config or (Path(os.environ["VESTIGIA_MCP_MAIL_CONFIG_FILE"]).expanduser()
                                  if os.getenv("VESTIGIA_MCP_MAIL_CONFIG_FILE", "").strip()
                                  else Path.home() / ".vestigia-mcp" / "mail-accounts.json")
    state_dir = (args.state_dir or (Path(os.getenv("VESTIGIA_MCP_STATE_DIR")).expanduser()
                                    if os.getenv("VESTIGIA_MCP_STATE_DIR", "").strip()
                                    else Path.home() / ".vestigia-mcp"))
    namespace = args.deployment_id or os.getenv("VESTIGIA_MCP_DEPLOYMENT_ID", "local-desktop").strip() or "local-desktop"
    vault = CredentialVault(state_dir / "mailroom" / "credentials.json", namespace)
    try:
        if args.command == "enroll":
            if args.provider == "gmail":
                enroll_gmail(args, config_path, vault)
            else:
                enroll_imap(args, config_path, vault)
        elif args.command == "accounts":
            list_accounts(config_path)
        elif args.command == "grant":
            grant_account(args, config_path)
        elif args.command == "revoke":
            revoke_account(args, config_path, vault)
        elif args.command == "doctor":
            doctor(config_path, vault)
    except (MailError, ValueError) as exc:
        parser.error(str(exc))


