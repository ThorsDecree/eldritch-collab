import json
from types import SimpleNamespace

import pytest
import yaml

from vestigia.config import ResolvedConfig
from vestigia.endpoint_identity import endpoint_fingerprint
from vestigia.home import initialize_home
from vestigia.models import NormalizedMessage, ProviderReply
from vestigia.providers.anthropic_provider import AnthropicProvider
from vestigia.providers.openai_provider import OpenAIProvider
from vestigia.runtime import CoreRuntime


APPROVED = "https://approved.example/v1"
CHANGED = "https://changed.example/v1"


class Provider:
    def __init__(self, endpoint=APPROVED):
        self.endpoint = endpoint
        self.requests = []

    def admission_identity(self, route):
        return {"provider": "test", "model": "approved"}

    def admission_endpoint(self, route):
        return self.endpoint

    def complete(self, request):
        self.requests.append(request)
        return ProviderReply(text="hello", provider="test", model="approved",
                             reported_model="snapshot")


def configured(tmp_path, endpoints=None):
    home = initialize_home(tmp_path / "home", name="Synthetic")
    path = home / "home.yaml"
    config = yaml.safe_load(path.read_text(encoding="utf-8"))
    config["model_approval"] = {
        "enabled": True, "pre_dispatch": True,
        "routes": {"default": {"provider": "test", "model": "approved",
                              "reported_model": "snapshot"}},
        "endpoints": endpoints if endpoints is not None else {"default": APPROVED},
    }
    config["curation"]["enabled"] = False
    path.write_text(yaml.safe_dump(config), encoding="utf-8")
    return home


def refusal(runtime, result):
    assert result.suppressed
    receipt = runtime.house.legible.inspect_receipt(result.model_approval_receipt_id)
    assert receipt["action"] == "model.admission"
    assert receipt["status"] == "refused"
    return receipt["result"]


def test_mismatched_endpoint_stops_before_context_and_inference(tmp_path, monkeypatch):
    home = configured(tmp_path)
    provider = Provider(CHANGED)
    runtime = CoreRuntime.from_home(home, provider=provider)
    monkeypatch.setattr(runtime.assembler, "assemble",
                        lambda *a, **kw: pytest.fail("assembled private context"))
    result = runtime.chat(NormalizedMessage(content="synthetic private marker"))
    evidence = refusal(runtime, result)
    assert evidence["reason"] == "endpoint_mismatch"
    assert evidence["endpoint"]["approved_sha256"] == endpoint_fingerprint(APPROVED)
    assert evidence["endpoint"]["observed_sha256"] == endpoint_fingerprint(CHANGED)
    assert CHANGED not in json.dumps(evidence)
    assert not provider.requests


@pytest.mark.parametrize("endpoint", [None, "", "https://synthetic-secret@host.example/v1",
    "https://host.example/v1?token=synthetic-secret", "https://host.example/v1#synthetic-secret"])
def test_unknown_or_sensitive_endpoint_refuses_without_echoing_value(tmp_path, endpoint):
    home = configured(tmp_path)
    provider = Provider(endpoint)
    runtime = CoreRuntime.from_home(home, provider=provider)
    evidence = refusal(runtime, runtime.chat(NormalizedMessage(content="synthetic")))
    assert evidence["reason"] == "endpoint_identity_unknown"
    assert evidence["endpoint"]["observed_sha256"] is None
    assert "synthetic-secret" not in json.dumps(evidence)
    assert not provider.requests


def test_missing_adapter_endpoint_contract_fails_closed(tmp_path):
    home = configured(tmp_path)
    provider = Provider()
    provider.admission_endpoint = None
    runtime = CoreRuntime.from_home(home, provider=provider)
    evidence = refusal(runtime, runtime.chat(NormalizedMessage(content="synthetic")))
    assert evidence["reason"] == "endpoint_identity_unknown"
    assert not provider.requests


def test_approved_endpoint_keeps_post_response_model_check(tmp_path):
    home = configured(tmp_path)
    provider = Provider("https://APPROVED.example:443/v1/")
    runtime = CoreRuntime.from_home(home, provider=provider)
    result = runtime.chat(NormalizedMessage(content="synthetic"))
    assert not result.suppressed
    assert len(provider.requests) == 1
    assert runtime.house.legible.list_receipts(action="model.approval_gate")[0]["status"] == "succeeded"


def test_endpoint_change_during_assembly_is_checked_again_before_dispatch(tmp_path, monkeypatch):
    home = configured(tmp_path)
    provider = Provider()
    runtime = CoreRuntime.from_home(home, provider=provider)
    original = runtime.assembler.assemble

    def assemble(*args, **kwargs):
        result = original(*args, **kwargs)
        provider.endpoint = CHANGED
        return result

    monkeypatch.setattr(runtime.assembler, "assemble", assemble)
    result = runtime.chat(NormalizedMessage(content="synthetic"))
    evidence = refusal(runtime, result)
    assert evidence["phase"] == "before_dispatch"
    assert evidence["reason"] == "endpoint_mismatch"
    assert not provider.requests


def test_later_refusal_records_prior_tool_attempt_and_preserves_its_effect(tmp_path):
    home = configured(tmp_path)

    class Changing(Provider):
        def complete(self, request):
            self.requests.append(request)
            self.endpoint = CHANGED
            payload = {"action": "file.write", "path": "workspace/approved.md",
                       "content": "synthetic approved edit"}
            return ProviderReply(text="[[TOOL_ACTION " + json.dumps(payload) + "]]",
                                 provider="test", model="approved", reported_model="snapshot")

    provider = Changing()
    runtime = CoreRuntime.from_home(home, provider=provider)
    result = runtime.chat(NormalizedMessage(content="synthetic"))
    evidence = refusal(runtime, result)
    assert evidence["reason"] == "endpoint_mismatch"
    assert evidence["earlier_tool_attempts"] == 1
    assert "Earlier approved rounds may already have acted." in result.text
    assert (home / "workspace" / "approved.md").read_text(encoding="utf-8") == "synthetic approved edit"
    assert len(provider.requests) == 1


