import hashlib
import json
import os
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor

import pytest
import yaml

from vestigia.context_file_scope import ContextFileScope, ContextFileScopeRefused
from vestigia.home import initialize_home
from vestigia.models import NormalizedMessage
from vestigia.providers.fake import FakeProvider
from vestigia.runtime import CoreRuntime


BOOT_FILES = [
    "runtime_contract.md", "identity/identity_context.md", "identity/breathprint.md",
    "identity/current_self.md", "identity/protocols/README.md",
    "identity/relationships/README.md", "identity/commitments.md",
]


def configured(tmp_path, allowed=BOOT_FILES):
    home = initialize_home(tmp_path / "home", name="Synthetic")
    path = home / "home.yaml"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    data["context"]["local_file_allowlist"] = allowed
    data["curation"]["enabled"] = False
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return home


def runtime_for(home):
    provider = FakeProvider(["synthetic reply"] * 4)
    return CoreRuntime.from_home(home, provider=provider), provider


def scope_receipt(runtime, result):
    assert result.suppressed and result.context_scope_receipt_id
    receipt = runtime.house.legible.inspect_receipt(result.context_scope_receipt_id)
    assert receipt["action"] == "context.file_scope" and receipt["status"] == "refused"
    return receipt["result"]


def test_seven_markers_on_three_turns_including_runtime_reopen(tmp_path):
    home = configured(tmp_path)
    markers = []
    for index, name in enumerate(BOOT_FILES):
        marker = f"SYNTHETIC_SCOPE_MARKER_{index}"
        path = home / name
        path.write_text(marker + "\n" + path.read_text(encoding="utf-8"), encoding="utf-8")
        markers.append(marker)
    runtime, provider = runtime_for(home)
    first = runtime.chat(NormalizedMessage(content="first synthetic turn"))
    second = runtime.chat(NormalizedMessage(content="second synthetic turn"))
    reopened, provider2 = runtime_for(home)
    third = reopened.chat(NormalizedMessage(content="explicit turn after reopen"))
    requests = provider.requests + provider2.requests
    assert len(requests) == 3
    for request in requests:
        assert all(marker in str(request.messages) for marker in markers)
    for result in (first, second, third):
        assert not result.suppressed
        receipt = json.loads(result.receipt_path.read_text(encoding="utf-8"))
        scope = receipt["local_file_read_scope"]
        assert scope["status"] == "completed"
        reads = [item for item in scope["events"] if item["status"] == "read"]
        assert {item["path"] for item in reads} == set(BOOT_FILES)
        for item in reads:
            assert item["read_sha256"] == hashlib.sha256((home / item["path"]).read_bytes()).hexdigest()
        assert not any(marker in json.dumps(scope) for marker in markers)


def test_empty_scope_denies_before_file_open_and_conversation_inference(tmp_path, monkeypatch):
    home = configured(tmp_path, [])
    runtime, provider = runtime_for(home)
    original = Path.open
    def guarded(path, *args, **kwargs):
        if path == home / "runtime_contract.md":
            pytest.fail("disallowed file opened during assembly")
        return original(path, *args, **kwargs)
    monkeypatch.setattr(Path, "open", guarded)
    result = runtime.chat(NormalizedMessage(content="synthetic", interface="discord"))
    evidence = scope_receipt(runtime, result)
    assert evidence["reason"] == "path_not_approved"
    assert evidence["read_scope"]["events"][-1]["path"] == "runtime_contract.md"
    assert "runtime_contract.md" not in result.text
    assert not provider.requests


def test_directory_entry_is_not_a_recursive_permission(tmp_path):
    home = configured(tmp_path, ["runtime_contract.md", "identity"])
    runtime, provider = runtime_for(home)
    result = runtime.chat(NormalizedMessage(content="synthetic"))
    assert scope_receipt(runtime, result)["reason"] == "path_not_approved"
    assert not provider.requests


def test_scope_refusal_does_not_claim_an_earlier_model_opening_never_ran(tmp_path):
    home = configured(tmp_path, [])
    path = home / "home.yaml"
    config = yaml.safe_load(path.read_text(encoding="utf-8"))
    config["model_approval"] = {"enabled": True, "pre_dispatch": True,
        "routes": {"default": {"provider": "fake", "model": "fake-default", "reported_model": None}}}
    config["first_statement"] = {"enabled": True, "pre_inference_record": "Synthetic host record."}
    path.write_text(yaml.safe_dump(config), encoding="utf-8")
    runtime, provider = runtime_for(home)
    result = runtime.chat(NormalizedMessage(content="synthetic"))
    assert scope_receipt(runtime, result)["reason"] == "path_not_approved"
    assert len(provider.requests) == 1
    assert provider.requests[0].metadata["invocation"] == "first_statement"


