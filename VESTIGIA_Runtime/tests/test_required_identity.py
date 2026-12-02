import json
import pytest
import yaml

from vestigia.home import initialize_home
from vestigia.models import NormalizedMessage
from vestigia.providers.fake import FakeProvider
from vestigia.runtime import CoreRuntime


def setup_home(tmp_path, *, budget=4000, total=20000):
    home = initialize_home(tmp_path / "home", name="Synthetic")
    config_path = home / "home.yaml"
    config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    config["context"].update(required_identity_files=["identity/one.md", "identity/two.md"],
                             required_identity_tokens=budget, total_tokens=total)
    config["curation"]["enabled"] = False
    config_path.write_text(yaml.safe_dump(config), encoding="utf-8")
    (home / "identity/one.md").write_text("FIRST SYNTHETIC FILE\nend one\n", encoding="utf-8")
    (home / "identity/two.md").write_text("SECOND SYNTHETIC FILE\nend two\n", encoding="utf-8")
    return home


def test_full_prefix_on_subsequent_and_reopened_turns(tmp_path):
    home = setup_home(tmp_path)
    provider = FakeProvider(["one", "two"])
    runtime = CoreRuntime.from_home(home, provider=provider)
    runtime.chat(NormalizedMessage(content="hello"))
    runtime.chat(NormalizedMessage(content="again"))
    other = FakeProvider(["three"])
    CoreRuntime.from_home(home, provider=other).chat(NormalizedMessage(content="reopen"))
    prefixes = [request.messages[0]["content"] for request in provider.requests + other.requests]
    assert len(prefixes) == 3 and len(set(prefixes)) == 1
    for text in prefixes:
        assert (home / "identity/one.md").read_bytes().decode("utf-8") in text
        assert (home / "identity/two.md").read_bytes().decode("utf-8") in text
        assert text.index("FIRST SYNTHETIC FILE") < text.index("SECOND SYNTHETIC FILE")


@pytest.mark.parametrize("failure", ["missing", "empty", "over_budget", "total_budget"])
def test_required_identity_failure_suppresses_conversation(tmp_path, failure):
    home = setup_home(tmp_path, budget=1 if failure == "over_budget" else 4000,
                      total=1000 if failure == "total_budget" else 20000)
    if failure == "missing":
        (home / "identity/two.md").unlink()
    if failure == "empty":
        (home / "identity/two.md").write_text("", encoding="utf-8")
    if failure == "total_budget":
        (home / "identity/two.md").write_text("synthetic " * 2000, encoding="utf-8")
    provider = FakeProvider(["should not run"])
    runtime = CoreRuntime.from_home(home, provider=provider)
    result = runtime.chat(NormalizedMessage(content="hello"))
    assert result.suppressed
    assert not provider.requests
    receipt = runtime.house.legible.inspect_receipt(result.context_scope_receipt_id)
    assert receipt["result"]["reason"].startswith("required_identity_")


def test_edit_is_reflected_on_next_turn(tmp_path):
    home = setup_home(tmp_path)
    provider = FakeProvider(["one", "two"])
    runtime = CoreRuntime.from_home(home, provider=provider)
    runtime.chat(NormalizedMessage(content="first"))
    (home / "identity/one.md").write_text("UPDATED SYNTHETIC FILE", encoding="utf-8")
    runtime.chat(NormalizedMessage(content="second"))
    assert "UPDATED SYNTHETIC FILE" in provider.requests[1].messages[0]["content"]


def test_seven_large_files_fit_with_independent_budgets(tmp_path):
    home = setup_home(tmp_path, budget=24000, total=40000)
    config_path = home / "home.yaml"
    config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    names = [f"identity/kit-{index}.md" for index in range(7)]
    config["context"].update(required_identity_files=names,
                             resident_max_total_tokens=40000,
                             identity_core_tokens=800)
    config_path.write_text(yaml.safe_dump(config), encoding="utf-8")
    for index, name in enumerate(names):
        (home / name).write_text(f"KIT-{index} " + "identity " * 2300 + f" END-{index}", encoding="utf-8")
    provider = FakeProvider(["synthetic reply"])
    runtime = CoreRuntime.from_home(home, provider=provider)
    result = runtime.chat(NormalizedMessage(content="hello"))
    assert not result.suppressed
    prefix = provider.requests[0].messages[0]["content"]
    for name in names:
        assert (home / name).read_bytes().decode("utf-8") in prefix
    assert result.receipt_path is not None
    receipt = json.loads(result.receipt_path.read_text(encoding="utf-8"))
    assert receipt["budget"]["maximum"] == 40000


