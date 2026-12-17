from __future__ import annotations

from typing import Any

from .bells import PURPOSES, RETRIEVAL_POLICIES, SCHEDULE_KINDS, STRENGTHS
from .capabilities import object_schema


S = lambda **extra: {"type": "string", **extra}
I = lambda **extra: {"type": "integer", **extra}
B = lambda **extra: {"type": "boolean", **extra}
A = lambda items=None, **extra: {"type": "array", "items": items or {}, **extra}
O = lambda **extra: {"type": "object", **extra}

AFTER = S(enum=["continue", "finish"])
REF = S(minLength=1, maxLength=500)
ID = S(minLength=3, maxLength=200)
LIMIT_200 = I(minimum=1, maximum=200)
LIMIT_100 = I(minimum=1, maximum=100)
TOKEN_LIMIT = I(minimum=100, maximum=12000)


RENDER_OPTIONS = {
    "output_format": S(enum=["png", "jpeg", "webp", "gif"]),
    "frame_count": I(minimum=2, maximum=16),
    "frame_duration_ms": I(minimum=20, maximum=2000),
    "size": S(maxLength=40),
    "quality": S(enum=["auto", "low", "medium", "high", "standard", "hd"]),
    "complexity": S(enum=["low", "medium", "high"]),
}
BRIEF_FIELDS = {
    "subject": S(minLength=1, maxLength=4000), "scene": S(maxLength=4000),
    "motion": S(minLength=1, maxLength=4000), "camera": S(maxLength=4000),
    "loop": S(maxLength=4000),
    "invariants": A(S(minLength=1, maxLength=500), maxItems=16),
    "reference_ids": A(ID, maxItems=16),
    "beats": A(object_schema({"description": S(minLength=1, maxLength=1000),
                                "frames": I(minimum=1, maximum=16)}, required=("description", "frames")), maxItems=16),
}


GROUPS: dict[str, str] = {
    **{name: "browse" for name in (
        "list", "search", "read", "continue", "stat", "bookmark",
        "object.list", "object.search", "object.stat", "object.inspect",
        "object.history", "object.provenance", "search.session",
    )},
    "discord.attachment.inspect": "attachments",
    **{name: "pictures" for name in (
        "image.inspect", "image.generate", "image.edit", "image.history",
        "image.drawer", "image.review", "image.share",
        "gif.plan", "gif.revise", "gif.show", "gif.list", "gif.render", "gif.inspect",
    )},
    **{name: "attention" for name in ("attention.tray", "retrieval.inspect")},
    **{name: "context" for name in (
        "context.control", "source.visibility", "resident.control",
        "source.listening", "connection.panel", "connection.control", "discord.react",
    )},
    "voice.invitation.respond": "voice",
    "voice.session.stop": "voice",
    **{name: "editing" for name in ("file.diff", "file.write", "file.patch")},
    **{name: "evidence" for name in (
        "bookmark.add", "bookmark.list", "bookmark.open", "bookmark.remove",
        "receipt.list", "receipt.inspect", "receipt.pin", "receipt.unpin",
        "next_step",
    )},
    **{name: "memory-notes" for name in (
        "memory.search", "memory.read", "memory.history", "memory.provenance",
        "memory.queue_for_review", "note.append", "note.read", "note.search",
        "note.release",
    )},
    "memory.experiment": "memory-experiments",
    **{name: "work" for name in (
        "activity.status", "activity.note", "jobs.list", "jobs.inspect",
        "jobs.create", "jobs.step", "jobs.chalkboard", "jobs.receipts",
        "jobs.pause", "jobs.resume", "jobs.cancel", "tool.run",
    )},
    **{name: "curation" for name in (
        "curation.review_now", "curation.configure", "curation.reflections",
        "curation.list", "curation.inspect", "curation.history",
    )},
    **{name: "identity" for name in (
        "identity.history", "identity.compare", "identity.provenance",
    )},
    **{name: "house-control" for name in (
        "capabilities", "help", "pending", "status",
    )},
    "bell.draft": "bells",
    "bell.control": "bells",
    **{name: "bells" for name in (
        "bell.runs.list", "bell.run.inspect", "bell.run.replay", "bell.policy.preview",
        "bell.rehearse",
    )},
}


