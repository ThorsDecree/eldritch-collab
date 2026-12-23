# Architecture

## Purpose

VESTIGIA MCP is a capability broker, not a second continuity runtime and not a generic desktop
remote-control daemon.

It should let different deployments perceive and eventually prepare or perform bounded actions
through one stable semantic boundary while preserving identity, consent, provenance, and
platform-specific meaning.

## Core flow

```text
MCP host / resident deployment
          |
          v
+----------------------+       +------------------+
| VESTIGIA MCP server  |------>| append-only-ish  |
|                      |       | audit JSONL      |
| capability registry  |       +------------------+
| policy engine        |
| adapter boundary     |
+----------+-----------+
           |
     +-----+----------------------+-------------------+
     |                            |                   |
 Archive + mounts          Runtime router       Social adapters
 live + snapshot           named houses         Discord / browser / ...
```

The MCP protocol provides discovery and invocation. VESTIGIA provides jurisdiction.

## Effect classes

Every capability has an effect class independent of how harmless its name sounds.

### PERCEIVE

Reads state without intentionally mutating the target system.

Examples:

- `archive.read_text`
- `archive.diff`
- `runtime.search_memory`
- `social.read_thread`

### PREPARE

Creates reversible or staged working state that is not yet the final external consequence.

Examples:

- `social.draft_reply`
- `social.stage_reply`
- `media.prepare_crop`

### ACT

Mutates canonical state or causes an external consequence.

Examples:

- `social.publish_reply`
- `archive.append_note`
- `filesystem.move`

The ACT lanes are limited to explicitly allowlisted, non-outward Runtime-local mutations and
two-phase canonical Archive text promotion beneath deployment-granted prefixes. External-platform
mutation remains absent.

## Policy invariant

Tool registration is not authorization.

A callable handler must still pass the live policy engine. Unknown capability names are denied.
`VESTIGIA_MCP_RUNTIME_WRITE_ACTIONS` supplies the first deployment-specific named grant and is
intersected with Runtime's live executable contract at final dispatch. Private Runtime stdio
Mailroom uses a fixed resident principal checked at child launch. Shared Streamable HTTP uses
OAuth token introspection and maps each verified subject to a request-scoped resident and
capability ceiling. That ceiling intersects with deployment policy and, for mail, per-mailbox
resident grants. The Runtime-to-MCP child binding is checked outside model tool arguments. Broader
principal, target, authority-epoch, and effect-class grants remain future Keyring work.

Streamable HTTP is an optional OAuth resource server, not an authorization server. An external
OAuth provider owns user login and token issuance; the MCP deployment owns the provider subject
mapping and per-principal capabilities. The server listens on loopback and expects a trusted TLS
proxy or tunnel for remote clients. See [Shared MCP HTTP authentication](HTTP_AUTH.md).

`VESTIGIA_MCP_ARCHIVE_WRITE_PREFIXES` independently grants canonical text and directory targets. Promotion
also requires a durable proposal digest and a still-matching captured base hash. Registering the
tool or staging content does not itself grant promotion authority.

## Archive source model

The first adapter gives semantic names to two different sources:

- `live`: an immediately-current unpacked directory.
- `snapshot`: the latest stable snapshot, as a directory or ZIP.

The adapter never extracts the ZIP and never writes the snapshot. Read comparison is by relative
path plus SHA-256 content digest so same-size changes are not missed. A separate mutation store
may atomically create or replace bounded UTF-8 text in the unpacked live Archive only after the
two-phase promotion checks described in `CANONICAL_ARCHIVE_WRITES.md`.

Long Archive list, text-read, and literal-search results use opaque cursors bound to source,
query, offset, and result/file digests. Continuing a changed view fails stale rather than mixing
evidence from different states.

Named mounts are a parallel sensory namespace for operator-configured directories outside the
Archive. A mount ID resolves server-side to an absolute root; clients provide only relative
paths. Mounts are read-only and never inherit canonical Archive semantics.

## Optional modules and GameTable

Optional modules are bounded applications, not a back door around MCP policy. A disabled module
registers no tools and contributes no executable capability. An enabled module owns only its
explicit non-canonical state under MCP state, and its tools remain in the same audited policy and
effect-class surface as first-party tools.

GameTable is the first reference module. It owns an SQLite-backed event/state store for
hidden-information tabletop games; MCP provides tool transport and coarse receipts. GameTable
profiles define table flow and state shape, not a card/rules oracle. Public and seat-filtered
views are produced by the store; neither Archive nor Runtime is used as a shared game database.
See `GAMETABLE.md`.

The server is intentionally honest about cost: a full `archive.diff` hashes the files it
compares. Caching can be added later, but a stale hidden cache should not masquerade as the
current Archive.

## MCP transport

Local desktop integration starts with stdio. The host launches the server as a subprocess and
owns stdin/stdout.

Streamable HTTP is reserved for deployments that actually need a network boundary. Remote
exposure must not be enabled merely for convenience; authentication, origin/host controls,
and deployment grants become mandatory at that point.

## Runtime relationship

The existing Runtime invariant remains load-bearing:

```text
Interface -> normalized message -> continuity core -> provider -> normalized response
```

An MCP Runtime adapter must call supported Runtime/core interfaces. It must not reach around the
continuity core to assemble identity, retrieve private memory, mutate continuity, or invoke a
provider behind the Runtime's back.

The optional Runtime registry maps stable IDs to independent Homes, env files, and write-action
grants. One ID is explicit default. Routing changes transport selection, not Runtime-owned
capability meaning or HousePort authority.

## State

MCP-owned state belongs under `VESTIGIA_MCP_STATE_DIR`, outside Archive roots.

The initial audit ledger is JSONL for legibility and easy inspection. It is a receipt log, not
a cryptographic tamper-evident ledger. A future SQLite/event model can replace it without
changing the adapter contract.

