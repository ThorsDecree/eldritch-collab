import json
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path

from vestigia.bell_run_record import BellRunRecord
from vestigia.adapters.discord_adapter import build_bell_runtime_message
from vestigia.bells import BellService
from vestigia.db import ContinuityDB
from vestigia.home import initialize_home
from vestigia.runtime import CoreRuntime


class BellRunRecordTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        (self.home / "workspace").mkdir()

    def start(self):
        return BellRunRecord(self.home, bell_id="bell_1", firing_event_id="event_1", intended="Check the room")

    def receipt(self, status, turn="turn_1"):
        folder = self.home / "traces" / "provider-calls"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "pcall_1.json").write_text(json.dumps({"turn_id": turn, "status": status, "invocation": "conversation"}), encoding="utf-8")

    def test_interrupted_run_stays_incomplete(self):
        record = self.start()
        record.inference_started()
        data = json.loads(record.path.read_text(encoding="utf-8"))
        self.assertEqual(data["status"], "incomplete")
        self.assertIsNone(data["inference_ran"])
        self.assertIsNone(data["files_changed"])

    def test_completed_call_and_real_workspace_changes(self):
        existing = self.home / "workspace" / "old.txt"
        existing.write_text("old", encoding="utf-8")
        record = self.start()
        existing.unlink()
        (self.home / "workspace" / "new.txt").write_text("new", encoding="utf-8")
        self.receipt("completed")
        record.finish(outcome="delivered", turn_id="turn_1")
        data = json.loads(record.path.read_text(encoding="utf-8"))
        self.assertEqual(data["status"], "complete")
        self.assertIs(data["inference_ran"], True)
        self.assertEqual(data["files_changed"], ["workspace/new.txt", "workspace/old.txt"])
        self.assertEqual(data["deleted_paths"], ["workspace/old.txt"])
        self.assertEqual(len(data["changed_file_sha256"]["workspace/new.txt"]), 64)

    def test_pre_turn_failure_has_reason_and_verified_empty_changes(self):
        record = self.start()
        record.finish(outcome="destination failed", pre_inference_failure=True)
        self.assertIs(record.data["inference_ran"], False)
        self.assertTrue(record.data["inference_reason"])
        self.assertEqual(record.data["files_changed"], [])

    def test_uncertain_provider_or_unavailable_snapshot_is_incomplete(self):
        record = self.start()
        self.receipt("uncertain")
        record.finish(outcome="provider failed", turn_id="turn_1")
        self.assertIsNone(record.data["inference_ran"])
        self.assertEqual(record.data["status"], "incomplete")
        (self.home / "workspace").rmdir()
        second = self.start()
        second.finish(outcome="destination failed", pre_inference_failure=True)
        self.assertIsNone(second.data["files_changed"])
        self.assertEqual(second.data["status"], "incomplete")

    def test_synthetic_bell_runs_through_runtime_and_records_provider(self):
        home = initialize_home(self.home / "synthetic", name="Bell record test")
        db = ContinuityDB(home / "memory" / "continuity.db")
        service = BellService(db, "bell-test", "hearth")
        due = datetime.now(UTC) + timedelta(minutes=5)
        bell = service.create(title="Test", purpose="look_around", prompt="Check the room",
            schedule_kind="once", schedule={"at": due.isoformat()}, timezone="UTC",
            created_by="resident:bell-test", delivery_interface="discord",
            delivery_target={"kind": "channel", "id": "123"})
        firing = service.claim_due(bell, fired_at=due)
        record = BellRunRecord(home, bell_id=bell.id, firing_event_id=firing.event_id, intended=bell.prompt)
        record.inference_started()
        message = build_bell_runtime_message(service, bell, firing.bell,
            room_id="hearth", firing_event_id=firing.event_id)
        result = CoreRuntime.from_home(home, fake=True).chat(message)
        record.finish(outcome="synthetic response generated", turn_id=result.turn_id)
        self.assertIs(record.data["inference_ran"], True)
        self.assertTrue(record.data["provider_calls"])
        self.assertEqual(record.data["status"], "complete")


if __name__ == "__main__":
    unittest.main()
