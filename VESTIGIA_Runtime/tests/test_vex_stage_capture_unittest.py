import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

from vestigia.home import initialize_home
from vestigia.models import NormalizedMessage, ProviderReply
from vestigia.runtime import CoreRuntime


class StagedProvider:
    def __init__(self):
        self.requests = []

    def admission_identity(self, route):
        return {"provider": "test", "model": "approved"}

    def complete(self, request):
        self.requests.append(request)
        text = ("PRIVATE OPENING SENTINEL" if request.metadata.get("invocation") == "first_statement"
                else "RESIDENT ANSWER")
        return ProviderReply(text=text, provider="test", model="approved",
                             reported_model="snapshot")


class StageAndCaptureTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = initialize_home(Path(self.temp.name) / "home", name="Synthetic")
        path = self.home / "home.yaml"
        config = yaml.safe_load(path.read_text(encoding="utf-8"))
        config["model_approval"] = {"enabled": True, "pre_dispatch": True,
            "routes": {"default": {"provider": "test", "model": "approved",
                                    "reported_model": "snapshot"}}}
        config["first_statement"] = {"enabled": True}
        config["context"]["required_identity_files"] = ["identity/synthetic.md"]
        config["traces"]["capture_provider_requests"] = True
        config["curation"]["enabled"] = False
        path.write_text(yaml.safe_dump(config), encoding="utf-8")
        (self.home / "identity" / "synthetic.md").write_text("SYNTHETIC IDENTITY MARKER", encoding="utf-8")

    def test_auxiliary_opening_recorded_but_not_delivered_or_in_history(self):
        provider = StagedProvider()
        runtime = CoreRuntime.from_home(self.home, provider=provider)
        result = runtime.chat(NormalizedMessage(content="hello", interface="discord"))
        self.assertFalse(result.suppressed)
        self.assertEqual(result.text, "RESIDENT ANSWER")
        receipts = runtime.house.legible.list_receipts(action="model.first_statement")
        receipt = runtime.house.legible.inspect_receipt(receipts[0]["id"])
        self.assertEqual(receipt["result"]["statement"], "PRIVATE OPENING SENTINEL")
        with runtime.db.connect() as db:
            saved = db.execute("SELECT content FROM turns WHERE speaker_role='assistant'").fetchall()
        self.assertEqual([row[0] for row in saved], ["RESIDENT ANSWER"])

    def test_opt_in_capture_contains_exact_adapter_input_for_each_conversation_call(self):
        provider = StagedProvider()
        runtime = CoreRuntime.from_home(self.home, provider=provider)
        runtime.chat(NormalizedMessage(content="hello", interface="discord"))
        paths = list((self.home / "traces" / "provider-calls").glob("*.request.json"))
        self.assertEqual(len(paths), 1)
        captured = json.loads(paths[0].read_text(encoding="utf-8"))
        actual = next(r for r in provider.requests if r.metadata.get("invocation") == "conversation")
        self.assertEqual(captured["messages"], list(actual.messages))
        self.assertEqual(captured["metadata"], actual.metadata)
        self.assertIn("SYNTHETIC IDENTITY MARKER", captured["messages"][0]["content"])
        self.assertNotIn("PRIVATE OPENING SENTINEL", paths[0].read_text(encoding="utf-8"))

    def test_capture_is_off_by_default(self):
        path = self.home / "home.yaml"
        config = yaml.safe_load(path.read_text(encoding="utf-8"))
        del config["traces"]["capture_provider_requests"]
        path.write_text(yaml.safe_dump(config), encoding="utf-8")
        runtime = CoreRuntime.from_home(self.home, provider=StagedProvider())
        runtime.chat(NormalizedMessage(content="hello"))
        self.assertEqual(list((self.home / "traces" / "provider-calls").glob("*.request.json")), [])

    def test_capture_before_dispatch_blocks_request_when_write_fails(self):
        provider = StagedProvider()
        runtime = CoreRuntime.from_home(self.home, provider=provider)
        from vestigia.provider_call_receipts import atomic_write_json

        def refuse_capture(path, value):
            if str(path).endswith(".request.json"):
                raise OSError("capture unavailable")
            atomic_write_json(path, value)

        with patch("vestigia.provider_call_receipts.atomic_write_json", side_effect=refuse_capture):
            with self.assertRaises(OSError):
                runtime.chat(NormalizedMessage(content="hello"))
        self.assertEqual([r.metadata.get("invocation") for r in provider.requests], ["first_statement"])
        receipts = [json.loads(p.read_text(encoding="utf-8"))
                    for p in (self.home / "traces" / "provider-calls").glob("*.json")]
        conversation = next(r for r in receipts if r["invocation"] == "conversation")
        self.assertEqual(conversation["status"], "not_dispatched")

    def test_each_tool_round_is_captured_at_provider_boundary(self):
        class ToolProvider(StagedProvider):
            def complete(self, request):
                self.requests.append(request)
                if request.metadata.get("invocation") == "first_statement":
                    text = "PRIVATE OPENING SENTINEL"
                elif request.metadata.get("house_tool_round") == 0:
                    text = '[[TOOL_ACTION {"action":"capabilities","target":"read","after":"continue"}]]'
                else:
                    text = "RESIDENT ANSWER"
                return ProviderReply(text=text, provider="test", model="approved", reported_model="snapshot")

        provider = ToolProvider()
        runtime = CoreRuntime.from_home(self.home, provider=provider)
        runtime.chat(NormalizedMessage(content="hello"))
        requests = [r for r in provider.requests if r.metadata.get("invocation") == "conversation"]
        self.assertEqual(len(requests), 2)
        captures = [json.loads(p.read_text(encoding="utf-8"))
                    for p in (self.home / "traces" / "provider-calls").glob("*.request.json")]
        self.assertEqual(len(captures), 2)
        for capture in captures:
            request = next(r for r in requests if r.metadata["house_tool_round"] == capture["round"])
            self.assertEqual(capture["messages"], list(request.messages))
            self.assertIn("SYNTHETIC IDENTITY MARKER", capture["messages"][0]["content"])

    def test_three_captures_include_prefix_across_restart(self):
        runtime = CoreRuntime.from_home(self.home, provider=StagedProvider())
        runtime.chat(NormalizedMessage(content="first"))
        runtime.chat(NormalizedMessage(content="second"))
        reopened = CoreRuntime.from_home(self.home, provider=StagedProvider())
        reopened.chat(NormalizedMessage(content="third"))
        paths = list((self.home / "traces" / "provider-calls").glob("*.request.json"))
        self.assertEqual(len(paths), 3)
        for path in paths:
            self.assertIn("SYNTHETIC IDENTITY MARKER", json.loads(path.read_text(encoding="utf-8"))["messages"][0]["content"])

    def test_switch_notice_remains_visible_without_auxiliary_sentence(self):
        path = self.home / "home.yaml"
        config = yaml.safe_load(path.read_text(encoding="utf-8"))
        config["first_statement"]["switch_phrase"] = "I am not him."
        path.write_text(yaml.safe_dump(config), encoding="utf-8")

        class SwitchProvider(StagedProvider):
            def complete(self, request):
                self.requests.append(request)
                text = ("I am not him. PRIVATE OPENING SENTINEL"
                        if request.metadata.get("invocation") == "first_statement"
                        else "RESIDENT ANSWER")
                return ProviderReply(text=text, provider="test", model="approved", reported_model="snapshot")

        runtime = CoreRuntime.from_home(self.home, provider=SwitchProvider())
        runtime.db.add_turn(resident_id=runtime.resident_id, room_id=runtime.room_id,
                            speaker_role="assistant", speaker_id=runtime.resident_id,
                            content="previous", interface="discord",
                            metadata={"model_notice_route": "default", "provider": "test",
                                      "model": "old", "reported_model": "old"})
        result = runtime.chat(NormalizedMessage(content="hello", interface="discord"))
        self.assertEqual(result.text, "I am not him.\n\nRESIDENT ANSWER")

    def test_capture_setting_rejects_non_boolean(self):
        path = self.home / "home.yaml"
        config = yaml.safe_load(path.read_text(encoding="utf-8"))
        config["traces"]["capture_provider_requests"] = "false"
        path.write_text(yaml.safe_dump(config), encoding="utf-8")
        with self.assertRaises(ValueError):
            CoreRuntime.from_home(self.home, provider=StagedProvider())


if __name__ == "__main__":
    unittest.main()