def test_endpoint_map_requires_a_pin_for_each_used_route(tmp_path):
    home = configured(tmp_path)
    path = home / "home.yaml"
    config = yaml.safe_load(path.read_text(encoding="utf-8"))
    config["model_approval"]["routes"]["big"] = config["model_approval"]["routes"]["default"]
    path.write_text(yaml.safe_dump(config), encoding="utf-8")
    provider = Provider()
    runtime = CoreRuntime.from_home(home, provider=provider)
    evidence = refusal(runtime, runtime.chat(NormalizedMessage(content="synthetic"), model_route="big"))
    assert evidence["reason"] == "endpoint_not_approved"
    assert not provider.requests


def test_restart_uses_pin_and_effective_endpoint_again(tmp_path):
    home = configured(tmp_path)
    first = CoreRuntime.from_home(home, provider=Provider())
    assert not first.chat(NormalizedMessage(content="first")).suppressed
    provider = Provider(CHANGED)
    restarted = CoreRuntime.from_home(home, provider=provider)
    evidence = refusal(restarted, restarted.chat(NormalizedMessage(content="after restart")))
    assert evidence["reason"] == "endpoint_mismatch"
    assert not provider.requests


def test_empty_endpoint_policy_preserves_existing_adapters(tmp_path):
    home = configured(tmp_path, endpoints={})
    provider = Provider(None)
    runtime = CoreRuntime.from_home(home, provider=provider)
    assert not runtime.chat(NormalizedMessage(content="synthetic")).suppressed
    assert len(provider.requests) == 1


@pytest.mark.parametrize("value", [None, "", "relative/path", "file:///secret",
    "https://synthetic-secret@host.example/v1", "https://host.example?token=synthetic-secret",
    "https://host.example#synthetic-secret", "https://host.example:bad/v1",
    "https://host.example:99999/v1", "https://host.example:/v1",
    "https://host.example/v1\n", "https://host.example\\v1"])
def test_invalid_endpoint_pin_is_rejected_without_echoing_value(tmp_path, value):
    home = configured(tmp_path, endpoints={"default": value})
    with pytest.raises(ValueError) as error:
        CoreRuntime.from_home(home, provider=Provider())
    assert "synthetic-secret" not in str(error.value)


def test_endpoint_pins_require_pre_dispatch(tmp_path):
    home = configured(tmp_path)
    path = home / "home.yaml"
    config = yaml.safe_load(path.read_text(encoding="utf-8"))
    config["model_approval"]["pre_dispatch"] = False
    path.write_text(yaml.safe_dump(config), encoding="utf-8")
    with pytest.raises(ValueError, match="requires pre_dispatch"):
        CoreRuntime.from_home(home, provider=Provider())


def test_endpoint_normalization_preserves_meaningful_differences():
    assert endpoint_fingerprint("HTTPS://APPROVED.example:443/v1") == endpoint_fingerprint(APPROVED + "/")
    assert endpoint_fingerprint("http://[::1]:80/v1") == endpoint_fingerprint("http://[::1]/v1/")
    for other in [CHANGED, "http://approved.example/v1", "https://approved.example:8443/v1",
                  "https://approved.example/v2", "https://approved.example/V1",
                  "https://approved.example/v1//"]:
        assert endpoint_fingerprint(other) != endpoint_fingerprint(APPROVED)


@pytest.mark.parametrize("explicit", ["", "https://explicit.example/v1"])
def test_openai_reads_sdk_effective_base_url_including_environment(tmp_path, monkeypatch, explicit):
    monkeypatch.setenv("OPENAI_BASE_URL", "https://sdk-env.example/v1")
    config = ResolvedConfig(data={"provider": {"base_url": explicit}, "models": {}},
        sources={}, home_path=tmp_path, secrets={"OPENAI_API_KEY": "synthetic-test-only"})
    provider = OpenAIProvider(config)
    try:
        expected = explicit or "https://sdk-env.example/v1"
        assert endpoint_fingerprint(provider.admission_endpoint("default")) == endpoint_fingerprint(expected)
        provider.client.base_url = CHANGED
        assert endpoint_fingerprint(provider.admission_endpoint("default")) == endpoint_fingerprint(CHANGED)
    finally:
        provider.client.close()


def test_anthropic_observes_client_base_url_and_unknown_stays_unknown():
    provider = AnthropicProvider.__new__(AnthropicProvider)
    provider.client = SimpleNamespace(base_url=APPROVED)
    assert endpoint_fingerprint(provider.admission_endpoint("default")) == endpoint_fingerprint(APPROVED)
    provider.client = SimpleNamespace()
    assert provider.admission_endpoint("default") is None


def test_raising_endpoint_property_refuses_without_echoing_error(tmp_path):
    home = configured(tmp_path)

    class Broken(Provider):
        @property
        def admission_endpoint(self):
            raise RuntimeError("synthetic-secret")

    provider = Broken()
    runtime = CoreRuntime.from_home(home, provider=provider)
    result = runtime.chat(NormalizedMessage(content="synthetic"))
    evidence = refusal(runtime, result)
    assert evidence["reason"] == "endpoint_identity_unknown"
    assert "synthetic-secret" not in result.text + json.dumps(evidence)
    assert not provider.requests