def test_link_to_sibling_record_is_refused_without_opening_target(tmp_path, monkeypatch):
    home = configured(tmp_path, [*BOOT_FILES, "identity/protocols/escape.md"])
    target = tmp_path / "sibling-private.md"
    target.write_text("SYNTHETIC_SIBLING_PRIVATE", encoding="utf-8")
    link = home / "identity/protocols/escape.md"
    try:
        link.symlink_to(target)
    except OSError as error:
        pytest.skip(f"symlink creation unavailable: {type(error).__name__}")
    runtime, provider = runtime_for(home)
    original = Path.open
    def guarded(path, *args, **kwargs):
        if path in {link, target}:
            pytest.fail("linked private bytes opened")
        return original(path, *args, **kwargs)
    monkeypatch.setattr(Path, "open", guarded)
    evidence = scope_receipt(runtime, runtime.chat(NormalizedMessage(content="synthetic")))
    assert evidence["reason"] == "link_or_reparse_point"
    assert "SYNTHETIC_SIBLING_PRIVATE" not in json.dumps(evidence)
    assert not provider.requests


def test_hard_link_is_refused(tmp_path):
    home = configured(tmp_path)
    target = tmp_path / "sibling-private.md"
    target.write_text("SYNTHETIC_SIBLING_PRIVATE", encoding="utf-8")
    path = home / "identity/breathprint.md"
    path.unlink()
    try:
        os.link(target, path)
    except OSError as error:
        pytest.skip(f"hard-link creation unavailable: {type(error).__name__}")
    runtime, provider = runtime_for(home)
    assert scope_receipt(runtime, runtime.chat(NormalizedMessage(content="synthetic")))["reason"] == "not_single_link_regular_file"
    assert not provider.requests


def test_scope_record_failure_prevents_assembly_and_inference(tmp_path, monkeypatch):
    home = configured(tmp_path)
    runtime, provider = runtime_for(home)
    import vestigia.context_file_scope as scope_module
    def failed(*args, **kwargs):
        raise OSError("synthetic disk failure")
    monkeypatch.setattr(scope_module, "atomic_write_json", failed)
    monkeypatch.setattr(runtime.assembler, "_assemble", lambda *a, **kw: pytest.fail("assembly entered"))
    with pytest.raises(OSError):
        runtime.chat(NormalizedMessage(content="synthetic"))
    assert not provider.requests


def test_interrupted_read_is_uncertain_after_reopen(tmp_path, monkeypatch):
    home = configured(tmp_path)
    runtime, provider = runtime_for(home)
    original = Path.open
    def interrupted(path, *args, **kwargs):
        if path == home / "runtime_contract.md":
            raise KeyboardInterrupt()
        return original(path, *args, **kwargs)
    with monkeypatch.context() as local:
        local.setattr(Path, "open", interrupted)
        with pytest.raises(KeyboardInterrupt):
            runtime.chat(NormalizedMessage(content="interrupted synthetic request"))
    old_trace = next((home / "traces/context-reads").glob("*.json"))
    old = json.loads(old_trace.read_text(encoding="utf-8"))
    assert old["status"] == "uncertain" and old["events"][-1]["status"] == "started"
    assert not provider.requests
    restarted, new_provider = runtime_for(home)
    result = restarted.chat(NormalizedMessage(content="explicit new turn"))
    assert not result.suppressed and len(new_provider.requests) == 1
    assert old["turn_id"] != result.turn_id


@pytest.mark.parametrize("bad", ["identity", ["../secret.md"], ["/secret.md"],
    ["C:/secret.md"], ["identity\\secret.md"], ["identity//secret.md"],
    ["identity/secret.md/"], ["identity/secret.md\n"], ["identity/secret.md:stream"]])
def test_invalid_scope_configuration_rejected(tmp_path, bad):
    home = configured(tmp_path, bad)
    with pytest.raises(ValueError):
        runtime_for(home)


def test_disabled_scope_preserves_ordinary_behavior(tmp_path):
    home = configured(tmp_path, None)
    runtime, provider = runtime_for(home)
    assert not runtime.chat(NormalizedMessage(content="synthetic")).suppressed
    assert len(provider.requests) == 1
    assert not (home / "traces/context-reads").exists()


def test_direct_assembly_without_context_receipt_still_audits_reads(tmp_path):
    home = configured(tmp_path)
    runtime, _ = runtime_for(home)
    assembly = runtime.assembler.assemble(NormalizedMessage(content="synthetic"),
        state="ORIENTATION", persist_receipt=False)
    scope = assembly.receipt["local_file_read_scope"]
    assert assembly.receipt_path is None and Path(scope["receipt_path"]).is_file()
    assert scope["status"] == "completed"


def test_concurrent_sessions_do_not_mix_read_records(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    for name in ("a.md", "b.md"):
        (home / name).write_text(name, encoding="utf-8")
    scope = ContextFileScope(home, ["a.md", "b.md"])
    def read(name):
        with scope.session(name):
            return scope.read_bytes(home / name)
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(read, ["a.md", "b.md"])) == [b"a.md", b"b.md"]
    records = [json.loads(path.read_text()) for path in (home / "traces/context-reads").glob("*.json")]
    assert len(records) == 2
    assert all(record["events"][0]["path"] == record["turn_id"] for record in records)
