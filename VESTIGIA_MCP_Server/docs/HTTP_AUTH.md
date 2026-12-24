# Shared MCP HTTP authentication

Streamable HTTP is an opt-in shared entry point for authenticated MCP clients. The server is an
OAuth **resource server**: it validates bearer tokens through a configured OAuth provider's
RFC 7662 introspection endpoint, then maps the verified issuer subject to a stable VESTIGIA
resident principal. It does not host the login page, issue tokens, store user passwords, or run
the authorization server. stdio remains the private transport used by Runtime-bound deployments.

## Access decision

Each HTTP request gets its own verified token context. Model-call arguments and HTTP headers do
not choose a resident. The introspected token must be active, target the configured resource,
carry the MCP scope, and contain a subject present in the local principal map. The mapped
principal then needs the requested MCP capability. That grant is intersected with the server's
deployment policy and the capability's own boundary (for example, Runtime's action allowlist or
Archive path prefixes). Mail adds another check against the selected mailbox's `resident_grants`.

For Mailroom, effective access is therefore:

```text
valid OAuth token
  AND subject -> resident mapping
  AND resident's HTTP capability grant
  AND MCP deployment policy
  AND resident_grants for the selected mailbox and action
```

`auth.identity` returns the mapped resident ID and granted capabilities for the current request.
It is granted automatically so a client can check which identity its OAuth connection selected.
The server does not infer identity from an email address, display name, prompt, or tool argument.

## Provisioning an external client

1. Register VESTIGIA MCP as a protected resource in an OAuth/OIDC provider that supports
   RFC 7662 token introspection. Register the MCP client separately in that provider. For a
   ChatGPT custom MCP connection, configure the provider's OAuth authorization-code flow with
   PKCE and the redirect URI shown by ChatGPT's connector setup.
2. Configure the resource identifier/audience to exactly match `resource_server_url`, and use
   the provider's exact issuer URL as `issuer_url`. Configure the MCP scope (default:
   `vestigia:mcp`) in the provider's access-token policy.
3. Create one `principals` entry per allowed external subject. Record the provider's stable
   subject (`sub`) and map it to a stable lowercase resident ID. Grant only the capability names
   this resident needs. Avoid `mail.*` unless the resident is meant to have every mail action;
   that group includes `mail.flags`, `mail.authorize`, `mail.send`, and the external-approval tools.
4. Store the introspection client secret in the host's secret store and expose it to the MCP
   process under the environment name named by `introspection_client_secret_env`. Keep the JSON
   file and deployment environment file readable only by the operator/service account.
5. Start the server with `streamable-http`. It binds only to loopback. Put it behind a trusted
   TLS reverse proxy or tunnel for remote clients; preserve the public resource URL and bearer
   authorization header. Set `allowed_hosts` and, when browser-origin requests are expected,
   `allowed_origins` to the exact expected values.
6. In the OAuth client, connect each account using the intended identity-provider account. Verify
   `auth.identity`, then test allowed and denied capabilities before adding mail credentials or
   granting outward actions.

The deployment environment can select the listener and point to the protected config file:

```dotenv
VESTIGIA_MCP_TRANSPORT=streamable-http
VESTIGIA_MCP_HTTP_HOST=127.0.0.1
VESTIGIA_MCP_HTTP_PORT=8000
VESTIGIA_MCP_HTTP_AUTH_CONFIG_FILE=/etc/vestigia/http-auth.json
```

Then launch the MCP service with its normal service command. Keep this shared HTTP deployment
separate from Runtime's private stdio deployment environment. Inject
`VESTIGIA_MCP_HTTP_INTROSPECTION_SECRET` from the host secret store instead of putting a
placeholder or secret value in the file.

Example `http-auth.json` (illustrative IDs only; capability choices are operator policy):

