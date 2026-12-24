from __future__ import annotations

import copy
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import yaml

from .utils import parse_csv


DEFAULT_CONFIG: dict[str, Any] = {
    "schema_version": "vestigia.home.v0.1",
    "resident": {
        "id": "resident",
        "name": "Resident",
        "glyph": "🏮",
    },
    "room": {
        "id": "hearth",
        "name": "Hearth",
        "active_resident_ids": ["resident"],
        "participant_ids": ["resident", "local-user"],
    },
    "interface": {
        "default": "auto",
        "cli": {"enabled": True},
        "discord": {"enabled": False},
    },
    "provider": {
        "kind": "openai",
        "api_style": "responses",
        "base_url": "",
        "prompt_cache_mode": "auto",
        "prompt_cache_scope": "",
        "max_output_tokens": 8192,
    },
    "models": {
        "default": "gpt-5-mini",
        "big": "gpt-5.6",
        "thinking": "gpt-5.6",
        "image": "gpt-image-2",
        "vision": "gpt-5-mini",
        "reasoning_effort": "medium",
        "allow_big": True,
        "allow_thinking": True,
        "auto_route_big": False,
        "auto_route_thinking": False,
    },
    "model_approval": {"enabled": False, "routes": {}},
    "first_statement": {"enabled": False, "switch_phrase": None,
                        "pre_inference_record": None},
    "context": {
        "local_file_allowlist": None,
        "show_file_receipt": False,
        "total_tokens": 20000,
        "runtime_contract_tokens": 1800,
        "identity_core_tokens": 800,
        "required_identity_files": None,
        "required_identity_tokens": 24000,
        "relationship_tokens": 1200,
        "tension_tokens": 1200,
        "retrieval_tokens": 3800,
        "attention_tray_tokens": 900,
        "breadcrumb_tokens": 500,
        "session_summary_tokens": 2000,
        "transcript_tail_tokens": 3800,
        "verbatim_turns": 12,
        "compression_source_turns": 60,
        "compressed_transcript_tokens": 3500,
        "current_message_tokens": 2000,
        "image_context_tokens": 3000,
        "capability_panel_tokens": 2200,
        "external_source_tokens": 2400,
        "external_source_max_items": 8,
        "resident_max_total_tokens": 20000,
        "resident_max_retrieval_limit": 100,
        "resident_max_retrieval_tokens": 12000,
        "resident_max_verbatim_turns": 100,
        "resident_max_compression_source_turns": 2000,
        "resident_max_compressed_transcript_tokens": 20000,
    },
    "context_sources": {
        "mcp_archive": {
            "enabled": False,
            "live_archive_root": "",
            "snapshot_archive_root": "",
            "prefix": "",
            "resident_key": "",
            "max_items": 8,
            "max_terms": 8,
            "tokens": 2200,
            "anchor_chars": 12000,
            "timeout_seconds": 30,
            "archive_text_max_bytes": 1000000,
            "write_prefixes": [],
            "deployment_env_file": "",
            "gramophone_bells_enabled": False,
            "mail_bells_enabled": False,
            "mail_bell_account": "",
        },
    },
    "bridge_consult": {
        "enabled": False,
        "allowed_residents": [],
        "token_path": "",
        "port": 8766,
        "timeout_seconds": 120,
        "max_answer_chars": 24000,
    },
    "retrieval": {
        "limit": 18,
        "transcript_tail_messages": 12,
        "include_inherited_during_orientation": True,
    },
    "memory": {
        "auto_extract_conservative_candidates": True,
        "core_hard_limit_tokens": 2000,
        "experiments": {"enabled": True},
    },
    "curation": {
        "enabled": True,
        "model_route": "default",
        "cadence_exchanges": 3,
        "batch_max_items": 8,
        "packet_tokens": 4500,
        "queue_pressure": 8,
        "memory_reoffer_seconds": 3600,
    },
    "house": {
        "enabled": True,
        "max_private_turns": 6,
        "max_tool_rounds": 5,
        "max_tool_calls": 12,
        "max_result_tokens": 6000,
        "max_file_bytes": 5000000,
        "max_write_bytes": 1000000,
        "chunk_chars": 6000,
        "receipt_context_limit": 6,
        "job_max_operations": 24,
        "attention_tray_hours": 24,
        "accessible_roots": [
            "identity",
            "imports",
            "sessions",
            "scrapbook",
            "artifacts",
            "exports",
            "workspace",
        ],
        "writable_roots": ["workspace"],
    },
    "forge": {
        "enabled": True,
        "max_steps": 6,
    },
    "traces": {
        "save_full_context": False,
        "save_prompt_hashes": True,
    },
    "images": {
        "enabled": True,
        "edits_enabled": True,
        "default_size": "auto",
        "default_quality": "auto",
        "gif_model": "gpt-image-2.6-flare",
        "gif_auto_frame_pixels": 1048576,
        "max_gif_request_pixels": 16777216,
        "max_decoded_frames": 256,
        "max_decoded_pixels": 67108864,
        "max_per_request": 2,
        "daily_limit": 20,
        "require_confirmation": False,
        "save_prompts": True,
        "preserve_inputs": True,
        "store_received": True,
        "max_input_bytes": 20000000,
        "ocr_enabled": True,
        "ocr_binary": "tesseract",
        "ocr_language": "eng",
        "ocr_page_segmentation": 6,
        "ocr_timeout_seconds": 20,
        "ocr_recipe": "direct-psm6",
        "vision_enabled": True,
        "vision_default_detail": "low",
        "job_poll_seconds": 3,
        "job_stale_seconds": 900,
    },
    "web": {
        "enabled": False,
        "allow_http": False,
        "timeout_seconds": 12,
        "max_response_bytes": 2_000_000,
        "max_readable_chars": 200_000,
        "max_redirects": 5,
        "search_max_results": 8,
        "max_sources": 250,
        "max_total_source_bytes": 250_000_000,
    },
    "research": {
        "enabled": True,
    },
    "discord": {
        "allowed_user_ids": [],
        "allowed_channel_ids": [],
        "allow_dms": True,
        "require_mention_or_reply_in_guilds": True,
        "log_rejections": False,
        "recent_messages": 10,
        "recent_max_chars": 2200,
        "ambient_visibility": "allowlisted_only",
        "listening_mode": "direct_only",
        "listening_aliases": [],
        "listening_watch_phrases": [],
        "listening_on_match": "queue_only",
        "listening_cooldown_seconds": 20,
        "max_message_chars": 1900,
        "rate_limit_user_calls": 6,
        "rate_limit_user_window": 60,
        "activity_window": False,
        "activity_poll_seconds": 2,
        "voice_invitation": {
            "enabled": False,
            "invite_channel_id": "",
            "voice_channel_id": "",
            "expires_seconds": 120,
        },
    },
    "resident_controls": {
        "allowed_private_image_modes": [
            "challenge",
            "quickdraw_pockets",
            "quickdraw_adopted",
        ],
        "allowed_listening_modes": [
            "direct_only",
            "aliases",
            "watchlist",
            "all_allowlisted",
        ],
        "allowed_listening_on_match": ["queue_only", "invite_turn"],
        "max_quickdraw_pockets": 24,
        "max_listening_terms": 24,
        "max_listening_term_length": 80,
        "min_listening_cooldown_seconds": 5,
        "max_listening_cooldown_seconds": 3600,
    },
    "bells": {
        "enabled": True,
        "poll_seconds": 30,
        "timezone": "UTC",
        "quiet_start": "22:00",
        "quiet_end": "08:00",
    },
}

