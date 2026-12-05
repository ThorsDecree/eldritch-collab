from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from vestigia.config import ResolvedConfig, load_config
from vestigia.home import initialize_home
from vestigia.models import NormalizedMessage, PromptCacheBreakpoint, ProviderRequest
from vestigia.providers.openai_provider import OpenAIProvider
from vestigia.runtime import CoreRuntime
from vestigia.utils import sha256_text


def _adapter(*, model="gpt-5.6-sol", mode="auto", base_url="https://api.openai.com/v1/", style="responses"):
    provider = OpenAIProvider.__new__(OpenAIProvider)
    provider.config = ResolvedConfig(
        data={"provider": {"api_style": style, "prompt_cache_mode": mode},
              "models": {"default": model}},
        sources={}, home_path=Path("synthetic-home"), secrets={},
    )
    calls = []

    def create(**kwargs):
        calls.append(kwargs)
        return SimpleNamespace(output_text="synthetic", usage=None, model=model, id="response")

    def chat_create(**kwargs):
        calls.append(kwargs)
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="synthetic"))],
                               usage=None, model=model, id="response")

    provider.client = SimpleNamespace(
        base_url=base_url, responses=SimpleNamespace(create=create),
        chat=SimpleNamespace(completions=SimpleNamespace(create=chat_create)),
    )
    return provider, calls


def _request():
    prefix = "stable 🌼 synthetic prefix " * 1100
    content = prefix + "changing synthetic suffix"
    return ProviderRequest(
        turn_id="turn", model_route="default",
        messages=({"role": "developer", "content": content},
                  {"role": "user", "content": "question"}),
        cache_breakpoint=PromptCacheBreakpoint(0, len(prefix), sha256_text(prefix)),
    )


@pytest.mark.parametrize("model", ["gpt-5.6-sol", "gpt-6.1-terra", "gpt-6-sol"])
def test_auto_marks_supported_openai_prefix_without_changing_message_text(model):
    provider, calls = _adapter(model=model)
    request = _request()
    provider.complete(request)
    call = calls[0]
    assert call["extra_body"] == {"prompt_cache_options": {"mode": "explicit"}}
    assert call["prompt_cache_key"].startswith("vestigia-")
    blocks = call["input"][0]["content"]
    assert blocks[0]["prompt_cache_breakpoint"] == {"mode": "explicit"}
    assert "prompt_cache_breakpoint" not in blocks[1]
    assert "".join(block["text"] for block in blocks) == request.messages[0]["content"]
    assert call["input"][1] == request.messages[1]
    assert isinstance(request.messages[0]["content"], str)


@pytest.mark.parametrize("model", ["gpt-5.5", "gpt-5-mini", "gpt-4.1", "local-model"])
def test_older_and_unknown_models_keep_the_original_request(model):
    provider, calls = _adapter(model=model)
    request = _request()
    provider.complete(request)
    assert calls[0]["input"] == list(request.messages)
    assert "extra_body" not in calls[0]


@pytest.mark.parametrize(
    ("mode", "base_url", "expected_mode"),
    [("auto", "http://localhost:1234/v1", None),
     ("prefix", "http://localhost:1234/v1", "explicit"),
     ("hybrid", "https://api.openai.com/v1/", "implicit"),
     ("implicit", "https://api.openai.com/v1/", None)],
)
def test_cache_modes_and_compatible_endpoint_opt_in(mode, base_url, expected_mode):
    provider, calls = _adapter(mode=mode, base_url=base_url)
    request = _request()
    provider.complete(request)
    if expected_mode is None:
        assert calls[0]["input"] == list(request.messages)
        assert "extra_body" not in calls[0]
    else:
        assert calls[0]["extra_body"]["prompt_cache_options"]["mode"] == expected_mode
        assert calls[0]["input"][0]["content"][0]["prompt_cache_breakpoint"] == {"mode": "explicit"}


def test_stale_boundary_and_chat_completions_leave_original_request_unchanged():
    request = _request()
    changed = ProviderRequest(
        turn_id="turn", model_route="default",
        messages=({"role": "developer", "content": "different"}, request.messages[1]),
        cache_breakpoint=request.cache_breakpoint,
    )
    provider, calls = _adapter()
    provider.complete(changed)
    assert calls[0]["input"] == list(changed.messages)
    assert "extra_body" not in calls[0]
    provider, calls = _adapter(style="chat_completions")
    provider.complete(request)
    assert calls[0]["messages"][0]["content"] == request.messages[0]["content"]
    assert "extra_body" not in calls[0]


def test_cache_scope_is_stable_for_one_home_and_separate_between_homes(tmp_path):
    first, calls = _adapter()
    first.config = replace(first.config, home_path=tmp_path / "first-home")
    first.complete(_request())
    first.complete(_request())
    key = calls[0]["prompt_cache_key"]
    assert calls[1]["prompt_cache_key"] == key
    assert "first-home" not in key
    reopened, reopened_calls = _adapter()
    reopened.config = replace(reopened.config, home_path=tmp_path / "first-home")
    reopened.complete(_request())
    assert reopened_calls[0]["prompt_cache_key"] == key
    reopened.config.data["resident"] = {"id": "different-resident"}
    reopened.complete(_request())
    assert reopened_calls[1]["prompt_cache_key"] != key
    second, second_calls = _adapter()
    second.config = replace(second.config, home_path=tmp_path / "second-home")
    second.complete(_request())
    assert second_calls[0]["prompt_cache_key"] != key
    first.config.data["provider"]["prompt_cache_scope"] = "independent-deployment"
    first.complete(_request())
    assert calls[2]["prompt_cache_key"] != key


