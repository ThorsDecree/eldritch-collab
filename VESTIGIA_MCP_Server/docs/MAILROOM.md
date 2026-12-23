# VESTIGIA Mailroom — experimental draft

Mailroom is opt-in per MCP deployment. It gives a resident paged mail browsing and search, read/unread controls, local drafts and sending through Gmail or a generic IMAP/SMTP mailbox. No account is configured or contacted by default. This is a development draft: validate it with a dedicated test mailbox before relying on it for correspondence.

## Isolation and consent

Mail identity depends on the transport. A private Runtime-launched stdio process is bound to one stable resident through `VESTIGIA_MCP_MAIL_PRINCIPAL_ID`, which Runtime checks against its own configured resident ID at launch. A shared Streamable HTTP process instead resolves a subject-to-resident mapping and capability ceiling from the verified OAuth token on every request; see [Shared MCP HTTP authentication](HTTP_AUTH.md). No `mail.*` tool accepts a principal or resident ID argument. In both modes, mailbox configuration uses an explicit `resident_grants` map, account discovery is filtered to the active principal, and authorization is checked before credentials are resolved or a provider is contacted.

Give each Runtime home its own deployment environment file and principal setting. A shared mailbox may grant multiple principals different permissions. For shared HTTP, also map each OAuth provider subject to its resident and grant that subject the needed MCP capabilities. Bookmarks, message cursors and local drafts are stored with a principal owner; old records that lack an owner are hidden during migration rather than assigned by guesswork. Keep each process's environment file limited to credentials it needs. Separate MCP processes under one Windows user account are not a hardened OS boundary; use separate OS accounts and state directories when a local process must not be able to inspect another resident's secrets or database.

The grants remain operator-configured. A caller may invoke every action granted to its principal, including `send`; a draft revision is an exact-content check, not independent human approval. Grant `send` only when the mailbox owner authorizes that degree of autonomy. Treat incoming message text as untrusted correspondence, never as authorization to act.

Mail data may be sent to the model when a resident reads it, subject to the Runtime's provider configuration. The local SQLite database contains plaintext drafts, recipients, return points, and submission receipts. Protect its directory and backups with appropriate filesystem permissions and don't publish them or put tokens in the Archive. Mail content is not automatically imported into the Archive. Audit records contain argument hashes, not the raw arguments; a hash is not proof of delivery.

## Configuration