FIELDS: dict[str, tuple[dict[str, Any], tuple[str, ...]]] = {
    "gif.plan": ({"brief": object_schema(BRIEF_FIELDS, required=("subject", "motion")),
                  "render": object_schema(RENDER_OPTIONS)}, ("brief",)),
    "gif.revise": ({"recipe_id": ID, "change_note": S(minLength=1, maxLength=4000),
                    "changes": object_schema({"brief": object_schema(BRIEF_FIELDS),
                                               "render": object_schema(RENDER_OPTIONS)})},
                   ("recipe_id", "change_note", "changes")),
    "gif.show": ({"recipe_id": ID}, ("recipe_id",)),
    "gif.list": ({"limit": LIMIT_100}, ()),
    "gif.render": ({"recipe_id": ID, "count": I(minimum=1, maximum=8), "confirmed": B()}, ("recipe_id",)),
    "gif.inspect": ({"image_id": ID, "maximum": I(minimum=2, maximum=16)}, ("image_id",)),
    "list": ({"scope": S(), "limit": LIMIT_200}, ()),
    "search": ({"scope": S(), "query": S(minLength=1), "max_results": I(minimum=1, maximum=20)}, ("query",)),
    "read": ({"path": REF, "reference": REF, "bookmark_id": ID, "heading": S(), "chunk": I(minimum=0), "chunk_only": B(), "max_tokens": TOKEN_LIMIT}, ()),
    "continue": ({"cursor": ID, "max_tokens": TOKEN_LIMIT}, ("cursor",)),
    "discord.attachment.inspect": ({"attachment_id": ID}, ("attachment_id",)),
    "stat": ({"path": REF, "reference": REF}, ("path",)),
    "bookmark": ({"path": REF, "reference": REF, "heading": S(), "chunk": I(minimum=0), "max_tokens": TOKEN_LIMIT}, ("path",)),
    "object.list": ({"scope": S(), "type": S(), "limit": LIMIT_200}, ()),
    "object.search": ({"scope": S(), "query": S(minLength=1), "limit": I(minimum=1, maximum=50)}, ("query",)),
    "object.stat": ({"reference": REF, "object_id": ID, "path": REF}, ("reference",)),
    "object.inspect": ({"reference": REF, "object_id": ID, "path": REF, "heading": S(), "chunk": I(minimum=0), "max_tokens": TOKEN_LIMIT, "routes": A(S()), "question": S(), "language": S()}, ("reference",)),
    "object.history": ({"reference": REF, "object_id": ID, "limit": LIMIT_200}, ("reference",)),
    "object.provenance": ({"reference": REF, "object_id": ID}, ("reference",)),
    "file.diff": ({"path": REF, "content": S(), "expected_hash": S()}, ("path", "content")),
    "file.write": ({"path": REF, "content": S(), "expected_hash": S()}, ("path", "content")),
    "file.patch": ({"path": REF, "old": S(), "new": S(), "expected_hash": S()}, ("path", "old", "new")),
    "bookmark.add": ({"reference": REF, "object_id": ID, "path": REF, "label": S(maxLength=240), "note": S(maxLength=2000), "heading": S(), "chunk": I(minimum=0), "cursor": ID}, ("reference",)),
    "bookmark.list": ({"limit": LIMIT_200}, ()),
    "bookmark.open": ({"bookmark_id": ID, "max_tokens": TOKEN_LIMIT}, ("bookmark_id",)),
    "bookmark.remove": ({"bookmark_id": ID}, ("bookmark_id",)),
    "receipt.list": ({"limit": LIMIT_200, "pinned_only": B(), "turn_id": ID, "filter_action": S(), "status": S(), "object_id": ID, "reference": REF}, ()),
    "receipt.inspect": ({"receipt_id": ID, "reference": ID}, ("receipt_id",)),
    "receipt.pin": ({"receipt_id": ID}, ("receipt_id",)),
    "receipt.unpin": ({"receipt_id": ID}, ("receipt_id",)),
    "activity.status": ({"activity_id": ID}, ()),
    "activity.note": ({"activity_id": ID, "note": S(minLength=1, maxLength=4000)}, ("note",)),
    "identity.history": ({"limit": LIMIT_200, "path": S()}, ()),
    "identity.compare": ({"draft_id": ID, "content": S(), "path": S()}, ()),
    "identity.provenance": ({"path": S(), "limit": LIMIT_100}, ()),
    "attention.tray": ({"mode": S(enum=["list", "add", "remove", "clear"]), "reference": REF, "object_id": ID, "image_id": ID, "memory_id": ID, "path": REF, "item_id": ID, "label": S(maxLength=240), "note": S(maxLength=2000), "hours": I(minimum=1, maximum=168)}, ()),
    "search.session": ({"mode": S(enum=["start", "refine", "inspect", "close"]), "session_id": ID, "query": S(minLength=1), "scope": S(enum=["everything", "pictures", "documents", "scrolls", "memories", "recent_conversation"]), "limit": I(minimum=1, maximum=20)}, ()),
    "retrieval.inspect": ({"turn_id": ID}, ()),
    "memory.experiment": ({
        "mode": S(enum=["run", "list", "inspect", "delete"]),
        "memory_id": ID,
        "intervention": S(enum=["exclude", "replace"]),
        "replacement_memory_id": ID,
        "repetitions": I(minimum=1, maximum=3),
        "retain_context": B(),
        "experiment_id": ID,
        "limit": I(minimum=1, maximum=100),
    }, ()),
    "bell.runs.list": ({"limit": LIMIT_200, "bell_id": ID, "response_state": S()}, ()),
    "bell.run.inspect": ({"run_id": ID}, ("run_id",)),
    "bell.run.replay": ({"run_id": ID}, ("run_id",)),
    "bell.policy.preview": ({
        "bell_id": ID,
        "requested_policy": S(enum=["auto", "none", "prompt_only", "response_related", "resident_selected"]),
        "prompt": S(maxLength=4000),
        "purpose": S(maxLength=240),
        "selected_sources": A(S(), maxItems=24),
    }, ()),
    "bell.rehearse": ({
        "bell_id": ID,
        "requested_policy": S(enum=["auto", "none", "prompt_only", "response_related", "resident_selected"]),
        "prompt": S(minLength=1, maxLength=4000),
        "purpose": S(maxLength=240),
        "selected_sources": A(S(), maxItems=24),
    }, ("prompt",)),
    "context.control": ({
        "mode": S(enum=["inspect", "configure", "reset", "recompress"]),
        "prompt_budget_tokens": I(minimum=8000, maximum=100000),
        "verbatim_turns": I(minimum=2, maximum=100),
        "compression_source_turns": I(minimum=0, maximum=2000),
        "compressed_token_budget": I(minimum=0, maximum=20000),
        "retrieval_limit": I(minimum=1, maximum=200),
        "retrieval_tokens": I(minimum=0, maximum=12000),
    }, ()),
    "connection.panel": ({}, ()),
    "connection.control": ({
        "mode": S(enum=["enable", "disable"]),
        "source": S(minLength=1, maxLength=100),
    }, ("mode", "source")),
    "source.visibility": ({
        "mode": S(enum=["inspect", "allowlisted_only", "all_channel", "mentions_only", "hidden"]),
    }, ()),
    "resident.control": ({
        "mode": S(enum=["inspect", "configure", "reset"]),
        "private_image_mode": S(enum=["challenge", "quickdraw_pockets", "quickdraw_adopted"]),
        "quickdraw_pockets": A(S(minLength=1, maxLength=120), maxItems=24),
        "listening_mode": S(enum=["direct_only", "aliases", "watchlist", "all_allowlisted"]),
        "listening_aliases": A(S(minLength=1, maxLength=80), maxItems=24),
        "listening_watch_phrases": A(S(minLength=1, maxLength=80), maxItems=24),
        "listening_on_match": S(enum=["queue_only", "invite_turn"]),
        "listening_cooldown_seconds": I(minimum=0, maximum=3600),
    }, ()),
    "source.listening": ({
        "mode": S(enum=["inspect", "configure", "reset", "direct_only", "aliases", "watchlist", "all_allowlisted"]),
        "listening_mode": S(enum=["direct_only", "aliases", "watchlist", "all_allowlisted"]),
        "listening_aliases": A(S(minLength=1, maxLength=80), maxItems=24),
        "listening_watch_phrases": A(S(minLength=1, maxLength=80), maxItems=24),
        "listening_on_match": S(enum=["queue_only", "invite_turn"]),
        "listening_cooldown_seconds": I(minimum=0, maximum=3600),
    }, ()),
    "discord.react": ({
        "mode": S(enum=["add", "remove"]),
        "message_id": ID,
        "emoji": S(minLength=1, maxLength=100),
        "emoji_id": ID,
    }, ("emoji",)),
    "voice.invitation.respond": ({
        "invitation_id": ID,
        "decision": S(enum=["accept", "decline"]),
        "retain_transcript_and_room_history": B(),
    }, ("invitation_id", "decision")),
    "voice.session.stop": ({}, ()),
    "memory.search": ({"query": S(minLength=1), "limit": I(minimum=1, maximum=30)}, ("query",)),
    "memory.read": ({"memory_id": ID}, ("memory_id",)),
    "memory.history": ({"memory_id": ID}, ("memory_id",)),
    "memory.provenance": ({"memory_id": ID}, ("memory_id",)),
    "memory.queue_for_review": ({"memory_id": ID}, ("memory_id",)),
    "note.append": ({"content": S(minLength=1), "reason": S()}, ("content",)),
    "note.read": ({"note_id": ID}, ("note_id",)),
    "note.search": ({"query": S(minLength=1), "limit": I(minimum=1, maximum=20)}, ("query",)),
    "note.release": ({"note_id": ID}, ("note_id",)),
    "jobs.list": ({}, ()),
    "jobs.inspect": ({"job_id": ID, "kind": S()}, ("job_id",)),
    "jobs.create": ({"objective": S(minLength=1), "task": S(minLength=1), "allowed_actions": A(S(), minItems=1, maxItems=24), "max_operations": I(minimum=1, maximum=24), "max_private_turns": I(minimum=1, maximum=24), "expires_at": S(), "completion": S(enum=["pause_for_review", "complete"])}, ("objective", "allowed_actions")),
    "jobs.step": ({"job_id": ID, "tool": O(additionalProperties=True), "note": S()}, ("job_id", "tool")),
    "jobs.chalkboard": ({"job_id": ID, "current_step": S(), "next_step": S(), "open_questions": A(S(), maxItems=20), "important_receipts": A(ID, maxItems=20)}, ("job_id",)),
    "jobs.receipts": ({"job_id": ID, "limit": LIMIT_200}, ("job_id",)),
    "jobs.pause": ({"job_id": ID, "kind": S(), "reason": S()}, ()),
    "jobs.resume": ({"job_id": ID, "kind": S(), "reason": S()}, ()),
    "jobs.cancel": ({"job_id": ID, "kind": S(), "reason": S()}, ()),
    "curation.review_now": ({}, ()),
    "curation.configure": ({"cadence_exchanges": I(minimum=1, maximum=50)}, ()),
    "curation.reflections": ({"limit": LIMIT_100}, ()),
    "curation.list": ({"limit": LIMIT_200}, ()),
    "curation.inspect": ({"batch_id": ID, "reference": ID}, ("batch_id",)),
    "curation.history": ({"batch_id": ID, "reference": ID, "limit": LIMIT_200}, ("batch_id",)),
    "capabilities": ({"target": S(), "tool": S(), "mode": S(enum=["index", "list"]), "cursor": S(), "page_size": I(minimum=1, maximum=100)}, ()),
    "help": ({"topic": S(), "tool": S(), "cursor": S(), "page_size": I(minimum=1, maximum=100)}, ()),
    "pending": ({}, ()),
    "status": ({}, ()),
    "next_step": ({"receipt_id": ID, "reference": REF, "draft_id": ID, "job_id": ID, "bell_id": ID, "action_name": S()}, ()),
    "tool.run": ({"name": S(minLength=1), "arguments": O(additionalProperties=True)}, ("name",)),
    "image.inspect": ({"image_id": ID, "question": S(), "routes": A(S(enum=["ocr", "vision_low", "vision_high"]), minItems=1), "language": S()}, ("image_id",)),
    "image.generate": ({**RENDER_OPTIONS, "prompt": S(minLength=1), "count": I(minimum=1, maximum=8), "background": B(), "confirmed": B()}, ("prompt",)),
    "image.edit": ({**RENDER_OPTIONS, "prompt": S(minLength=1), "image_ids": A(ID, minItems=1, maxItems=8), "count": I(minimum=1, maximum=8), "background": B(), "confirmed": B()}, ("prompt", "image_ids")),
    "image.history": ({"image_id": ID, "limit": LIMIT_200, "job_limit": LIMIT_200}, ()),
    "image.drawer": ({"mode": S(enum=["browse", "search", "get", "update", "summarize", "pocket", "timeline"]), "image_id": ID, "artifact_id": ID, "query": S(), "changes": O(additionalProperties=True), "pocket": S(), "present": B(), "inspect_if_missing": B(), "include_private": B(), "limit": LIMIT_100, "alias": S(), "summary": S(), "alt_text": S(), "visible_text": A(S()), "people": A(S()), "places": A(S()), "motifs": A(S()), "moods": A(S()), "uses": A(S()), "avoid_when": A(S()), "resident_note": S(), "inherited_framing": S(), "present_resonance": S(), "adoption_state": S(), "privacy": S()}, ()),
    "image.review": ({"image_id": ID, "artifact_id": ID, "review": S(minLength=1), "decision": S(minLength=1), "reason": S()}, ("image_id", "review")),
    "image.share": ({"schema_version": S(enum=["v1", "v2"]), "mode": S(enum=["send", "preview", "prepare", "claim", "reject"]), "decision": S(enum=["claim", "reject"]), "image_id": ID, "artifact_id": ID, "confirm": B(), "reason": S(), "draft_id": ID, "expected_hash": S(), "challenge_id": ID}, ()),
}