PROVIDER_SECRET_NAMES = {
    "openai": "OPENAI_API_KEY",
    "anthropic": "ANTHROPIC_API_KEY",
    "gemini": "GEMINI_API_KEY",
}


def provider_secret_name(kind: Any) -> str | None:
    return PROVIDER_SECRET_NAMES.get(str(kind or "").strip().lower())


def _as_bool(value: str) -> bool:
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _as_int(value: str) -> int:
    return int(value.strip())


ENV_MAP: dict[str, tuple[str, Callable[[str], Any]]] = {
    "VESTIGIA_CONTEXT_FILE_RECEIPT": ("context.show_file_receipt", _as_bool),
    "VESTIGIA_PROVIDER": ("provider.kind", str),
    "VESTIGIA_API_STYLE": ("provider.api_style", str),
    "VESTIGIA_PROMPT_CACHE_MODE": ("provider.prompt_cache_mode", str),
    "VESTIGIA_PROMPT_CACHE_SCOPE": ("provider.prompt_cache_scope", str),
    "VESTIGIA_PROVIDER_MAX_OUTPUT_TOKENS": ("provider.max_output_tokens", _as_int),
    "OPENAI_BASE_URL": ("provider.base_url", str),
    "VESTIGIA_MODEL_DEFAULT": ("models.default", str),
    "VESTIGIA_MODEL_BIG": ("models.big", str),
    "VESTIGIA_MODEL_THINKING": ("models.thinking", str),
    "VESTIGIA_MODEL_IMAGE": ("models.image", str),
    "VESTIGIA_MODEL_VISION": ("models.vision", str),
    "VESTIGIA_REASONING_EFFORT": ("models.reasoning_effort", str),
    "VESTIGIA_ALLOW_BIG_MODEL": ("models.allow_big", _as_bool),
    "VESTIGIA_ALLOW_THINKING_MODEL": ("models.allow_thinking", _as_bool),
    "VESTIGIA_AUTO_ROUTE_BIG_MODEL": ("models.auto_route_big", _as_bool),
    "VESTIGIA_AUTO_ROUTE_THINKING_MODEL": ("models.auto_route_thinking", _as_bool),
    "VESTIGIA_CONTEXT_TOKENS": ("context.total_tokens", _as_int),
    "VESTIGIA_RUNTIME_TOKENS": ("context.runtime_contract_tokens", _as_int),
    "VESTIGIA_CORE_TOKENS": ("context.identity_core_tokens", _as_int),
    "VESTIGIA_RELATIONSHIP_TOKENS": ("context.relationship_tokens", _as_int),
    "VESTIGIA_TENSION_TOKENS": ("context.tension_tokens", _as_int),
    "VESTIGIA_RETRIEVAL_TOKENS": ("context.retrieval_tokens", _as_int),
    "VESTIGIA_ATTENTION_TRAY_TOKENS": ("context.attention_tray_tokens", _as_int),
    "VESTIGIA_SESSION_SUMMARY_TOKENS": ("context.session_summary_tokens", _as_int),
    "VESTIGIA_TRANSCRIPT_TAIL_TOKENS": ("context.transcript_tail_tokens", _as_int),
    "VESTIGIA_VERBATIM_TURNS": ("context.verbatim_turns", _as_int),
    "VESTIGIA_COMPRESSION_SOURCE_TURNS": ("context.compression_source_turns", _as_int),
    "VESTIGIA_COMPRESSED_TRANSCRIPT_TOKENS": ("context.compressed_transcript_tokens", _as_int),
    "VESTIGIA_CURRENT_MESSAGE_TOKENS": ("context.current_message_tokens", _as_int),
    "VESTIGIA_IMAGE_CONTEXT_TOKENS": ("context.image_context_tokens", _as_int),
    "VESTIGIA_CAPABILITY_PANEL_TOKENS": ("context.capability_panel_tokens", _as_int),
    "VESTIGIA_CONTEXT_EXTERNAL_SOURCE_TOKENS": ("context.external_source_tokens", _as_int),
    "VESTIGIA_CONTEXT_EXTERNAL_SOURCE_MAX_ITEMS": ("context.external_source_max_items", _as_int),
    "VESTIGIA_RESIDENT_MAX_TOTAL_TOKENS": ("context.resident_max_total_tokens", _as_int),
    "VESTIGIA_RESIDENT_MAX_RETRIEVAL_LIMIT": (
        "context.resident_max_retrieval_limit",
        _as_int,
    ),
    "VESTIGIA_RESIDENT_MAX_RETRIEVAL_TOKENS": (
        "context.resident_max_retrieval_tokens",
        _as_int,
    ),
    "VESTIGIA_RESIDENT_MAX_VERBATIM_TURNS": ("context.resident_max_verbatim_turns", _as_int),
    "VESTIGIA_RESIDENT_MAX_COMPRESSION_SOURCE_TURNS": ("context.resident_max_compression_source_turns", _as_int),
    "VESTIGIA_RESIDENT_MAX_COMPRESSED_TRANSCRIPT_TOKENS": ("context.resident_max_compressed_transcript_tokens", _as_int),
    "VESTIGIA_CONTEXT_MCP_ENABLED": ("context_sources.mcp_archive.enabled", _as_bool),
    "VESTIGIA_BRIDGE_CONSULT_ENABLED": ("bridge_consult.enabled", _as_bool),
    "VESTIGIA_BRIDGE_ALLOWED_RESIDENTS": ("bridge_consult.allowed_residents", parse_csv),
    "VESTIGIA_BRIDGE_TOKEN_PATH": ("bridge_consult.token_path", str),
    "VESTIGIA_BRIDGE_PORT": ("bridge_consult.port", _as_int),
    "VESTIGIA_BRIDGE_TIMEOUT_SECONDS": ("bridge_consult.timeout_seconds", _as_int),
    "VESTIGIA_BRIDGE_MAX_ANSWER_CHARS": ("bridge_consult.max_answer_chars", _as_int),
    "VESTIGIA_CONTEXT_MCP_LIVE_ARCHIVE_ROOT": ("context_sources.mcp_archive.live_archive_root", str),
    "VESTIGIA_CONTEXT_MCP_SNAPSHOT_ARCHIVE_ROOT": ("context_sources.mcp_archive.snapshot_archive_root", str),
    "VESTIGIA_CONTEXT_MCP_PREFIX": ("context_sources.mcp_archive.prefix", str),
    "VESTIGIA_CONTEXT_MCP_RESIDENT_KEY": ("context_sources.mcp_archive.resident_key", str),
    "VESTIGIA_CONTEXT_MCP_MAX_ITEMS": ("context_sources.mcp_archive.max_items", _as_int),
    "VESTIGIA_CONTEXT_MCP_MAX_TERMS": ("context_sources.mcp_archive.max_terms", _as_int),
    "VESTIGIA_CONTEXT_MCP_TOKENS": ("context_sources.mcp_archive.tokens", _as_int),
    "VESTIGIA_CONTEXT_MCP_ANCHOR_CHARS": ("context_sources.mcp_archive.anchor_chars", _as_int),
    "VESTIGIA_CONTEXT_MCP_TIMEOUT_SECONDS": ("context_sources.mcp_archive.timeout_seconds", _as_int),
    "VESTIGIA_CONTEXT_MCP_ARCHIVE_TEXT_MAX_BYTES": ("context_sources.mcp_archive.archive_text_max_bytes", _as_int),
    "VESTIGIA_CONTEXT_MCP_WRITE_PREFIXES": ("context_sources.mcp_archive.write_prefixes", parse_csv),
    "VESTIGIA_CONTEXT_MCP_DEPLOYMENT_ENV_FILE": ("context_sources.mcp_archive.deployment_env_file", str),
    "VESTIGIA_GRAMOPHONE_BELLS_ENABLED": ("context_sources.mcp_archive.gramophone_bells_enabled", _as_bool),
    "VESTIGIA_CONTEXT_MCP_MAIL_BELLS_ENABLED": ("context_sources.mcp_archive.mail_bells_enabled", _as_bool),
    "VESTIGIA_CONTEXT_MCP_MAIL_BELL_ACCOUNT": ("context_sources.mcp_archive.mail_bell_account", str),
    "VESTIGIA_RETRIEVAL_LIMIT": ("retrieval.limit", _as_int),
    "VESTIGIA_TRANSCRIPT_TAIL_MESSAGES": ("retrieval.transcript_tail_messages", _as_int),
    "VESTIGIA_AUTO_EXTRACT_MEMORY": ("memory.auto_extract_conservative_candidates", _as_bool),
    "VESTIGIA_CURATION_ENABLED": ("curation.enabled", _as_bool),
    "VESTIGIA_CURATION_MODEL_ROUTE": ("curation.model_route", str),
    "VESTIGIA_CURATION_CADENCE": ("curation.cadence_exchanges", _as_int),
    "VESTIGIA_CURATION_BATCH_MAX": ("curation.batch_max_items", _as_int),
    "VESTIGIA_CURATION_PACKET_TOKENS": ("curation.packet_tokens", _as_int),
    "VESTIGIA_CURATION_MEMORY_REOFFER_SECONDS": (
        "curation.memory_reoffer_seconds",
        _as_int,
    ),
    "VESTIGIA_HOUSE_ENABLED": ("house.enabled", _as_bool),
    "VESTIGIA_RESIDENT_MAX_PRIVATE_TURNS": ("house.max_private_turns", _as_int),
    "VESTIGIA_HOUSE_TOOL_ROUNDS": ("house.max_tool_rounds", _as_int),
    "VESTIGIA_RESIDENT_MAX_TOOL_CALLS": ("house.max_tool_calls", _as_int),
    "VESTIGIA_HOUSE_TOOL_CALLS": ("house.max_tool_calls", _as_int),
    "VESTIGIA_HOUSE_RESULT_TOKENS": ("house.max_result_tokens", _as_int),
    "VESTIGIA_HOUSE_MAX_FILE_BYTES": ("house.max_file_bytes", _as_int),
    "VESTIGIA_HOUSE_MAX_WRITE_BYTES": ("house.max_write_bytes", _as_int),
    "VESTIGIA_RECEIPT_CONTEXT_LIMIT": ("house.receipt_context_limit", _as_int),
    "VESTIGIA_JOB_MAX_OPERATIONS": ("house.job_max_operations", _as_int),
    "VESTIGIA_ATTENTION_TRAY_HOURS": ("house.attention_tray_hours", _as_int),
    "VESTIGIA_FORGE_ENABLED": ("forge.enabled", _as_bool),
    "VESTIGIA_FORGE_MAX_MANIFEST_STEPS": ("forge.max_steps", _as_int),
    "VESTIGIA_FORGE_MAX_STEPS": ("forge.max_steps", _as_int),
    "VESTIGIA_SAVE_FULL_CONTEXT": ("traces.save_full_context", _as_bool),
    "VESTIGIA_IMAGES_ENABLED": ("images.enabled", _as_bool),
    "VESTIGIA_IMAGE_EDITS_ENABLED": ("images.edits_enabled", _as_bool),
    "VESTIGIA_IMAGE_DEFAULT_SIZE": ("images.default_size", str),
    "VESTIGIA_IMAGE_DEFAULT_QUALITY": ("images.default_quality", str),
    "VESTIGIA_GIF_MODEL": ("images.gif_model", str),
    "VESTIGIA_GIF_MAX_REQUEST_PIXELS": ("images.max_gif_request_pixels", _as_int),
    "VESTIGIA_IMAGE_MAX_PER_REQUEST": ("images.max_per_request", _as_int),
    "VESTIGIA_IMAGE_DAILY_LIMIT": ("images.daily_limit", _as_int),
    "VESTIGIA_IMAGE_REQUIRE_CONFIRMATION": ("images.require_confirmation", _as_bool),
    "VESTIGIA_IMAGE_SAVE_PROMPTS": ("images.save_prompts", _as_bool),
    "VESTIGIA_IMAGE_PRESERVE_INPUTS": ("images.preserve_inputs", _as_bool),
    "VESTIGIA_IMAGE_STORE_RECEIVED": ("images.store_received", _as_bool),
    "VESTIGIA_IMAGE_MAX_INPUT_BYTES": ("images.max_input_bytes", _as_int),
    "VESTIGIA_OCR_ENABLED": ("images.ocr_enabled", _as_bool),
    "VESTIGIA_OCR_BINARY": ("images.ocr_binary", str),
    "VESTIGIA_OCR_LANGUAGE": ("images.ocr_language", str),
    "VESTIGIA_OCR_PAGE_SEGMENTATION": ("images.ocr_page_segmentation", _as_int),
    "VESTIGIA_OCR_TIMEOUT_SECONDS": ("images.ocr_timeout_seconds", _as_int),
    "VESTIGIA_VISION_ENABLED": ("images.vision_enabled", _as_bool),
    "VESTIGIA_VISION_DEFAULT_DETAIL": ("images.vision_default_detail", str),
    "VESTIGIA_IMAGE_JOB_POLL_SECONDS": ("images.job_poll_seconds", _as_int),
    "VESTIGIA_IMAGE_JOB_STALE_SECONDS": ("images.job_stale_seconds", _as_int),
    "VESTIGIA_WEB_ENABLED": ("web.enabled", _as_bool),
    "VESTIGIA_WEB_ALLOW_HTTP": ("web.allow_http", _as_bool),
    "VESTIGIA_WEB_MAX_SOURCES": ("web.max_sources", _as_int),
    "VESTIGIA_WEB_MAX_TOTAL_SOURCE_BYTES": ("web.max_total_source_bytes", _as_int),
    "VESTIGIA_DISCORD_ENABLED": ("interface.discord.enabled", _as_bool),
    "DISCORD_ALLOWED_USER_IDS": ("discord.allowed_user_ids", parse_csv),
    "DISCORD_ALLOWED_CHANNEL_IDS": ("discord.allowed_channel_ids", parse_csv),
    "VESTIGIA_DISCORD_VOICE_INVITATION_ENABLED": (
        "discord.voice_invitation.enabled",
        _as_bool,
    ),
    "VESTIGIA_DISCORD_VOICE_INVITATION_INVITE_CHANNEL_ID": (
        "discord.voice_invitation.invite_channel_id",
        str,
    ),
    "VESTIGIA_DISCORD_VOICE_INVITATION_VOICE_CHANNEL_ID": (
        "discord.voice_invitation.voice_channel_id",
        str,
    ),
    "VESTIGIA_DISCORD_VOICE_INVITATION_EXPIRES_SECONDS": (
        "discord.voice_invitation.expires_seconds",
        _as_int,
    ),
    "VESTIGIA_DISCORD_VOICE_INVITATION_HOST_CONFIG": (
        "discord.voice_invitation.host_config",
        str,
    ),
    "VESTIGIA_DISCORD_ALLOW_DMS": ("discord.allow_dms", _as_bool),
    "VESTIGIA_DISCORD_REQUIRE_MENTION_OR_REPLY": (
        "discord.require_mention_or_reply_in_guilds",
        _as_bool,
    ),
    "VESTIGIA_DISCORD_LOG_REJECTIONS": ("discord.log_rejections", _as_bool),
    "VESTIGIA_DISCORD_RECENT_MESSAGES": ("discord.recent_messages", _as_int),
    "VESTIGIA_DISCORD_RECENT_MAX_CHARS": ("discord.recent_max_chars", _as_int),
    "VESTIGIA_DISCORD_AMBIENT_VISIBILITY": ("discord.ambient_visibility", str),
    "VESTIGIA_DISCORD_LISTENING_MODE": ("discord.listening_mode", str),
    "VESTIGIA_DISCORD_LISTENING_ALIASES": ("discord.listening_aliases", parse_csv),
    "VESTIGIA_DISCORD_LISTENING_WATCH_PHRASES": (
        "discord.listening_watch_phrases",
        parse_csv,
    ),
    "VESTIGIA_DISCORD_LISTENING_ON_MATCH": ("discord.listening_on_match", str),
    "VESTIGIA_DISCORD_LISTENING_COOLDOWN_SECONDS": (
        "discord.listening_cooldown_seconds",
        _as_int,
    ),
    "VESTIGIA_RESIDENT_ALLOWED_PRIVATE_IMAGE_MODES": (
        "resident_controls.allowed_private_image_modes",
        parse_csv,
    ),
    "VESTIGIA_RESIDENT_ALLOWED_LISTENING_MODES": (
        "resident_controls.allowed_listening_modes",
        parse_csv,
    ),
    "VESTIGIA_DISCORD_MAX_MESSAGE_CHARS": ("discord.max_message_chars", _as_int),
    "VESTIGIA_RATE_LIMIT_USER_CALLS": ("discord.rate_limit_user_calls", _as_int),
    "VESTIGIA_RATE_LIMIT_USER_WINDOW": ("discord.rate_limit_user_window", _as_int),
    "VESTIGIA_DISCORD_ACTIVITY_WINDOW": ("discord.activity_window", _as_bool),
    "VESTIGIA_DISCORD_ACTIVITY_POLL_SECONDS": (
        "discord.activity_poll_seconds",
        _as_int,
    ),
    "VESTIGIA_BELLS_ENABLED": ("bells.enabled", _as_bool),
    "VESTIGIA_BELL_POLL_SECONDS": ("bells.poll_seconds", _as_int),
    "VESTIGIA_BELL_TIMEZONE": ("bells.timezone", str),
    "VESTIGIA_BELL_QUIET_START": ("bells.quiet_start", str),
    "VESTIGIA_BELL_QUIET_END": ("bells.quiet_end", str),
}


