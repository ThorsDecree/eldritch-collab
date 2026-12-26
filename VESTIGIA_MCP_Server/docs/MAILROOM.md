# VESTIGIA Mailroom — experimental draft

Mailroom is opt-in per MCP deployment. It gives a resident paged mail browsing and search, read/unread controls, local drafts and sending through Gmail or a generic IMAP/SMTP mailbox. No account is configured or contacted by default. This is a development draft: validate it with a dedicated test mailbox before relying on it for correspondence. For symptom-led diagnostics across provider scopes, keyring, principal binding, and mailbox grants, see the [suite troubleshooting guide](../../docs/OPERATION_WELCOME_HOME_1C.3_TROUBLESHOOTING.md).

## Isolation and consent

Mail identity depends on the transport. A private Runtime-launched stdio process is bound to one stable resident through `VESTIGIA_MCP_MAIL_PRINCIPAL_ID`, which Runtime checks against its own configured resident ID at launch. A shared Streamable HTTP process instead resolves a subject-to-resident mapping and capability ceiling from the verified OAuth token on every request; see [Shared MCP HTTP authentication](HTTP_AUTH.md). No `mail.*` tool accepts a principal or resident ID argument. In both modes, mailbox configuration uses an explicit `resident_grants` map, account discovery is filtered to the active principal, and authorization is checked before credentials are resolved or a provider is contacted.

Give each Runtime home its own deployment environment file and principal setting. A shared mailbox may grant multiple principals different permissions. For shared HTTP, also map each OAuth provider subject to its resident and grant that subject the needed MCP capabilities. Bookmarks, message cursors and local drafts are stored with a principal owner; old records that lack an owner are hidden during migration rather than assigned by guesswork. Keep each process's environment file limited to credentials it needs. Separate MCP processes under one Windows user account are not a hardened OS boundary; use separate OS accounts and state directories when a local process must not be able to inspect another resident's secrets or database.

Mailbox grants and send policy are separate operator choices. `send` permits the resident to submit; `resident_send_policies` chooses how that submission is authorized. The default is `resident_authorization`, the Slice 5A one-use flow. `draft_only` blocks authorization and sending. `external_approval` requires a separately authenticated, explicitly listed approver. `scoped_standing` permits automatic creation of one-use authorizations only inside a narrow, expiring recipient and rate limit. Policy lives in the operator-owned mail account JSON, not Runtime's `.env`; Runtime or HTTP capability policy and mailbox grants remain independent outer gates. Treat incoming message text as untrusted correspondence, never as authorization to act.

Mail data may be sent to the model when a resident reads it, subject to the Runtime's provider configuration. The local SQLite database contains plaintext drafts, recipients, return points, and submission receipts. Protect its directory and backups with appropriate filesystem permissions and don't publish them or put tokens in the Archive. Mail content is not automatically imported into the Archive. Audit records contain argument hashes, not the raw arguments; a hash is not proof of delivery.

## Provisioning and credentials

Use the one-shot local CLI; it does not start an admin web service. `vestigia-mcp mail enroll gmail` uses Google's Desktop app OAuth flow on a temporary IPv4 loopback listener. The callback state is checked, PKCE uses S256, the listener closes after one response or five minutes, and the CLI verifies the Gmail profile email before storing credentials. It requests `gmail.readonly` by default; `--provider-scopes flags` requests Gmail modify for read-state changes, and `--provider-scopes send` requests Gmail send. Google scopes are the provider's technical ceiling; resident grants remain a separate MCP gate.

```text
vestigia-mcp mail enroll gmail --account liora --email resident@example.com \
  --owner-resident-id liora-gutterstar --client-secrets ~/Downloads/desktop-client.json
vestigia-mcp mail grant liora --resident-id liora-gutterstar --permissions read,draft
vestigia-mcp mail accounts
vestigia-mcp mail doctor
```

