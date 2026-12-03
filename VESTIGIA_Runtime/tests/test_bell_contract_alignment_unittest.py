import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path

try:
    from jsonschema import Draft202012Validator
except ImportError:
    Draft202012Validator = None
from vestigia.bells import BellService, PURPOSES, RETRIEVAL_POLICIES, STRENGTHS
from vestigia.capabilities import validate_instance
from vestigia.capability_contracts import bell_contracts
from vestigia.db import ContinuityDB
from vestigia.home import initialize_home
from vestigia.providers.fake import FakeProvider
from vestigia.runtime import CoreRuntime


class BellContractAlignmentTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        home = initialize_home(Path(self.tmp.name) / "home", name="Synthetic")
        self.home = home
        self.bells = BellService(ContinuityDB(home / "memory" / "continuity.db"), "synthetic", "hearth")
        self.schema = bell_contracts()[0]["input_schema"]
        self.future = (datetime.now(UTC) + timedelta(minutes=5)).isoformat()

    def payload(self, kind="once", schedule=None, purpose="look_around"):
        return {"title": "Synthetic bell", "purpose": purpose, "prompt": "Choose whether to respond.",
                "schedule_kind": kind, "schedule": schedule or {"at": self.future}}

    def test_enums_and_optional_fields_follow_runtime(self):
        props = self.schema["properties"]
        self.assertEqual(set(props["purpose"]["enum"]), PURPOSES)
        self.assertEqual(set(props["strength"]["enum"]), STRENGTHS)
        self.assertEqual(set(props["retrieval_policy"]["enum"]), RETRIEVAL_POLICIES)
        self.assertIn("reason", props)
        self.assertNotIn("timezone", self.schema["required"])

    def test_valid_one_shot_draft_and_claim(self):
        candidate = self.payload()
        validate_instance(candidate, self.schema)
        if Draft202012Validator:
            Draft202012Validator(self.schema).validate(candidate)
        draft = self.bells.draft_create(candidate, delivery_interface="discord",
                                        delivery_target={"kind": "channel", "id": "123"})
        bell = self.bells.resolve_create_draft(draft["draft_id"], action="claim",
                                               expected_hash=draft["expected_hash"], actor="synthetic")
        self.assertEqual(bell.purpose, "look_around")
        self.assertEqual(bell.schedule["at"], self.future)
        self.assertEqual(bell.status, "active")

    def test_bad_purpose_and_once_in_seconds_are_rejected_by_both_validators(self):
        for value in (self.payload(purpose="two_minute_experiment"),
                      self.payload(schedule={"in_seconds": 120})):
            with self.assertRaises(ValueError):
                validate_instance(value, self.schema)
            if Draft202012Validator:
                self.assertTrue(list(Draft202012Validator(self.schema).iter_errors(value)))
            with self.assertRaises((ValueError, KeyError)):
                self.bells.draft_create(value, delivery_interface="discord",
                                        delivery_target={"kind": "channel", "id": "123"})

    def test_all_four_schedule_shapes_validate(self):
        examples = [
            self.payload(),
            self.payload("interval", {"seconds": 3600}),
            self.payload("daily", {"time": "13:00"}),
            self.payload("weekly", {"time": "13:00", "weekdays": [0, 6]}),
        ]
        for example in examples:
            with self.subTest(kind=example["schedule_kind"]):
                validate_instance(example, self.schema)
                if Draft202012Validator:
                    Draft202012Validator(self.schema).validate(example)
                self.bells.draft_create(example, delivery_interface="discord",
                                        delivery_target={"kind": "channel", "id": "123"})

    def test_once_example_is_discoverable_and_interval_example_preserved(self):
        examples = bell_contracts()[0]["example_envelopes"]
        self.assertEqual(examples[0]["schedule"], {"seconds": 10800})
        one_shot = next(example for example in examples if example["schedule_kind"] == "once")
        self.assertIn("at", one_shot["schedule"])
        self.assertNotIn("in_seconds", one_shot["schedule"])

    def test_live_capabilities_reports_the_corrected_contract(self):
        runtime = CoreRuntime.from_home(self.home, provider=FakeProvider())
        capability = runtime.house.dispatch({"action": "capabilities", "target": "bell.draft"})["capability"]
        self.assertEqual(set(capability["input_schema"]["properties"]["purpose"]["enum"]), PURPOSES)
        self.assertIn("in_seconds", capability["input_schema"]["properties"]["schedule"]["description"])
        self.assertTrue(any('"schedule_kind":"once"' in example for example in capability["copyable_examples"]))

    def test_conditional_validator_keeps_parent_properties_and_untyped_required(self):
        schema = {"type": "object", "properties": {
            "mode": {"type": "string"}, "value": {"type": "string"},
            "extra": {"type": "string"}},
            "required": ["mode"], "additionalProperties": False,
            "allOf": [{"if": {"properties": {"mode": {"const": "special"}}, "required": ["mode"]},
                       "then": {"required": ["value"]}}]}
        validate_instance({"mode": "special", "value": "ok", "extra": "allowed"}, schema)
        with self.assertRaises(ValueError):
            validate_instance({"mode": "special"}, schema)


if __name__ == "__main__":
    unittest.main()

