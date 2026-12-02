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
                             identity_core_tokens=budget, total_tokens=total)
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