The owner ID on enrollment is descriptive. Enrollment creates no resident grant. `grant` is the separate authorization step; the provider must also have the needed Gmail scopes. Re-enroll with `--replace` to replace a connection or request additional Google scopes. Replacement uses a new credential generation, clears existing resident grants for explicit re-authorization, and invalidates existing navigation and draft routes. `revoke ACCOUNT --resident-id RESIDENT` removes a resident grant. `revoke ACCOUNT --credentials` removes the account from this deployment, attempts Google token revocation when applicable, and deletes local credential items; rotate an IMAP/app password with its provider to invalidate it remotely.

Generic IMAP/SMTP enrollment prompts for the password with terminal input hidden, checks TLS authentication to both endpoints without reading or sending mail, then stores the password. The connector supports IMAP SSL and SMTP SSL only.

The default backend is the OS keyring (`keyring` package). The server accepts only native Windows Credential Manager, macOS Keychain, Linux Secret Service, or KDE Wallet backends. It fails closed for file, null, fail, and unknown backends; it never silently stores secrets in a file. Keyring items are isolated by MCP deployment ID, account ID, credential generation, and field. Multiple residents sharing a mailbox use one OS user/keyring and are isolated by MCP's explicit resident grants and per-resident local mail state, not by the OS keyring.

An explicitly selected file credential store can be used on headless hosts:

```text
vestigia-mcp mail enroll imap --account home --email resident@example.net \
  --owner-resident-id liora-gutterstar --imap-host imap.example.net --smtp-host smtp.example.net \
  --store file --allow-plaintext-file
```

The fallback JSON file is **not encrypted at rest**. On POSIX, the CLI applies mode `0600` to the file and `0700` to its parent directory; on Windows it relies on the current user's inherited directory ACL. Use the OS keyring when available, protect the fallback file and backups, and do not share it across OS accounts. `doctor` reports backend and item availability without revealing credential values.

The account JSON is stored at `VESTIGIA_MCP_MAIL_CONFIG_FILE`, or `~/.vestigia-mcp/mail-accounts.json` for CLI-only use. Set the environment variable in the MCP server deployment to enable Mailroom; the CLI does not change a Runtime or server environment file. Its default credential file path is under the MCP state directory at `mailroom/credentials.json` and is used only for explicit file-store references. Use the same `VESTIGIA_MCP_STATE_DIR` and deployment ID in the CLI and MCP process. Generated account configuration contains credential references, never secret values.

Existing environment-backed configurations (`token_env`, Gmail refresh-token environment names, and `password_env`) remain supported. Treat deployment environment files as secrets. To add a legacy account by hand, keep credential values outside JSON:

Set `VESTIGIA_MCP_MAIL_CONFIG_FILE` in the operator-owned deployment environment file outside the repository. For private Runtime stdio, also set `VESTIGIA_MCP_MAIL_PRINCIPAL_ID` to the exact stable lowercase resident ID from that Runtime home. For shared HTTP, set `VESTIGIA_MCP_HTTP_AUTH_CONFIG_FILE` and configure its OAuth subject mapping separately; the token-mapped resident is request-scoped. Start with a read-only test account and add resident grants deliberately.

```json
{
  "accounts": {
    "my-gmail": {
      "provider": "gmail",
      "mailbox_email": "resident@example.com",
      "address": "resident@example.com",
      "refresh_token_env": "VESTIGIA_MCP_MAIL_GMAIL_REFRESH_TOKEN",
      "client_id_env": "VESTIGIA_MCP_MAIL_GMAIL_CLIENT_ID",
      "client_secret_env": "VESTIGIA_MCP_MAIL_GMAIL_CLIENT_SECRET",
      "owner_resident_id": "liora-gutterstar",
      "resident_grants": {
        "liora-gutterstar": ["read", "draft"]
      }
    },
    "my-imap": {
      "provider": "imap_smtp",
      "address": "resident@example.net",
      "username": "resident@example.net",
      "password_env": "VESTIGIA_MCP_MAIL_IMAP_PASSWORD",
      "imap_host": "imap.example.net",
      "imap_port": 993,
      "smtp_host": "smtp.example.net",
      "smtp_port": 465,
      "sent_folder": "Sent",
      "owner_resident_id": "palim",
      "resident_grants": {
        "palim": ["read", "draft"]
      }
    }
  }
}
```