def test_openai_sdk_transport_receives_complete_files_and_missing_file_blocks(tmp_path):
    from openai import OpenAI
    from openai import _base_client
    from vestigia.config import load_config
    from vestigia.providers.openai_provider import OpenAIProvider

    # SDK 2 uses httpx; SDK 3 uses httpx2. The installed MCP package can
    # bring in either or both, so use the transport module the SDK actually uses.
    httpx = getattr(_base_client, "httpx2", None) or _base_client.httpx

    home = setup_home(tmp_path)
    config_path = home / "home.yaml"
    home_config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    names = [f"identity/kit-{index}.md" for index in range(7)]
    home_config["context"]["required_identity_files"] = names
    config_path.write_text(yaml.safe_dump(home_config), encoding="utf-8")
    for index, name in enumerate(names):
        (home / name).write_text(f"synthetic kit {index}\nfull contents\n", encoding="utf-8")
    config = load_config(home)
    captures = []

    def receive(request):
        captures.append(json.loads(request.content))
        return httpx.Response(200, json={"id": "synthetic", "object": "response",
            "model": "synthetic", "output": [{"id": "msg_synthetic", "type": "message",
            "status": "completed", "role": "assistant", "content": [
                {"type": "output_text", "text": "synthetic reply", "annotations": []}]}]})

    client = OpenAI(api_key="synthetic-only", base_url="http://fixture.invalid/v1",
                    http_client=httpx.Client(transport=httpx.MockTransport(receive)))
    provider = OpenAIProvider.__new__(OpenAIProvider)
    provider.config = config
    provider.client = client
    try:
        runtime = CoreRuntime(config, provider=provider)
        assert not runtime.chat(NormalizedMessage(content="first")).suppressed
        assert not runtime.chat(NormalizedMessage(content="second")).suppressed
        assert not CoreRuntime(config, provider=provider).chat(NormalizedMessage(content="reopen")).suppressed
        assert len(captures) == 3
        first_messages = [capture["input"][0]["content"] for capture in captures]
        assert len(set(first_messages)) == 1
        for name in names:
            assert (home / name).read_bytes().decode("utf-8") in first_messages[0]
        (home / names[-1]).unlink()
        assert runtime.chat(NormalizedMessage(content="missing")).suppressed
        assert len(captures) == 3
    finally:
        client.close()


@pytest.mark.parametrize("value", [[], ["../outside.md"], ["identity/one.md", "identity/one.md"], [123]])
def test_invalid_required_paths_are_rejected(tmp_path, value):
    home = setup_home(tmp_path)
    config_path = home / "home.yaml"
    config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    config["context"]["required_identity_files"] = value
    config_path.write_text(yaml.safe_dump(config), encoding="utf-8")
    with pytest.raises(ValueError):
        CoreRuntime.from_home(home, provider=FakeProvider())


def test_required_files_respect_local_read_approval(tmp_path):
    home = setup_home(tmp_path)
    config_path = home / "home.yaml"
    config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    config["context"]["local_file_allowlist"] = []
    config_path.write_text(yaml.safe_dump(config), encoding="utf-8")
    provider = FakeProvider(["should not run"])
    runtime = CoreRuntime.from_home(home, provider=provider)
    result = runtime.chat(NormalizedMessage(content="hello"))
    assert result.suppressed and not provider.requests
    receipt = runtime.house.legible.inspect_receipt(result.context_scope_receipt_id)
    assert receipt["result"]["reason"] == "path_not_approved"


def test_missing_required_file_stops_before_context_retrieval(tmp_path, monkeypatch):
    home = setup_home(tmp_path)
    (home / "identity/two.md").unlink()
    provider = FakeProvider(["should not run"])
    runtime = CoreRuntime.from_home(home, provider=provider)
    def unexpected_retrieval(*args, **kwargs):
        pytest.fail("retrieval ran before required identity was validated")
    monkeypatch.setattr(runtime.assembler, "_retrieve_context_sources", unexpected_retrieval)
    assert runtime.chat(NormalizedMessage(content="hello")).suppressed
    assert not provider.requests