@dataclass(frozen=True)
class ResolvedConfig:
    data: dict[str, Any]
    sources: dict[str, str]
    home_path: Path
    secrets: dict[str, str] = field(default_factory=dict, repr=False)

    def get(self, dotted: str, default: Any = None) -> Any:
        cursor: Any = self.data
        for part in dotted.split("."):
            if not isinstance(cursor, dict) or part not in cursor:
                return default
            cursor = cursor[part]
        return cursor

    def secret(self, name: str) -> str:
        return self.secrets.get(name, "").strip()


def _deep_merge(base: dict[str, Any], overlay: dict[str, Any], prefix: str, sources: dict[str, str]) -> None:
    for key, value in overlay.items():
        dotted = f"{prefix}.{key}" if prefix else key
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            _deep_merge(base[key], value, dotted, sources)
        else:
            base[key] = value
            sources[dotted] = "home.yaml"


def _set_dotted(data: dict[str, Any], dotted: str, value: Any) -> None:
    parts = dotted.split(".")
    cursor = data
    for part in parts[:-1]:
        cursor = cursor.setdefault(part, {})
    cursor[parts[-1]] = value


def _flatten_defaults(value: Any, prefix: str = "") -> dict[str, str]:
    result: dict[str, str] = {}
    if isinstance(value, dict):
        for key, child in value.items():
            dotted = f"{prefix}.{key}" if prefix else key
            result.update(_flatten_defaults(child, dotted))
    else:
        result[prefix] = "built-in"
    return result