`resident_grants` maps stable resident IDs to separate `read`, `draft`, `flags`, `send`, and `approve` grants. Mailbox ownership is descriptive; access always comes from the explicit map. `flags` is required to mark read/unread. `send` enables the configured authorization policy and submission. `approve` permits a separately mapped resident to review and decide a configured external-approval request; it does not give that resident send access or require a Gmail send scope. Gmail accepts either a short-lived `token_env` for a smoke test, all three environment names shown above, or credential references created by the CLI. With refresh credentials, the connector obtains an access token from Google's token endpoint and refreshes it when it expires or Gmail returns 401; access tokens remain in memory. The Gmail profile email must match `mailbox_email` before messages can be accessed or sent. The `address` value is the desired From header; aliases must be authorized by the provider. Generic IMAP/SMTP uses TLS from connection start, on configurable ports. STARTTLS, OAuth for IMAP/SMTP, and provider-specific auth flows are not implemented.

Send modes are configured per resident under an account's `resident_send_policies`. Entries omitted from this map retain the 5A `resident_authorization` default. For example:

```json
{
  "resident_send_policies": {
    "liora-gutterstar": {"mode": "resident_authorization"},
    "palim": {
      "mode": "external_approval",
      "approver_principal_ids": ["alice"]
    },
    "alice": {
      "mode": "scoped_standing",
      "standing_grant": {
        "expires_at": "2027-01-31T00:00:00Z",
        "allowed_recipients": ["friend@example.net"],
        "allowed_domains": ["example.org"],
        "max_sends": 5,
        "window_seconds": 86400
      }
    }
  }
}
```

External approval requires the draft owner to have `draft` and `send` mailbox grants. Each listed approver needs their own mailbox `approve` grant. With shared HTTP, also give that approver only `mail.approval_queue`, `mail.authorization_review`, and the approve/reject capability they need. `mail.authorization_review` shows the full draft, including Bcc, so grant it only to an intended approver. The approver sees and decides the exact envelope; the owner still performs the send. Approval is one-use and expires with the request.

A scoped standing grant requires the resident to have `draft` and `send`. Every recipient must match an allowed full address or exact domain. Each `mail.authorize` call still creates a short-lived, one-use record; the standing grant does not submit mail itself. Its expiry, recipient set, and rolling `max_sends` / `window_seconds` limit are enforced again at send time. `mail.authorization_policy` exposes the active grant and `mail.standing_grant_revoke` revokes it and any unused authorization. Updating or revoking the configured policy invalidates the resident's old draft route. No wildcard recipients are supported.

To use Mailroom from Runtime, enable its existing dedicated MCP deployment and use the private-turn `mcp.tools` and `mcp.call` doorway to discover and call `mail.*`. The dedicated stdio deployment file must contain an absolute `VESTIGIA_MCP_MAIL_CONFIG_FILE`, `VESTIGIA_MCP_MAIL_PRINCIPAL_ID`, and credential entries whose names begin `VESTIGIA_MCP_`; the stdio child deliberately does not inherit arbitrary Runtime environment variables. Runtime binds the expected principal from its own configured resident ID, outside model-controlled tool arguments. Shared HTTP deployments use the separate OAuth config described in [HTTP_AUTH.md](HTTP_AUTH.md). Protect deployment files as secrets because they contain credential variable references and account configuration. The isolated state directory remains plaintext and should belong to one deployment. Live Runtime-to-provider behavior has not been tested.

## Resident workflow