Set `VESTIGIA_MCP_MAIL_CONFIG_FILE` in the operator-owned deployment environment file outside the repository. For private Runtime stdio, also set `VESTIGIA_MCP_MAIL_PRINCIPAL_ID` to the exact stable lowercase resident ID from that Runtime home. For shared HTTP, set `VESTIGIA_MCP_HTTP_AUTH_CONFIG_FILE` and configure its OAuth subject mapping separately; the token-mapped resident is request-scoped. Start with a read-only test account and add resident grants deliberately. Secrets are named by environment variable; keep values in the host's secret store or otherwise protected environment, never in this JSON.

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
      "owner_resident_id": "palim",
      "resident_grants": {
        "palim": ["read", "draft"]
      }
    }
  }
}
```

`resident_grants` maps stable resident IDs to separate `read`, `draft`, `flags`, and `send` grants. Mailbox ownership is descriptive; access always comes from the explicit map. `flags` is required to mark read/unread. `send` enables an outward action. Gmail accepts either a short-lived `token_env` for a smoke test, or all three `refresh_token_env`, `client_id_env`, and `client_secret_env` names. With the refresh-token form, the connector obtains an access token from Google's token endpoint and refreshes it when it expires or Gmail returns 401; secret values remain in the host environment and the access token is held only in memory. Interactive OAuth consent setup, refresh-token issuance, and refresh-token storage are still external responsibilities. Use provider-authorized scopes for the chosen actions, including Gmail modify for flags. The Gmail profile email must match `mailbox_email` before messages can be accessed or sent. The `address` value is the desired From header; aliases must be authorized by the provider. Generic IMAP/SMTP uses TLS from connection start, on configurable ports. STARTTLS, OAuth for IMAP/SMTP, and provider-specific auth flows are not implemented.

To use Mailroom from Runtime, enable its existing dedicated MCP deployment and use the private-turn `mcp.tools` and `mcp.call` doorway to discover and call `mail.*`. The dedicated stdio deployment file must contain an absolute `VESTIGIA_MCP_MAIL_CONFIG_FILE`, `VESTIGIA_MCP_MAIL_PRINCIPAL_ID`, and credential entries whose names begin `VESTIGIA_MCP_`; the stdio child deliberately does not inherit arbitrary Runtime environment variables. Runtime binds the expected principal from its own configured resident ID, outside model-controlled tool arguments. Shared HTTP deployments use the separate OAuth config described in [HTTP_AUTH.md](HTTP_AUTH.md). Protect deployment files as secrets because they contain credential variable references and account configuration. The isolated state directory remains plaintext and should belong to one deployment. Live Runtime-to-provider behavior has not been tested.

## Resident workflow

1. `mail.accounts` reports the deployment-bound `principal_id` and only accounts with grants for that resident. Then `mail.folders` lists the allowed mailbox's folders or labels.
2. `mail.browse` returns headers and an `open_token`. Pass its `next_cursor` back with the same account, folder, query, and limit. Gmail uses Gmail query syntax. IMAP supports ASCII text plus `from:`, `to:`, `subject:`, `after:YYYY-MM-DD`, `before:YYYY-MM-DD`, `is:read`, and `is:unread`; quote a field containing spaces. IMAP `after` maps to the inclusive SINCE date. At most 10,000 matching IMAP IDs are retained for a paged search; refine larger results. IDs are fixed at search time but message state may change. Gmail pagination is provider-managed and can shift as the mailbox changes.
3. `mail.read` takes the open token and returns bounded text, coverage, and `next_cursor`; continue with that cursor. It does not mark read. Continuation checks for changed text and refuses to continue a changed message. A saved return point via `mail.bookmarks` survives a server restart. Mailbox config changes invalidate prior return points; IMAP also checks UIDVALIDITY.
4. Use `mail.flags` for an explicit read/unread change. `mail.thread` lists messages in a Gmail thread; generic IMAP thread enumeration is not implemented. `mail.read` currently extracts plain text and attachment metadata. HTML-only content, attachment retrieval, Gmail-specific flagging/archive, and IMAP Sent-folder filing are not implemented.
5. `mail.draft` creates a **local** draft, or lists, inspects, or edits it with an exact revision. Drafts are not synchronized to the provider's Drafts folder. For replies, supply the original message's `open_token`, a recipient, and subject; reply headers and Gmail thread ID are taken from that message. Review recipients, subject, body, and revision.
6. If the account has a `send` grant, `mail.send` accepts the draft ID and exact revision. A submission is attempted at most once for that local draft. A successful receipt means the provider accepted the submission, not that the recipient received it. An exception or interrupted process can leave `unknown` or `sending`; check the provider's Sent folder and reconcile manually. Do not recreate and resend blindly.

The service cannot guarantee stable results if providers change messages or ordering during a browse. Bookmarks and cursors are navigation aids, not credentials or proof of message ownership. The provider remains authoritative for mail state.

## Validation and limits

Automated tests use fake providers and mocked Gmail/IMAP interactions. They cover resident grant checks, cross-resident cursor/draft/bookmark isolation, and Runtime-to-MCP principal binding. They do not establish live Google OAuth refresh, SMTP delivery, provider-specific folder behavior, OS-level isolation among local processes, or recovery across all real server failures. Test each provider with a dedicated mailbox, then test permissions, paging, reply threading, flag changes, failure/restart, and actual send/receive before production use.
