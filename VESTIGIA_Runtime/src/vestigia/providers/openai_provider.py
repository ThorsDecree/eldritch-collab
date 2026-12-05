from __future__ import annotations

import os
import re
import socket
from typing import Any
from urllib.parse import urlsplit

from ..config import ResolvedConfig
from ..models import PromptCacheBreakpoint, ProviderReply, ProviderRequest
from ..utils import sha256_text


def _supports_explicit_cache(model: str) -> bool:
    """OpenAI documents explicit breakpoints for GPT-5.6 and later."""
    match = re.fullmatch(r"gpt-(\d+)(?:\.(\d+))?(?:-[a-z0-9._-]+)?", model.strip().lower())
    if not match:
        return False
    major, minor = int(match.group(1)), int(match.group(2) or 0)
    return major > 5 or (major == 5 and minor >= 6)


def _mark_cache_prefix(
    messages: tuple[dict[str, str], ...], breakpoint: PromptCacheBreakpoint,
) -> list[dict[str, Any]] | None:
    """Add a provider-only marker while preserving the text and message order."""
    index, offset = breakpoint.message_index, breakpoint.character_offset
    if index < 0 or index >= len(messages):
        return None
    if any(item.get("role") not in {"developer", "system"} for item in messages[:index]):
        return None
    original = messages[index]
    content = original.get("content")
    if original.get("role") != "developer" or not isinstance(content, str):
        return None
    if offset <= 0 or offset > len(content) or sha256_text(content[:offset]) != breakpoint.prefix_hash:
        return None
    blocks: list[dict[str, Any]] = [{
        "type": "input_text",
        "text": content[:offset],
        "prompt_cache_breakpoint": {"mode": "explicit"},
    }]
    if offset < len(content):
        blocks.append({"type": "input_text", "text": content[offset:]})
    marked = [dict(item) for item in messages]
    marked[index] = {**original, "content": blocks}
    return marked


class OpenAIProvider:
    def __init__(self, config: ResolvedConfig) -> None:
        self.config = config
        api_key = config.secret("OPENAI_API_KEY")
        if not api_key:
            raise RuntimeError(
                "OPENAI_API_KEY is not configured. Set it in the process environment or "
                "pass --env-file PATH to the CLI command. Without --env-file, VESTIGIA "
                "only checks .env and .env.local in the process current working directory. "
                "Use --fake for deterministic offline tests."
            )
        try:
            from openai import OpenAI
        except ImportError as exc:
            raise RuntimeError("Install the project dependencies before using the OpenAI provider") from exc
        kwargs: dict[str, Any] = {"api_key": api_key}
        base_url = str(config.get("provider.base_url", "")).strip()
        if base_url:
            kwargs["base_url"] = base_url
        self.client = OpenAI(**kwargs)

    def model_for(self, route: str) -> str:
        normalized = (route or "default").strip().lower()
        if normalized == "big":
            if not bool(self.config.get("models.allow_big", True)):
                raise PermissionError("The big model route is disabled")
            return str(self.config.get("models.big"))
        if normalized == "thinking":
            if not bool(self.config.get("models.allow_thinking", True)):
                raise PermissionError("The thinking model route is disabled")
            return str(self.config.get("models.thinking"))
        return str(self.config.get("models.default"))

    def admission_identity(self, route: str) -> dict[str, str]:
        style = str(self.config.get("provider.api_style", "responses")).strip().lower()
        if style not in {"responses", "chat_completions"}:
            raise ValueError("unknown OpenAI API style")
        return {"provider": "openai-compatible" if style == "chat_completions" else "openai",
                "model": self.model_for(route)}

    def admission_endpoint(self, route: str) -> str | None:
        # Observe the effective SDK client, including environment overrides.
        value = getattr(self.client, "base_url", None)
        return str(value) if value is not None else None

    def _prompt_cache_scope_key(self) -> str | None:
        """Partition marked prefixes by local home without sending its path."""
        if self.config.home_path is None:
            return None
        fields = (
            socket.gethostname(),
            os.path.normcase(os.path.abspath(str(self.config.home_path))),
            str(self.config.get("resident.id", "")),
            str(self.config.get("room.id", "")),
            str(self.config.get("provider.prompt_cache_scope", "") or ""),
        )
        return "vestigia-" + sha256_text("\0".join(fields))[:48]

    def complete(self, request: ProviderRequest) -> ProviderReply:
        model = self.model_for(request.model_route)
        api_style = str(self.config.get("provider.api_style", "responses")).strip().lower()
        if api_style == "chat_completions":
            messages = [
                {
                    "role": "system" if item["role"] == "developer" else item["role"],
                    "content": item["content"],
                }
                for item in request.messages
            ]
            response = self.client.chat.completions.create(model=model, messages=messages)
            text = response.choices[0].message.content or ""
            usage = self._dump(getattr(response, "usage", None))
            return ProviderReply(
                text=text,
                provider="openai-compatible",
                model=model,
                reported_model=getattr(response, "model", None) or None,
                response_id=getattr(response, "id", None),
                usage=usage,
            )
        if api_style != "responses":
            raise ValueError("provider.api_style must be responses or chat_completions")

        kwargs: dict[str, Any] = {
            "model": model,
            "input": list(request.messages),
        }
        cache_mode = str(self.config.get("provider.prompt_cache_mode", "auto")).strip().lower()
        if cache_mode not in {"auto", "prefix", "hybrid", "implicit"}:
            raise ValueError("provider.prompt_cache_mode must be auto, prefix, hybrid, or implicit")
        endpoint = urlsplit(str(getattr(self.client, "base_url", "")))
        official_endpoint = endpoint.scheme == "https" and endpoint.hostname == "api.openai.com"
        if (cache_mode != "implicit" and _supports_explicit_cache(model)
                and request.cache_breakpoint is not None
                and (cache_mode != "auto" or official_endpoint)):
            marked = _mark_cache_prefix(request.messages, request.cache_breakpoint)
            scope_key = self._prompt_cache_scope_key()
            if marked is not None and scope_key is not None:
                kwargs["input"] = marked
                kwargs["prompt_cache_key"] = scope_key
                # extra_body also supports SDK versions predating the typed option.
                # No TTL is specified: retain the provider's 30-minute default.
                kwargs["extra_body"] = {"prompt_cache_options": {
                    "mode": "implicit" if cache_mode == "hybrid" else "explicit",
                }}
        if request.model_route == "thinking":
            kwargs["reasoning"] = {"effort": str(self.config.get("models.reasoning_effort", "medium"))}
        response = self.client.responses.create(**kwargs)
        return ProviderReply(
            text=response.output_text or "",
            provider="openai",
            model=model,
            reported_model=getattr(response, "model", None) or None,
            response_id=getattr(response, "id", None),
            usage=self._dump(getattr(response, "usage", None)),
        )

    @staticmethod
    def _dump(value: Any) -> dict[str, Any]:
        if value is None:
            return {}
        if hasattr(value, "model_dump"):
            return dict(value.model_dump())
        if isinstance(value, dict):
            return dict(value)
        return {"value": str(value)}