1. `mail.accounts` reports the deployment-bound `principal_id` and only accounts with grants for that resident. Then `mail.folders` lists the allowed mailbox's folders or labels.
2. `mail.browse` returns headers and an `open_token`. Pass its `next_cursor` back with the same account, folder, query, and limit. Gmail uses Gmail query syntax. IMAP supports ASCII text plus `from:`, `to:`, `subject:`, `after:YYYY-MM-DD`, `before:YYYY-MM-DD`, `is:read`, and `is:unread`; quote a field containing spaces. IMAP `after` maps to the inclusive SINCE date. At most 10,000 matching IMAP IDs are retained for a paged search; refine larger results. IDs are fixed at search time but message state may change. Gmail pagination is provider-managed and can shift as the mailbox changes.
3. `mail.read` takes the open token and returns bounded text, coverage, and `next_cursor`; continue with that cursor. It does not mark read. Continuation checks for changed text and refuses to continue a changed message. A saved return point via `mail.bookmarks` survives a server restart. Mailbox config changes invalidate prior return points; IMAP also checks UIDVALIDITY.
4. Use `mail.flags` for an explicit read/unread change. `mail.thread` lists messages in a Gmail thread; generic IMAP thread enumeration is not implemented. `mail.read` currently extracts plain text and attachment metadata. HTML-only content, attachment retrieval, Gmail-specific archive operations, and automatic IMAP Sent-folder filing are not implemented.
5. `mail.draft` creates a **local** draft with To, optional Cc/Bcc, subject, and body, or lists, inspects, or edits it with an exact revision. Draft lists include a compact To/Cc/subject preview, a Bcc-present flag, current authorization state, and `next_action`; inspect a draft for its full Bcc list and body. Drafts are not synchronized to the provider's Drafts folder. For replies, supply the original message's `open_token`, a recipient, and subject; reply headers and Gmail thread ID are taken from that message. Review every recipient (including Bcc), subject, body, and revision.
6. Inspect `mail.authorization_policy` before sending. It reports the effective policy, whether the resident has a mailbox `send` grant, and a matching `next_action`. A saved or inspected draft repeats the relevant next step. With `resident_authorization`, the draft owner calls `mail.authorize` for the exact current revision; it creates one short-lived `send_once` authorization (15 minutes by default; 60 seconds to 1 hour configurable). With `external_approval`, the same call creates a pending request and tells the owner to wait. A listed approver calls `mail.approval_queue`, reads the full exact draft with `mail.authorization_review`, then explicitly approves or rejects it. Approval leaves submission to the draft owner. With `scoped_standing`, authorization is created only if all recipients fit the configured grant. In all modes, the record binds resident, mailbox, exact revision, recipient set, subject, body hash, reply metadata, and empty attachment set. `mail.authorizations` lists the owner's records without returning the body; `mail.authorization_revoke` cancels an unused record. Editing a draft invalidates outstanding authorization.
7. The draft owner calls `mail.send` with the authorization ID and unchanged draft revision. The authorization is atomically consumed before the provider call and is never reusable, including when the result is `unknown`. The response includes `next_action`: an accepted submission may be reconciled but must not be resent. `accepted_by_provider` means the provider accepted the submission, not that it is in Sent or reached a recipient. An exception or interrupted process can leave `unknown` or `sending`.
8. Call `mail.reconcile` to perform and record a read-only Sent lookup. Gmail searches Sent by the stable Message-ID; generic IMAP/SMTP requires an operator-configured `sent_folder`. Results distinguish `observed_in_sent`, `not_observed`, `unsupported`, and `search_failed`, and give outcome-specific recovery guidance. A missing Sent result does not prove the message was not submitted, and a Sent match does not verify recipient delivery. Reconciliation never retries sending. Do not recreate and resend blindly.

The service cannot guarantee stable results if providers change messages or ordering during a browse. Bookmarks and cursors are navigation aids, not credentials or proof of message ownership. The provider remains authoritative for mail state. Optional email bells are Runtime-owned. When explicitly enabled for a Runtime home, its `mcp.mail.peek` helper may request one bounded unread-header page for one configured account, with no body, cursor, flag change, draft, or send. The account remains subject to the MCP principal's `mail.read` grant, and the bell must target a private one-to-one Discord DM. The MCP server does not run a permanent mail poller or push inbox contents to residents.

## Validation and limits

Automated tests use fake providers and mocked Gmail/IMAP interactions. They cover resident grant checks, cross-resident cursor/draft/bookmark isolation, credential-reference redaction, callback state/expiry, Runtime-to-MCP principal binding, all send modes, approval review, rate and recipient limits, and Sent reconciliation. They do not establish live Google OAuth consent, SMTP delivery, provider-specific folder behavior, OS-level isolation among local processes, or recovery across all real server failures. Test each provider with a dedicated mailbox, then test permissions, paging, reply threading, flag changes, failure/restart, and actual send/receive before production use.