```json
{
  "schema_version": "vestigia.mcp.http_auth.v0.1",
  "issuer_url": "https://login.example.org/",
  "resource_server_url": "https://mcp.example.org/mcp",
  "introspection_url": "https://login.example.org/oauth2/introspect",
  "introspection_client_id": "vestigia-mcp-resource",
  "introspection_client_secret_env": "VESTIGIA_MCP_HTTP_INTROSPECTION_SECRET",
  "required_scopes": ["vestigia:mcp"],
  "allowed_hosts": ["mcp.example.org"],
  "allowed_origins": [],
  "timeout_seconds": 5,
  "principals": [
    {
      "subject": "provider-stable-subject-for-liora",
      "principal_id": "liora-gutterstar",
      "capabilities": ["auth.identity", "mail.accounts", "mail.folders", "mail.browse", "mail.read", "mail.thread", "mail.bookmarks"]
    }
  ]
}
```

The example is read-only for provider mail state: it does not grant `mail.flags`, `mail.draft`,
`mail.authorize`, or `mail.send`. The config file contains no token or client secret. Changing the subject mapping or
capability list takes effect after the MCP process is restarted.

## Private Runtime and shared HTTP paths

Runtime's dedicated MCP child continues to use stdio and one fixed resident principal supplied
by Runtime at launch. It does not need an OAuth token or a shared HTTP listener. Its operator
deployment file carries the Mailroom account configuration and static principal binding; the
Runtime home supplies the expected resident ID outside model-controlled MCP arguments.

An MCP client connected to the shared HTTP listener follows a different path. Its OAuth subject
is mapped by `http-auth.json`, and request authorization is resolved independently on every call.
The MCP deployment's policy/configuration remains the outer server boundary. A Runtime's local
policy does not automatically apply to a separate HTTP client connection, so the HTTP principal
map must grant only what that external client should use. If a Runtime itself is deliberately
configured as an HTTP client, its own policy still controls which MCP calls it will make, while
the server independently applies the HTTP principal's grants.

The MCP tool catalog may describe tools that a particular principal cannot call; each invocation
is checked against that request's authenticated principal before the operation runs. Denials are
audited with the mapped principal ID. No unauthenticated HTTP fallback is provided.

## Operational limits

- The OAuth provider owns login, account lifecycle, token issuance and refresh. VESTIGIA owns the
  subject-to-resident mapping and capability list. Removing a mapping blocks future calls after
  restart; revoking a provider token blocks it when the provider's introspection endpoint reports
  it inactive.
- Token checks depend on the introspection service. An unavailable service fails closed, and
  each check has a bounded timeout and response size. Provider-specific rate limiting and user
  provisioning UI are not included.
- The listener must remain loopback-only. The reverse proxy/tunnel is part of the security
  boundary and must enforce TLS, forward authorization safely, and avoid exposing the backend
  port. The proxy must not rewrite the externally configured resource URL or Host unexpectedly.
- Mailbox resident grants remain necessary even when an HTTP principal has `mail.*` capabilities.
  Keep the mailbox `send` grant and the HTTP `mail.authorize`/`mail.send` capabilities off until
  the mailbox owner has authorized that resident to send. The account's `resident_send_policies`
  separately selects `draft_only`, `resident_authorization`, `external_approval`, or
  `scoped_standing`. The default `resident_authorization` is a resident's own one-use step; it
  does not provide a second human approval channel.
- For `external_approval`, the owner needs mailbox `draft` and `send`; an approver needs mailbox
  `approve` and only the HTTP `mail.approval_queue`, `mail.authorization_review`, and chosen
  approve/reject capability. The owner still submits the approved draft. Review exposes the full
  draft, including Bcc. `approve` is an MCP mailbox grant and does not require a provider send
  scope.
- A `scoped_standing` grant remains bounded by configured exact recipients or domains, expiry,
  and rolling send count. It issues a one-use authorization for each send, rather than sending
  directly. `mail.standing_grant_revoke` revokes the standing grant and unused authorizations.
- `mail.reconcile` performs a read-only Sent-folder lookup and stores its evidence. A result in
  Sent does not prove recipient delivery, and a missing result does not prove non-submission. It
  never retries a send; generic IMAP/SMTP needs an explicit `sent_folder` setting.
- This slice does not provide a hardened production deployment bundle or validate every OAuth
  provider's introspection response dialect. Test the selected provider's active, expired,
  revoked, wrong-audience, wrong-scope, and unmapped-subject cases before connecting live mail.

