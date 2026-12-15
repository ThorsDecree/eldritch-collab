"""Synthetic lease and concurrent bridge tests; no network or real audio."""
from __future__ import annotations

from queue import Empty, Queue
from dataclasses import replace
from pathlib import Path
import sys
import tempfile
from threading import Event, Thread
from time import monotonic
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from session_bridge import AudienceLease, GovernedSessionBridge
from vestigia.db import ContinuityDB
from vestigia.voice_authority import VoiceDraft
from vestigia.voice_disclosure import VoiceRequestGrant
from vestigia.voice_continuity import VoiceScope
from vestigia.voice_governor import VoiceSessionConsent, VoiceSessionLimits
from runtime_target import VoiceRuntimeTarget


class AudienceLeaseTests(unittest.TestCase):
    def setUp(self):
        self.scope = VoiceScope("fixture", "session-1", "resident-1", "room-1",
                                "guild-1", "channel-1", "human-1")
        self.identity = {"sessionId": "session-1", "guildId": "guild-1", "channelId": "channel-1",
                         "participantId": "human-1", "botId": "bot-1"}
        self.now = 100.0

    def lease(self):
        return AudienceLease(self.scope, "bot-1", seconds=2, clock=lambda: self.now)

    def test_requires_exact_scope_members_and_fresh_sequential_updates(self):
        lease = self.lease()
        self.assertFalse(lease.allowed(self.scope, "bot-1"))
        self.assertTrue(lease.refresh(1, self.identity, ["human-1", "bot-1"]))
        self.assertTrue(lease.allowed(self.scope, "bot-1"))
        self.assertFalse(lease.allowed(self.scope, "other-bot"))
        self.now += 1
        self.assertTrue(lease.refresh(2, self.identity, ["bot-1", "human-1"]))
        self.assertFalse(lease.refresh(2, self.identity, ["human-1", "bot-1"]))
        self.assertFalse(lease.refresh(3, self.identity, ["human-1", "bot-1"]))
        self.assertFalse(lease.allowed(self.scope, "bot-1"))

    def test_expiry_wrong_scope_entrant_and_clock_regression_cannot_reauthorize(self):
        cases = [
            (lambda: self.now.__add__(3), self.identity, ["human-1", "bot-1"]),
            (lambda: self.now, {**self.identity, "channelId": "wrong"}, ["human-1", "bot-1"]),
            (lambda: self.now, self.identity, ["human-1", "bot-1", "entrant"]),
            (lambda: self.now - 1, self.identity, ["human-1", "bot-1"]),
        ]
        for clock, identity, members in cases:
            with self.subTest(identity=identity, members=members):
                self.now = 100
                lease = self.lease()
                self.assertTrue(lease.refresh(1, self.identity, ["human-1", "bot-1"]))
                self.now = clock()
                self.assertFalse(lease.refresh(2, identity, members))
                self.now = 100
                self.assertFalse(lease.refresh(3, self.identity, ["human-1", "bot-1"]))


class GovernedBridgeTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="voice-bridge-fixture-")
        self.addCleanup(temporary.cleanup)
        home = Path(temporary.name) / "home"
        db = ContinuityDB(home / "memory" / "continuity.db")
        db.initialize()
        self.scope = VoiceScope("fixture", "session-1", "resident-1", "room-1",
                                "guild-1", "channel-1", "human-1")
        self.identity = {"sessionId": "session-1", "guildId": "guild-1", "channelId": "channel-1",
                         "participantId": "human-1", "botId": "bot-1"}
        self.events = Queue()
        self.request_stages = []
        runtime = SimpleNamespace(
            db=db,
            home=home,
            config=SimpleNamespace(home_path=home),
            resident_id=self.scope.resident_id,
            room_id=self.scope.room_id,
        )
        runtime_target = VoiceRuntimeTarget(
            runtime_id="session-bridge-fixture",
            home_path=home,
            resident_id=self.scope.resident_id,
            room_id=self.scope.room_id,
        )
        self.bridge = GovernedSessionBridge(
            runtime, self.scope, bot_id="bot-1", runtime_target=runtime_target,
            limits=VoiceSessionLimits(30, 2, 4, 2, 5000, 1200, 20, 1000),
            consent=VoiceSessionConsent(True, True, True, True), files=[],
            disclosure_allowed=lambda *_: True,
            context_review=lambda preview: VoiceRequestGrant.for_review(preview, approved=True),
            emit=self.events.put, lease_seconds=2.0)
        self.addCleanup(self.bridge.close)

    def heartbeat(self, sequence=1, members=None):
        self.bridge.receive({"type": "lease", "sequence": sequence, "identity": self.identity,
                             "members": members if members is not None else ["human-1", "bot-1"]})

    def start(self):
        self.heartbeat()
        self.assertEqual(self.events.get(timeout=2), {"type": "lease_ack", "sequence": 1})
        self.assertEqual(self.events.get(timeout=2), {"type": "ready"})

    def next_protocol_event(self, timeout=2):
        deadline = monotonic() + timeout
        while True:
            event = self.events.get(timeout=max(0, deadline - monotonic()))
            if event.get("type") == "request_stage":
                self.request_stages.append(event)
                continue
            return event

    def test_valid_request_returns_draft_only_while_lease_active(self):
        self.start()
        draft = VoiceDraft("turn", "Synthetic draft.", "fake", "fake")
        result = SimpleNamespace(status="completed", draft=draft)
        with patch("session_bridge.governed_preview", return_value=result) as preview:
            self.bridge.receive({"type": "delegate", "requestId": 1, "snapshot": {"fixture": True}})
            self.assertEqual(self.next_protocol_event(), {"type": "result", "requestId": 1,
                                                          "status": "completed", "text": "Synthetic draft."})
        self.assertEqual([event["stage"] for event in self.request_stages], [
            "target_precheck", "audience_lease_check", "session_authorization_check",
            "target_postcheck", "result_ready", "result_send",
        ])
        preview.assert_called_once()

    def test_entrant_during_blocked_backend_stops_and_suppresses_result(self):
        self.start()
        entered, release = Event(), Event()
        self.addCleanup(release.set)
        def delayed(*_args, **_kwargs):
            entered.set()
            release.wait(2)
            return SimpleNamespace(status="completed", draft=VoiceDraft("turn", "Do not relay.", "fake", "fake"))
        with patch("session_bridge.governed_preview", side_effect=delayed):
            self.bridge.receive({"type": "delegate", "requestId": 1, "snapshot": {}})
            self.assertTrue(entered.wait(2))
            self.heartbeat(2, ["human-1", "bot-1", "entrant"])
            self.assertEqual(self.next_protocol_event(), {"type": "stop", "reason": "audience_changed"})
            release.set()
            with self.assertRaises(Empty):
                self.events.get(timeout=0.15)

    def test_missing_heartbeat_requests_stop_without_followup_work(self):
        self.bridge.lease.seconds = 0.35
        self.start()
        governor = self.bridge._governor
        disconnect = governor._disconnect
        disconnect_entered, release_disconnect = Event(), Event()
        self.addCleanup(release_disconnect.set)
        def blocked_disconnect(reason):
            result = disconnect(reason)
            disconnect_entered.set()
            release_disconnect.wait(2)
            return result
        governor._disconnect = blocked_disconnect
        self.assertEqual(self.events.get(timeout=2), {"type": "stop", "reason": "transport_error"})
        self.assertTrue(disconnect_entered.wait(2))
        self.heartbeat(2)
        with self.assertRaises(Empty):
            self.events.get(timeout=0.15)
        watcher = self.bridge._watch_thread
        self.assertIsNotNone(watcher)
        close_returned = Event()
        closer = Thread(target=lambda: (self.bridge.close(), close_returned.set()), daemon=True)
        closer.start()
        self.assertFalse(close_returned.wait(0.05))
        release_disconnect.set()
        closer.join(timeout=2)
        self.assertTrue(close_returned.is_set())
        self.assertFalse(watcher.is_alive())

    def test_nonsequential_or_concurrent_requests_close_the_session(self):
        self.start()
        self.bridge.receive({"type": "delegate", "requestId": 2, "snapshot": {}})
        self.assertEqual(self.events.get(timeout=2), {"type": "stop", "reason": "transport_error"})

    def test_concurrent_request_closes_and_suppresses_the_first(self):
        self.start()
        entered, release = Event(), Event()
        self.addCleanup(release.set)
        def delayed(*_args, **_kwargs):
            entered.set()
            release.wait(2)
            return SimpleNamespace(status="completed", draft=VoiceDraft("turn", "Do not relay.", "fake", "fake"))
        with patch("session_bridge.governed_preview", side_effect=delayed):
            self.bridge.receive({"type": "delegate", "requestId": 1, "snapshot": {}})
            self.assertTrue(entered.wait(2))
            self.bridge.receive({"type": "delegate", "requestId": 2, "snapshot": {}})
            self.assertEqual(self.next_protocol_event(), {"type": "stop", "reason": "transport_error"})
            release.set()
            with self.assertRaises(Empty):
                self.events.get(timeout=0.15)

    def test_missing_consent_cannot_open_a_session(self):
        self.bridge.consent = replace(self.bridge.consent, backend_inference=False)
        self.heartbeat()
        self.assertEqual(self.events.get(timeout=2), {"type": "stop", "reason": "transport_error"})
        with self.bridge.runtime.db.connect() as connection:
            self.assertIsNone(connection.execute("SELECT 1 FROM sqlite_master WHERE name='voice_session_governor'").fetchone())


if __name__ == "__main__":
    unittest.main()