def _synthetic_home(tmp_path, monkeypatch, *, required):
    home = initialize_home(tmp_path / "home", name="Synthetic")
    config_path = home / "home.yaml"
    config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    config["curation"]["enabled"] = False
    config["context"]["identity_core_tokens"] = 4000
    config["context"]["required_identity_tokens"] = 4000
    config["context"]["total_tokens"] = 20000
    if required:
        config["context"]["required_identity_files"] = ["identity/stable.md"]
        (home / "identity/stable.md").write_text("synthetic identity " * 1400, encoding="utf-8")
    else:
        (home / "identity/identity_context.md").write_text("synthetic identity " * 1400, encoding="utf-8")
    config_path.write_text(yaml.safe_dump(config), encoding="utf-8")
    monkeypatch.setenv("VESTIGIA_MODEL_DEFAULT", "gpt-5.6-sol")
    monkeypatch.setenv("VESTIGIA_PROMPT_CACHE_MODE", "auto")
    return home


def _wire_provider(home, replies):
    from openai import OpenAI, _base_client
    httpx = getattr(_base_client, "httpx2", None) or _base_client.httpx
    captures = []

    def receive(request):
        captures.append(json.loads(request.content))
        text = replies.pop(0)
        return httpx.Response(200, json={"id": "synthetic", "object": "response", "model": "gpt-5.6-sol",
            "output": [{"id": "message", "type": "message", "status": "completed", "role": "assistant",
                        "content": [{"type": "output_text", "text": text, "annotations": []}]}]})

    provider = OpenAIProvider.__new__(OpenAIProvider)
    provider.config = load_config(home)
    provider.client = OpenAI(api_key="synthetic-only", base_url="https://api.openai.com/v1",
                             http_client=httpx.Client(transport=httpx.MockTransport(receive)))
    return provider, captures


@pytest.mark.parametrize("required", [True, False])
def test_runtime_wire_reuses_stable_boundary_with_changing_context(tmp_path, monkeypatch, required):
    home = _synthetic_home(tmp_path, monkeypatch, required=required)
    provider, captures = _wire_provider(home, ["first reply", "second reply", "third reply"])
    requests = []
    complete = provider.complete
    provider.complete = lambda request: (requests.append(request), complete(request))[1]
    try:
        runtime = CoreRuntime(provider.config, provider=provider)
        runtime.chat(NormalizedMessage(content="first question"))
        runtime.chat(NormalizedMessage(content="second question"))
        assert len(captures) == 2
        for capture, request in zip(captures, requests):
            assert capture["prompt_cache_options"] == {"mode": "explicit"}
            assert capture["prompt_cache_key"] == captures[0]["prompt_cache_key"]
            boundary = request.cache_breakpoint
            assert boundary is not None
            blocks = capture["input"][boundary.message_index]["content"]
            assert blocks[0]["prompt_cache_breakpoint"] == {"mode": "explicit"}
            assert "".join(block["text"] for block in blocks) == request.messages[boundary.message_index]["content"]
            assert "synthetic identity" in blocks[0]["text"]
        assert captures[0]["input"][0]["content"][0]["text"] == captures[1]["input"][0]["content"][0]["text"]
        assert captures[0]["input"][-1]["content"] != captures[1]["input"][-1]["content"]

        identity = home / ("identity/stable.md" if required else "identity/identity_context.md")
        identity.write_text("updated identity " * 1400, encoding="utf-8")
        runtime.chat(NormalizedMessage(content="third question"))
        blocks = captures[2]["input"][0]["content"]
        assert "updated identity" in blocks[0]["text"]
        assert blocks[0]["text"] != captures[1]["input"][0]["content"][0]["text"]
    finally:
        provider.client.close()


def test_runtime_tool_rounds_keep_the_same_marked_prefix(tmp_path, monkeypatch):
    home = _synthetic_home(tmp_path, monkeypatch, required=True)
    provider, captures = _wire_provider(home, [
        '[[TOOL_ACTION {"action":"status","after":"continue"}]]', "finished",
    ])
    try:
        result = CoreRuntime(provider.config, provider=provider).chat(NormalizedMessage(content="hello"))
        assert result.text.startswith("finished")
        assert len(captures) == 2
        assert captures[0]["input"][0] == captures[1]["input"][0]
        assert captures[1]["input"][-1]["role"] == "developer"
        assert captures[1]["prompt_cache_options"] == {"mode": "explicit"}
    finally:
        provider.client.close()


def test_short_stable_prefix_keeps_implicit_provider_behavior(tmp_path, monkeypatch):
    home = _synthetic_home(tmp_path, monkeypatch, required=True)
    (home / "identity/stable.md").write_text("brief synthetic identity", encoding="utf-8")
    config_path = home / "home.yaml"
    config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    config["context"]["runtime_contract_tokens"] = 10
    config["context"]["identity_core_tokens"] = 10
    config_path.write_text(yaml.safe_dump(config), encoding="utf-8")
    provider, captures = _wire_provider(home, ["done"])
    try:
        CoreRuntime(provider.config, provider=provider).chat(NormalizedMessage(content="hello"))
        assert len(captures) == 1
        assert "prompt_cache_options" not in captures[0]
        assert "prompt_cache_key" not in captures[0]
        assert isinstance(captures[0]["input"][0]["content"], str)
    finally:
        provider.client.close()


def test_invalid_cache_mode_is_rejected_at_config_load(tmp_path, monkeypatch):
    home = _synthetic_home(tmp_path, monkeypatch, required=True)
    monkeypatch.setenv("VESTIGIA_PROMPT_CACHE_MODE", "typo")
    with pytest.raises(ValueError, match="prompt_cache_mode"):
        load_config(home)