def _parse_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip("\"'")
        if key:
            values[key] = value
    return values


def load_config(home_path: str | Path, env_file: str | Path | None = None) -> ResolvedConfig:
    home = Path(home_path).resolve()
    config_path = home / "home.yaml"
    if not config_path.is_file():
        raise FileNotFoundError(f"Not a VESTIGIA home: missing {config_path}")

    data = copy.deepcopy(DEFAULT_CONFIG)
    sources = _flatten_defaults(data)
    loaded = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    if not isinstance(loaded, dict):
        raise ValueError("home.yaml must contain a mapping")
    _deep_merge(data, loaded, "", sources)

    env_values: dict[str, str] = {}
    candidates = [Path(env_file)] if env_file else []
    if not candidates:
        candidates = [Path.cwd() / ".env", Path.cwd() / ".env.local"]
    for candidate in candidates:
        env_values.update(_parse_env_file(candidate.resolve()))
    env_values.update(os.environ)

    for env_name, (dotted, converter) in ENV_MAP.items():
        raw = env_values.get(env_name)
        if raw is None or raw == "":
            continue
        try:
            converted = converter(raw)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Invalid {env_name}: {exc}") from exc
        _set_dotted(data, dotted, converted)
        sources[dotted] = f"environment:{env_name}"

    resident_id = str(data["resident"]["id"])
    active = [str(item) for item in data["room"].get("active_resident_ids", [])]
    if resident_id not in active:
        raise ValueError("v0.1 requires resident.id to be active in room.active_resident_ids")
    if len(active) != 1:
        raise ValueError("v0.1 implements exactly one active resident per turn")

    if str(data["provider"].get("kind", "openai")).strip().lower() not in {
        "openai",
        "anthropic",
        "gemini",
        "fake",
    }:
        raise ValueError("provider.kind must be openai, anthropic, gemini, or fake")
    if not 1 <= int(data["provider"].get("max_output_tokens", 8192)) <= 100000:
        raise ValueError("provider.max_output_tokens must be between 1 and 100000")
    if str(data["provider"].get("prompt_cache_mode", "auto")).strip().lower() not in {
        "auto", "prefix", "hybrid", "implicit",
    }:
        raise ValueError("provider.prompt_cache_mode must be auto, prefix, hybrid, or implicit")

    if int(data["context"]["total_tokens"]) < 1000:
        raise ValueError("context.total_tokens must be at least 1000")
    if int(data["context"]["required_identity_tokens"]) < 1:
        raise ValueError("context.required_identity_tokens must be positive")
    if int(data["context"].get("external_source_tokens", 2400)) < 0:
        raise ValueError("context.external_source_tokens must not be negative")
    if int(data["context"].get("external_source_max_items", 8)) < 1:
        raise ValueError("context.external_source_max_items must be at least 1")
    if not 1 <= int(data["context"].get("resident_max_retrieval_limit", 100)) <= 200:
        raise ValueError("context.resident_max_retrieval_limit must be between 1 and 200")
    if not 0 <= int(data["context"].get("resident_max_retrieval_tokens", 12000)) <= 12000:
        raise ValueError("context.resident_max_retrieval_tokens must be between 0 and 12000")
    mcp_context = data.get("context_sources", {}).get("mcp_archive", {})
    if mcp_context.get("deployment_env_file") and not 5 <= int(mcp_context["timeout_seconds"]) <= 180:
        raise ValueError("context_sources.mcp_archive.timeout_seconds must be between 5 and 180")
    if bool(mcp_context.get("enabled", False)):
        write_prefixes = mcp_context.get("write_prefixes", [])
        if not isinstance(write_prefixes, list) or any(
            not isinstance(prefix, str) or not prefix.strip() or "," in prefix
            for prefix in write_prefixes
        ):
            raise ValueError(
                "context_sources.mcp_archive.write_prefixes must be a list of nonblank paths"
            )
        if not str(mcp_context.get("live_archive_root", "")).strip():
            raise ValueError(
                "context_sources.mcp_archive.live_archive_root is required when enabled"
            )
        for key, minimum, maximum in (
            ("max_items", 1, 50),
            ("max_terms", 1, 12),
            ("tokens", 100, 12000),
            ("anchor_chars", 500, 100000),
            ("timeout_seconds", 5, 180),
            ("archive_text_max_bytes", 1000, 100000000),
        ):
            value = int(mcp_context.get(key, 0))
            if value < minimum or value > maximum:
                raise ValueError(
                    f"context_sources.mcp_archive.{key} must be between {minimum} and {maximum}"
                )
    if str(data["discord"].get("ambient_visibility", "allowlisted_only")) not in {
        "allowlisted_only",
        "all_channel",
        "mentions_only",
        "hidden",
    }:
        raise ValueError("discord.ambient_visibility is invalid")
    secrets = {
        name: str(env_values.get(name, "")).strip()
        for name in (
            "OPENAI_API_KEY",
            "ANTHROPIC_API_KEY",
            "DISCORD_BOT_TOKEN",
        )
    }
    secrets["GEMINI_API_KEY"] = str(
        env_values.get("GEMINI_API_KEY") or env_values.get("GOOGLE_API_KEY") or ""
    ).strip()
    return ResolvedConfig(data=data, sources=sources, home_path=home, secrets=secrets)


def dump_home_yaml(data: dict[str, Any]) -> str:
    return yaml.safe_dump(data, sort_keys=False, allow_unicode=True, width=100)