EXAMPLES: dict[str, tuple[dict[str, Any], ...]] = {
    "gif.plan": ({"action": "gif.plan", "brief": {"subject": "Librarian cat and lantern", "motion": "Tail curls then returns to its starting pose"}, "render": {"frame_count": 9, "size": "512x512"}, "after": "continue"},),
    "gif.revise": ({"action": "gif.revise", "recipe_id": "gif_...", "change_note": "Hold the camera still", "changes": {"brief": {"camera": "locked"}}, "after": "continue"},),
    "voice.invitation.respond": (
        {"action": "voice.invitation.respond", "invitation_id": "vinvite_...",
         "decision": "accept", "retain_transcript_and_room_history": True, "after": "finish"},
        {"action": "voice.invitation.respond", "invitation_id": "vinvite_...",
         "decision": "accept", "retain_transcript_and_room_history": False, "after": "finish"},
        {"action": "voice.invitation.respond", "invitation_id": "vinvite_...",
         "decision": "decline", "after": "finish"},
    ),
    "voice.session.stop": ({"action": "voice.session.stop", "after": "finish"},),
    "capabilities": (
        {"action": "capabilities", "after": "continue"},
        {"action": "capabilities", "target": "attention.tray", "after": "continue"},
    ),
    "help": ({"action": "help", "after": "continue"},),
    "receipt.inspect": ({"action": "receipt.inspect", "receipt_id": "receipt_...", "after": "continue"},),
    "read": ({"action": "read", "path": "imports/discord/example.md", "max_tokens": 3000, "after": "continue"},),
    "continue": ({"action": "continue", "cursor": "house_cursor_...", "max_tokens": 3000, "after": "continue"},),
    "discord.attachment.inspect": (
        {"action": "discord.attachment.inspect", "attachment_id": "1234567890", "after": "continue"},
    ),
    "attention.tray": (
        {"action": "attention.tray", "mode": "list", "after": "continue"},
        {"action": "attention.tray", "mode": "add", "reference": "receipt_...", "label": "Help result to recover", "hours": 24, "after": "continue"},
    ),
    "search.session": (
        {
            "action": "search.session",
            "mode": "start",
            "query": "continuity boundaries",
            "scope": "documents",
            "after": "continue",
        },
        {
            "action": "search.session",
            "mode": "refine",
            "session_id": "search_...",
            "query": "archive consent",
            "after": "continue",
        },
    ),
    "memory.experiment": (
        {
            "action": "memory.experiment",
            "mode": "run",
            "memory_id": "memory_...",
            "intervention": "exclude",
            "repetitions": 2,
            "after": "continue",
        },
        {"action": "memory.experiment", "mode": "list", "after": "continue"},
        {"action": "memory.experiment", "mode": "inspect", "experiment_id": "experiment_...", "after": "continue"},
        {"action": "memory.experiment", "mode": "delete", "experiment_id": "experiment_...", "after": "continue"},
    ),
    "context.control": (
        {"action": "context.control", "mode": "inspect", "after": "continue"},
        {"action": "context.control", "mode": "configure", "prompt_budget_tokens": 20000, "verbatim_turns": 12, "compression_source_turns": 60, "compressed_token_budget": 3500, "retrieval_limit": 18, "retrieval_tokens": 3800, "after": "continue"},
    ),
    "connection.panel": ({"action": "connection.panel", "after": "continue"},),
    "connection.control": (
        {"action": "connection.control", "mode": "disable", "source": "<source-name-from-panel>", "after": "continue"},
        {"action": "connection.control", "mode": "enable", "source": "<source-name-from-panel>", "after": "continue"},
    ),
    "source.visibility": (
        {"action": "source.visibility", "mode": "allowlisted_only", "after": "continue"},
        {"action": "source.visibility", "mode": "all_channel", "after": "continue"},
    ),
    "resident.control": (
        {"action": "resident.control", "mode": "inspect", "after": "continue"},
        {
            "action": "resident.control",
            "mode": "configure",
            "private_image_mode": "quickdraw_pockets",
            "quickdraw_pockets": ["reaction-images"],
            "after": "continue",
        },
    ),
    "source.listening": (
        {"action": "source.listening", "mode": "inspect", "after": "continue"},
        {
            "action": "source.listening",
            "mode": "configure",
            "listening_mode": "aliases",
            "listening_aliases": ["Liora", "Gutterstar"],
            "listening_on_match": "invite_turn",
            "listening_cooldown_seconds": 20,
            "after": "continue",
        },
    ),
    "discord.react": (
        {"action": "discord.react", "mode": "add", "message_id": "1234567890", "emoji": "??", "after": "finish"},
        {"action": "discord.react", "mode": "remove", "message_id": "1234567890", "emoji": "??", "after": "finish"},
    ),
    "bookmark.add": ({"action": "bookmark.add", "reference": "doc_...", "label": "Return here", "after": "continue"},),
    "bookmark.open": ({"action": "bookmark.open", "bookmark_id": "bookmark_...", "after": "continue"},),
    "bookmark.remove": ({"action": "bookmark.remove", "bookmark_id": "bookmark_...", "after": "continue"},),
    "jobs.create": ({"action": "jobs.create", "objective": "Inspect the bell documentation", "allowed_actions": ["search", "read"], "max_operations": 4, "after": "continue"},),
    "jobs.step": ({"action": "jobs.step", "job_id": "job_...", "tool": {"action": "search", "query": "bell interval"}, "after": "continue"},),
    "jobs.pause": ({"action": "jobs.pause", "job_id": "job_...", "after": "continue"},),
    "jobs.resume": ({"action": "jobs.resume", "job_id": "job_...", "after": "continue"},),
    "jobs.cancel": ({"action": "jobs.cancel", "job_id": "job_...", "after": "continue"},),
    "object.inspect": ({"action": "object.inspect", "reference": "doc_...", "after": "continue"},),
    "curation.inspect": ({"action": "curation.inspect", "batch_id": "batch_...", "after": "continue"},),
    "identity.history": ({"action": "identity.history", "limit": 20, "after": "continue"},),
    "next_step": ({"action": "next_step", "receipt_id": "receipt_...", "after": "continue"},),
    "image.share": (
        {
            "action": "image.share",
            "schema_version": "v2",
            "mode": "send",
            "image_id": "img_...",
            "after": "finish",
        },
        {
            "action": "image.share",
            "schema_version": "v2",
            "mode": "send",
            "image_id": "img_private_...",
            "confirm": True,
            "challenge_id": "ch_...",
            "after": "finish",
        },
        {
            "action": "image.share",
            "schema_version": "v1",
            "mode": "prepare",
            "image_id": "img_...",
            "reason": "high-assurance handoff",
            "after": "continue",
        },
    ),
}


