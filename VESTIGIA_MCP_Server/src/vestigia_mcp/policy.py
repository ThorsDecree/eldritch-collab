from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class EffectClass(StrEnum):
    PERCEIVE = "perceive"
    PREPARE = "prepare"
    ACT = "act"


class Decision(StrEnum):
    ALLOW = "allow"
    CONFIRM = "confirm"
    DENY = "deny"


@dataclass(frozen=True)
class Capability:
    name: str
    effect: EffectClass
    default: Decision
    description: str


DEFAULT_CAPABILITIES: tuple[Capability, ...] = (
    Capability("auth.identity", EffectClass.PERCEIVE, Decision.ALLOW, "Inspect the authenticated principal bound to this request."),
    Capability("mail.accounts", EffectClass.PERCEIVE, Decision.ALLOW, "List configured mail accounts and grants."),
    Capability("mail.folders", EffectClass.PERCEIVE, Decision.ALLOW, "List mailbox folders or labels."),
    Capability("mail.browse", EffectClass.PERCEIVE, Decision.ALLOW, "Browse and search mail."),
    Capability("mail.read", EffectClass.PERCEIVE, Decision.ALLOW, "Read one bounded mail message page."),
    Capability("mail.thread", EffectClass.PERCEIVE, Decision.ALLOW, "Browse a provider-supported email thread."),
    Capability("mail.flags", EffectClass.ACT, Decision.ALLOW, "Update the read status of a message."),
    Capability("mail.bookmarks", EffectClass.PREPARE, Decision.ALLOW, "Save or list mail bookmarks."),
    Capability("mail.draft", EffectClass.PREPARE, Decision.ALLOW, "Create or inspect a local mail draft."),
    Capability("mail.authorize", EffectClass.ACT, Decision.ALLOW, "Create a one-use authorization under the resident's configured mail policy."),
    Capability("mail.authorizations", EffectClass.PERCEIVE, Decision.ALLOW, "Inspect one-use send authorizations for an allowed mailbox."),
    Capability("mail.authorization_revoke", EffectClass.ACT, Decision.ALLOW, "Revoke an unused one-use send authorization."),
    Capability("mail.authorization_policy", EffectClass.PERCEIVE, Decision.ALLOW, "Inspect the resident's active send authorization mode and limits."),
    Capability("mail.standing_grant_revoke", EffectClass.ACT, Decision.ALLOW, "Revoke this resident's scoped standing mail grant."),
    Capability("mail.approval_queue", EffectClass.PERCEIVE, Decision.ALLOW, "List exact-draft send requests awaiting this resident's approval."),
    Capability("mail.authorization_review", EffectClass.PERCEIVE, Decision.ALLOW, "Inspect the full exact draft before making an approval decision."),
    Capability("mail.authorization_approve", EffectClass.ACT, Decision.ALLOW, "Approve one exact-draft send request as a separately authorized resident."),
    Capability("mail.authorization_reject", EffectClass.ACT, Decision.ALLOW, "Reject one exact-draft send request as a separately authorized resident."),
    Capability("mail.send", EffectClass.ACT, Decision.ALLOW, "Submit one explicitly selected draft revision."),
    Capability("mail.reconcile", EffectClass.PREPARE, Decision.ALLOW, "Record a read-only provider Sent lookup without retrying a submission."),
    Capability(
        "archive.status",
        EffectClass.PERCEIVE,
        Decision.ALLOW,
        "Inspect configured Archive sources and their basic metadata.",
    ),
    Capability(
        "archive.list",
        EffectClass.PERCEIVE,
        Decision.ALLOW,
        "List relative files in a configured Archive source.",
    ),
    Capability(
        "archive.read_text",
        EffectClass.PERCEIVE,
        Decision.ALLOW,
        "Read one bounded UTF-8 text file from a configured Archive source.",
    ),
    Capability(
        "archive.read_bytes",
        EffectClass.PERCEIVE,
        Decision.ALLOW,
        "Read one bounded base64 byte page from a configured Archive source.",
    ),
    Capability(
        "archive.read_media",
        EffectClass.PERCEIVE,
        Decision.ALLOW,
        "Read one bounded, signature-checked raster image from an Archive source.",
    ),
    Capability(
        "archive.search_text",
        EffectClass.PERCEIVE,
        Decision.ALLOW,
        "Search bounded UTF-8 Archive text literally and return line-level evidence.",
    ),
    Capability(
        "archive.diff",
        EffectClass.PERCEIVE,
        Decision.ALLOW,
        "Compare live and snapshot Archive content by relative path and SHA-256.",
    ),
    Capability(
        "archive.diff_detail",
        EffectClass.PERCEIVE,
        Decision.ALLOW,
        "Compare one live/snapshot Archive path by size and SHA-256 without hashing unrelated files.",
    ),
    Capability(
        "archive.registry_status",
        EffectClass.PERCEIVE,
        Decision.ALLOW,
        "Inspect canonical house_index registry targets against the selected Archive source.",
    ),
    Capability(
        "archive.health",
        EffectClass.PERCEIVE,
        Decision.ALLOW,
        "Inspect mechanical Archive health, local links, normalization ambiguity, and routing coverage candidates.",
    ),
    Capability(
        "archive.write_capabilities",
        EffectClass.PERCEIVE,
        Decision.ALLOW,
        "Inspect the deployment-scoped canonical Archive text-write boundary.",
    ),
    Capability(
        "archive.stage_text",
        EffectClass.PREPARE,
        Decision.ALLOW,
        "Create a durable MCP-owned text proposal without changing the canonical Archive.",
    ),
    Capability(
        "archive.stage_porchlight",
        EffectClass.PREPARE,
        Decision.ALLOW,
        "Stage a searchable Porchlight warm snapshot without changing the canonical Archive.",
    ),
    Capability(
        "archive.share_porchlight",
        EffectClass.ACT,
        Decision.ALLOW,
        "Directly share an explicitly selected Porchlight capture into the canonical Archive.",
    ),
    Capability(
        "archive.stage_directory",
        EffectClass.PREPARE,
        Decision.ALLOW,
        "Create a durable MCP-owned directory proposal without changing the canonical Archive.",
    ),
    Capability(
        "archive.stage_list",
        EffectClass.PERCEIVE,
        Decision.ALLOW,
        "List bounded metadata for durable canonical Archive proposals.",
    ),
    Capability(
        "archive.stage_inspect",
        EffectClass.PERCEIVE,
        Decision.ALLOW,
        "Inspect and revalidate one canonical Archive proposal.",
    ),
    Capability(
        "archive.stage_discard",
        EffectClass.PREPARE,
        Decision.ALLOW,
        "Discard an unpromoted canonical Archive proposal without changing the Archive.",
    ),
    Capability(
        "archive.promote",
        EffectClass.ACT,
        Decision.ALLOW,
        "Atomically promote one digest-bound proposal after revalidating path and base hash.",
    ),
    Capability(
        "archive.promote_directory",
        EffectClass.ACT,
        Decision.ALLOW,
        "Promote one digest-bound directory proposal after revalidating every planned path.",
    ),
    Capability(
        "mount.status",
        EffectClass.PERCEIVE,
        Decision.ALLOW,
        "Inspect operator-configured named read-only filesystem mounts.",
    ),
    Capability(
        "mount.list",
        EffectClass.PERCEIVE,
        Decision.ALLOW,
        "List paged relative paths inside one named read-only mount.",
    ),
    Capability(
        "mount.read_text",
        EffectClass.PERCEIVE,
        Decision.ALLOW,
        "Read one paged UTF-8 text file inside a named read-only mount.",
    ),
    Capability(
        "mount.read_media",
        EffectClass.PERCEIVE,
        Decision.ALLOW,
        "Read one bounded raster image inside a named read-only mount.",
    ),
    Capability(
        "mount.search_text",
        EffectClass.PERCEIVE,
        Decision.ALLOW,
        "Search paged literal text evidence inside a named read-only mount.",
    ),
    Capability(
        "sense.list",
        EffectClass.PERCEIVE,
        Decision.ALLOW,
        "List bounded declarative sense-organ manifests.",
    ),
    Capability(
        "sense.show",
        EffectClass.PERCEIVE,
        Decision.ALLOW,
        "Inspect one sense-organ manifest and its declared perception boundary.",
    ),
    Capability(
        "sense.can_perceive",
        EffectClass.PERCEIVE,
        Decision.ALLOW,
        "Check whether an explicitly requested sense-organ capture fits its declared scope.",
    ),
    Capability(
        "gramophone.register", EffectClass.PREPARE, Decision.ALLOW,
        "Catalog one explicitly selected live Archive audio track.",
    ),
    Capability(
        "gramophone.list", EffectClass.PERCEIVE, Decision.ALLOW,
        "List bounded Gramophone track metadata.",
    ),
    Capability(
        "gramophone.track", EffectClass.PERCEIVE, Decision.ALLOW,
        "Inspect metadata for one Gramophone track.",
    ),
    Capability(
        "gramophone.inspect", EffectClass.PERCEIVE, Decision.ALLOW,
        "Measure a bounded passage of an unchanged cataloged track.",
    ),
    Capability(
        "gramophone.rhythm", EffectClass.PERCEIVE, Decision.ALLOW,
        "Estimate energy attacks and periodicities in an unchanged cataloged passage.",
    ),
    Capability(
        "gramophone.pocket", EffectClass.PERCEIVE, Decision.ALLOW,
        "Compare a passage's energy attacks with an explicit timing grid.",
    ),
    Capability(
        "gramophone.stereo", EffectClass.PERCEIVE, Decision.ALLOW,
        "Measure channel energy and mid/side relationships in a bounded passage.",
    ),
    Capability(
        "gramophone.harmony", EffectClass.PERCEIVE, Decision.ALLOW,
        "Estimate pitch-class energy and tentative triad matches in a bounded passage.",
    ),
    Capability(
        "gramophone.pitch", EffectClass.PERCEIVE, Decision.ALLOW,
        "Estimate bounded periodicity and pitch candidates without identifying voices.",
    ),
    Capability(
        "gramophone.pitch_chart", EffectClass.PERCEIVE, Decision.ALLOW,
        "Render bounded pitch candidates as a provenance-labeled image.",
    ),
    Capability(
        "gramophone.spectrogram", EffectClass.PERCEIVE, Decision.ALLOW,
        "Render a bounded passage of an unchanged cataloged track as an image.",
    ),
    Capability(
        "lanternslide.status",
        EffectClass.PERCEIVE,
        Decision.ALLOW,
        "Inspect the bounded Lanternslide catalog scan state without reading image payloads.",
    ),
    Capability(
        "lanternslide.scan",
        EffectClass.PREPARE,
        Decision.ALLOW,
        "Scan bounded Archive image metadata into an MCP-owned resumable Lanternslide catalog.",
    ),
    Capability(
        "lanternslide.find",
        EffectClass.PERCEIVE,
        Decision.ALLOW,
        "Find cataloged images by literal path text without semantic image retrieval.",
    ),
    Capability(
        "lanternslide.deal",
        EffectClass.PERCEIVE,
        Decision.ALLOW,
        "Return a deterministic bounded random deal from the Lanternslide catalog.",
    ),
    Capability(
        "lanternslide.search", EffectClass.PERCEIVE, Decision.ALLOW,
        "Search image paths and explicitly authored annotations with bounded results.",
    ),
    Capability(
        "lanternslide.annotate", EffectClass.PREPARE, Decision.ALLOW,
        "Write a revision-checked annotation to MCP-owned local state.",
    ),
    Capability(
        "lanternslide.contact_sheet",
        EffectClass.PERCEIVE,
        Decision.ALLOW,
        "Build an in-memory PNG contact sheet from explicitly selected catalog image IDs.",
    ),
    Capability(
        "lanternslide.stage_catalog",
        EffectClass.PREPARE,
        Decision.ALLOW,
        "Stage the bounded Lanternslide JSON catalog through the canonical Archive proposal boundary.",
    ),
    Capability(
        "game.profiles",
        EffectClass.PERCEIVE,
        Decision.ALLOW,
        "Inspect installed GameTable profiles and their explicit rules-enforcement limits.",
    ),
    Capability(
        "game.status",
        EffectClass.PERCEIVE,
        Decision.ALLOW,
        "Inspect the enabled GameTable module and aggregate non-secret table state.",
    ),
    Capability(
        "game.view",
        EffectClass.PERCEIVE,
        Decision.ALLOW,
        "View a public GameTable state or a seat-filtered private projection with a valid seat token.",
    ),
    Capability(
        "game.events",
        EffectClass.PERCEIVE,
        Decision.ALLOW,
        "Read paged public GameTable events plus only the caller seat's addressed private details.",
    ),
    Capability(
        "game.create",
        EffectClass.PREPARE,
        Decision.ALLOW,
        "Create an MCP-owned GameTable lobby and one private development seat token per configured seat.",
    ),
    Capability(
        "game.load_deck",
        EffectClass.PREPARE,
        Decision.ALLOW,
        "Load one seat's private deck into a GameTable lobby with that seat's development token.",
    ),
    Capability(
        "game.start",
        EffectClass.PREPARE,
        Decision.ALLOW,
        "Start a GameTable lobby with server-side shuffle commitments and private opening hands.",
    ),
    Capability("game.mulligan", EffectClass.PREPARE, Decision.ALLOW, "Privately replace one seat's opening hand while opening hands are being resolved."),
    Capability("game.keep", EffectClass.PREPARE, Decision.ALLOW, "Mark one seat's opening hand kept; activate play when all seats have kept."),
    Capability(
        "game.act",
        EffectClass.PREPARE,
        Decision.ALLOW,
        "Apply one revision-bound, profile-limited GameTable state action as the current priority seat.",
    ),
    Capability(
        "game.pass_priority",
        EffectClass.PREPARE,
        Decision.ALLOW,
        "Pass GameTable priority with revision binding and advance the profile turn step after all pass.",
    ),
    Capability(
        "game.yield",
        EffectClass.PREPARE,
        Decision.ALLOW,
        "Record a bounded standing GameTable yield; all active seats must consent before the earliest target is advanced.",
    ),
    Capability(
        "game.shortcut_propose",
        EffectClass.PREPARE,
        Decision.ALLOW,
        "Propose one explicit current-or-next-turn GameTable shortcut for unanimous active-seat consent.",
    ),
    Capability(
        "game.shortcut_respond",
        EffectClass.PREPARE,
        Decision.ALLOW,
        "Accept or decline a pending GameTable shortcut; unanimous acceptance executes one compact state transition.",
    ),
    Capability(
        "game.concede",
        EffectClass.PREPARE,
        Decision.ALLOW,
        "Record a seat's GameTable concession without erasing game history.",
    ),
    Capability(
        "dev.capabilities",
        EffectClass.PERCEIVE,
        Decision.ALLOW,
        "Inspect the live House Mechanic contract and deployment-scoped mutation projection.",
    ),
    Capability(
        "dev.process",
        EffectClass.PERCEIVE,
        Decision.ALLOW,
        "Inspect House Mechanic service process and optional health evidence without lifecycle authority.",
    ),
    Capability(
        "dev.logs",
        EffectClass.PERCEIVE,
        Decision.ALLOW,
        "Read bounded House Mechanic process logs or durable development receipts.",
    ),
    Capability(
        "dev.call",
        EffectClass.ACT,
        Decision.ALLOW,
        "Dispatch one live-advertised, deployment-allowed House Mechanic mutation.",
    ),
    Capability(
        "daemon_bridge.status",
        EffectClass.PERCEIVE,
        Decision.ALLOW,
        "Inspect optional independent Daemon-Bridge loopback linkage and protocol health.",
    ),
    Capability(
        "daemon_bridge.residents",
        EffectClass.PERCEIVE,
        Decision.ALLOW,
        "Read the Bridge-owned public resident directory through authenticated loopback.",
    ),
    Capability(
        "daemon_bridge.capabilities",
        EffectClass.PERCEIVE,
        Decision.ALLOW,
        "Inspect the Bridge-owned external consult contract and exposed model routes.",
    ),
    Capability(
        "daemon_bridge.query",
        EffectClass.ACT,
        Decision.ALLOW,
        "Dispatch one metered private consult and save the exchange in the resident's Connections notebook.",
    ),
    Capability(
        "runtime.list",
        EffectClass.PERCEIVE,
        Decision.ALLOW,
        "List operator-named Runtime houses and their current linkage status.",
    ),
    Capability(
        "runtime.status",
        EffectClass.PERCEIVE,
        Decision.ALLOW,
        "Inspect optional VESTIGIA Runtime linkage and its read-only projection status.",
    ),
    Capability(
        "runtime.capabilities",
        EffectClass.PERCEIVE,
        Decision.ALLOW,
        "Inspect the read-only projection derived from Runtime's executable CapabilityRegistry.",
    ),
    Capability(
        "runtime.call",
        EffectClass.PERCEIVE,
        Decision.ALLOW,
        "Dispatch one Runtime capability only when Runtime itself classifies it as a safe read projection.",
    ),
    Capability(
        "runtime.write_capabilities",
        EffectClass.PERCEIVE,
        Decision.ALLOW,
        "Inspect the Runtime-local mutations explicitly granted to this MCP deployment.",
    ),
    Capability(
        "runtime.write",
        EffectClass.ACT,
        Decision.ALLOW,
        "Dispatch one explicitly granted, non-outward Runtime-local mutation.",
    ),
    Capability(
        "receipts.recent",
        EffectClass.PERCEIVE,
        Decision.ALLOW,
        "Read recent capability receipts without exposing raw tool arguments.",
    ),
    Capability(
        "receipts.trace",
        EffectClass.PERCEIVE,
        Decision.ALLOW,
        "Trace bounded MCP provenance edges by request ID without exposing raw payloads.",
    ),
    Capability(
        "audit.show",
        EffectClass.PERCEIVE,
        Decision.ALLOW,
        "Inspect one MCP audit receipt by durable event ID without treating it as memory.",
    ),
    Capability(
        "system.identity",
        EffectClass.PERCEIVE,
        Decision.ALLOW,
        "Inspect the exact MCP deployment identity, fingerprints, Archive witnesses, Runtime linkage, and qualification limits.",
    ),
    Capability(
        "house.glance",
        EffectClass.PERCEIVE,
        Decision.ALLOW,
        "Return a compact descriptive house-state digest for bells and autonomous orientation.",
    ),
    Capability(
        "house.activity_map",
        EffectClass.PERCEIVE,
        Decision.ALLOW,
        "Inspect opt-in, process-local aggregate folder retrieval counts.",
    ),
    Capability(
        "vestigia.status",
        EffectClass.PERCEIVE,
        Decision.ALLOW,
        "Inspect this deployment's version, policy surface, Archive configuration, Runtime linkage, and audit health.",
    ),
)


class PolicyDenied(PermissionError):
    pass


class PolicyEngine:
    """Small executable policy spine. Unknown capability names deny by default."""

    def __init__(self, capabilities: tuple[Capability, ...] = DEFAULT_CAPABILITIES):
        self._capabilities = {cap.name: cap for cap in capabilities}

    def capability(self, name: str) -> Capability | None:
        return self._capabilities.get(name)

    def capabilities(self) -> tuple[Capability, ...]:
        return tuple(self._capabilities[name] for name in sorted(self._capabilities))

    def require_allowed(self, name: str) -> Capability:
        capability = self.capability(name)
        if capability is None:
            raise PolicyDenied(f"Unknown capability denied: {name}")
        if capability.default is not Decision.ALLOW:
            raise PolicyDenied(
                f"Capability requires {capability.default.value}: {name}"
            )
        return capability