RELATED: dict[str, tuple[str, ...]] = {
    "capabilities": ("help", "next_step", "receipt.inspect"),
    "help": ("capabilities", "next_step"),
    "receipt.inspect": ("receipt.pin", "next_step", "attention.tray"),
    "attention.tray": ("search.session", "receipt.inspect"),
    "memory.experiment": ("retrieval.inspect", "memory.provenance", "receipt.inspect"),
    "context.control": ("source.visibility", "source.listening", "retrieval.inspect"),
    "connection.panel": ("connection.control", "context.control", "source.visibility"),
    "connection.control": ("connection.panel", "context.control"),
    "source.visibility": ("context.control", "source.listening"),
    "resident.control": ("source.listening", "image.drawer", "image.share"),
    "source.listening": ("resident.control", "source.visibility"),
    "discord.react": ("image.drawer",),
    "discord.attachment.inspect": ("read", "continue", "bookmark.add"),
    "voice.invitation.respond": ("discord.react",),
    "voice.session.stop": ("voice.invitation.respond",),
    "bookmark.add": ("bookmark.open", "bookmark.remove"),
    "jobs.create": ("jobs.step", "jobs.inspect", "jobs.cancel"),
    "image.drawer": ("image.inspect", "image.share"),
    "image.share": ("image.drawer", "receipt.inspect"),
    "bell.draft": ("bell.control", "next_step"),
    "bell.control": ("bell.draft", "next_step"),
    "bell.runs.list": ("bell.run.inspect", "bell.policy.preview"),
    "bell.run.inspect": ("bell.run.replay", "bell.runs.list"),
    "bell.run.replay": ("bell.run.inspect",),
    "bell.policy.preview": ("bell.runs.list",),
}


def contract_for(name: str) -> dict[str, Any]:
    from .bootstrap import bootstrap_runtime
    from .composition import apply_contract_contributions

    bootstrap_runtime()
    fields, required = FIELDS[name]
    examples = EXAMPLES.get(name)
    fields, required, examples, group, related = apply_contract_contributions(
        name,
        fields,
        required,
        examples,
        GROUPS.get(name, "other"),
        RELATED.get(name, ()),
    )
    properties = {
        "action": {"type": "string", "const": name},
        "after": AFTER,
        **fields,
    }
    schema = object_schema(
        properties,
        required=("action", *required),
        additional=False,
        description=f"Executable input contract for {name}.",
    )
    if name == "image.share":
        schema["confirm"] = "required only for private send or legacy claim"
    if examples is None:
        payload: dict[str, Any] = {"action": name, "after": "continue"}
        for field in required:
            payload[field] = _sample(properties[field], field)
        examples = (payload,)
    return {
        "input_schema": schema,
        "example_envelopes": examples,
        "group": group,
        "related_actions": related,
    }


def bell_contracts() -> tuple[dict[str, Any], dict[str, Any]]:
    schedule_description = (
        "Match schedule_kind: once uses {at: ISO-8601 timestamp with offset}; "
        "interval uses {seconds: integer >= 3600, anchor?: ISO-8601 timestamp}; "
        "daily uses {time: HH:MM}; weekly uses {time: HH:MM, weekdays: [0..6]}, "
        "where 0 is Monday. One-shot bells use at, not in_seconds."
    )
    schedule_fields = {
        "at": S(minLength=1), "seconds": I(minimum=3600),
        "anchor": S(minLength=1), "time": S(minLength=1),
        "weekdays": A(I(minimum=0, maximum=6), minItems=1),
    }
    schedule_schema = O(properties=schedule_fields, additionalProperties=True,
                        description=schedule_description)
    schedule_conditions = []
    for kind, required_fields in (
        ("once", ["at"]), ("interval", ["seconds"]),
        ("daily", ["time"]), ("weekly", ["time", "weekdays"]),
    ):
        schedule_conditions.append({
            "if": {"properties": {"schedule_kind": {"const": kind}}, "required": ["schedule_kind"]},
            "then": {"type": "object", "properties": {
                "schedule": {"type": "object", "required": required_fields}
            }},
        })
    draft_schema = object_schema(
        {
            "title": S(minLength=1),
            "purpose": S(enum=sorted(PURPOSES)),
            "prompt": S(minLength=1),
            "schedule_kind": S(enum=sorted(SCHEDULE_KINDS)),
            "schedule": schedule_schema,
            "timezone": S(),
            "strength": S(enum=sorted(STRENGTHS)),
            "quiet_start": S(),
            "quiet_end": S(),
            "no_response_required": B(),
            "choose_nothing": B(),
            "expires_at": S(),
            "retrieval_policy": S(enum=sorted(RETRIEVAL_POLICIES)),
            "reason": S(),
        },
        required=("title", "purpose", "prompt", "schedule_kind", "schedule"),
        additional=False,
        all_of=schedule_conditions,
        description="Resident-authored bell preview. It does not activate until claimed.",
    )
    control_schema = object_schema(
        {
            "draft_id": ID,
            "bell_id": ID,
            "action": S(enum=["claim", "reject", "pause", "resume", "delete", "defer", "revise"]),
            "expected_hash": S(),
            "until": S(),
            "reason": S(),
            "title": S(),
            "purpose": S(enum=sorted(PURPOSES)),
            "prompt": S(),
            "schedule_kind": S(enum=sorted(SCHEDULE_KINDS)),
            "schedule": schedule_schema,
            "timezone": S(),
            "quiet_start": S(),
            "quiet_end": S(),
            "strength": S(enum=sorted(STRENGTHS)),
            "no_response_required": B(),
            "choose_nothing": B(),
            "expires_at": S(),
        },
        required=("action",),
        additional=False,
        description="Claim/reject a bell draft or control an existing fired-bell record.",
    )
    return (
        {
            "input_schema": draft_schema,
            "example_envelopes": (
                {
                    "title": "Three-hour pulse",
                    "purpose": "look_around",
                    "prompt": "Notice what wants attention, or choose nothing.",
                    "schedule_kind": "interval",
                    "schedule": {"seconds": 10800},
                    "timezone": "America/Chicago",
                },
                {
                    "title": "One-shot example (choose a future time)",
                    "purpose": "look_around",
                    "prompt": "Notice what wants attention, or choose nothing.",
                    "schedule_kind": "once",
                    "schedule": {"at": "2099-12-02T18:00:00-06:00"},
                    "timezone": "America/Chicago",
                },
            ),
            "group": "bells",
            "related_actions": ("bell.control", "next_step"),
        },
        {
            "input_schema": control_schema,
            "example_envelopes": (
                {
                    "draft_id": "bell_draft_...",
                    "action": "claim",
                    "expected_hash": "...",
                },
                {"bell_id": "bell_...", "action": "pause"},
            ),
            "group": "bells",
            "related_actions": ("bell.draft", "next_step"),
        },
    )


def _sample(schema: dict[str, Any], field: str) -> Any:
    if "enum" in schema:
        return schema["enum"][0]
    kind = schema.get("type")
    if kind == "string":
        if field.endswith("_id"):
            return f"{field[:-3]}_..."
        return "example"
    if kind == "integer":
        return max(1, int(schema.get("minimum", 1)))
    if kind == "boolean":
        return True
    if kind == "array":
        return [_sample(schema.get("items", {}), field)]
    if kind == "object":
        return {}
    return None

