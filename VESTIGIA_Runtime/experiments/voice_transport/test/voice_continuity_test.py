"""Synthetic continuity tests; no provider, Discord, or real Archive calls."""
from __future__ import annotations

import os
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from evidence_bridge import snapshot_to_evidence
from vestigia.config import load_config
from vestigia.db import ContinuityDB
from vestigia.home import initialize_home
from vestigia.models import NormalizedMessage
from vestigia.providers.fake import FakeProvider
from vestigia.runtime import CoreRuntime
from vestigia.voice_continuity import VoiceEvidence, VoiceScope, append_voice_evidence
from vestigia.web_app import _display_speaker


class VoiceContinuityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="voice-continuity-fixture-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.db = ContinuityDB(self.root / "memory" / "continuity.db")
        self.db.initialize()
        self.scope = VoiceScope(provider="fixture-provider", session_id="fixture-session",
                                resident_id="fixture-resident", room_id="fixture-room",
                                guild_id="fixture-guild", channel_id="fixture-channel",
                                participant_id="fixture-human")
        self.input = VoiceEvidence(event_id="input-1", kind="input_transcript",
                                   text="Where is the lantern?", participant_id="fixture-human",
                                   start_ms=10, end_ms=500)

    def write(self, events, *, scope=None, authorized=None, disclosure_allowed=None, **kwargs):
        return append_voice_evidence(
            self.db, scope or self.scope, events, retention_consent=True,
            room_history_consent=True,
            authorized=authorized or (lambda candidate: candidate == self.scope),
            disclosure_allowed=disclosure_allowed or (lambda _candidate, _events: True), **kwargs,
        )

    def counts(self):
        with self.db.connect() as connection:
            turns = connection.execute("SELECT COUNT(*) FROM turns").fetchone()[0]
            has_index = connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='voice_evidence_events'"
            ).fetchone()
            indexed = connection.execute("SELECT COUNT(*) FROM voice_evidence_events").fetchone()[0] if has_index else 0
            return turns, indexed

    def has_voice_index(self):
        with self.db.connect() as connection:
            return bool(connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='voice_evidence_events'"
            ).fetchone())

    def test_separate_retention_and_room_history_consent_are_required(self):
        # No callback or database write is needed when retention is declined.
        self.assertEqual(append_voice_evidence(self.db, self.scope, [self.input]).status,
                         "retention_not_consented")
        self.assertEqual(append_voice_evidence(self.db, self.scope, [self.input],
                         retention_consent=True).status, "room_history_not_consented")
        with self.assertRaises(PermissionError):
            append_voice_evidence(self.db, self.scope, [self.input], retention_consent=True,
                                  room_history_consent=True, authorized=lambda _scope: False)
        with self.assertRaises(PermissionError):
            self.write([self.input], disclosure_allowed=lambda _scope, _events: False)
        with self.assertRaises(PermissionError):
            append_voice_evidence(self.db, self.scope, [self.input], retention_consent=True,
                                  room_history_consent=True, authorized=lambda _scope: True)
        self.assertEqual(self.counts(), (0, 0))
        self.assertFalse(self.has_voice_index())

    def test_evidence_is_distinct_and_never_stored_as_a_delivered_assistant_turn(self):
        events = [self.input,
                  VoiceEvidence("backend-1", "backend_draft", text="The lantern is blue."),
                  VoiceEvidence("output-1", "output_transcript", text="The light is blue.",
                                start_ms=600, end_ms=1300),
                  VoiceEvidence("interrupt-1", "interrupted", playback_ms=350)]
        result = self.write(events)
        self.assertEqual((result.inserted_events, result.duplicate_events), (4, 0))
        turns = self.db.recent_turns(self.scope.resident_id, self.scope.room_id, 10)
        self.assertEqual(len(turns), 1)
        self.assertEqual(turns[0]["speaker_role"], "system")
        content = turns[0]["content"]
        for fragment in ("automatically transcribed and provisional", "backend-generated text",
                         "provider-generated speech transcript", "playback interrupted",
                         "audience delivery unknown", "heard words unknown"):
            self.assertIn(fragment, content)
        self.assertEqual(turns[0]["metadata"]["delivery"], "unknown")
        self.assertFalse(turns[0]["metadata"]["audio_retained"])
        self.assertEqual(self.counts(), (1, 4))

    def test_retries_are_deduplicated_across_restarts_and_mixed_batches(self):
        first = self.write([self.input, self.input])
        self.assertEqual((first.inserted_events, first.duplicate_events), (1, 1))
        self.db = ContinuityDB(self.db.path)
        later = VoiceEvidence("input-2", "input_transcript", text=" ",
                              participant_id=self.scope.participant_id, start_ms=500, end_ms=501)
        second = self.write([self.input, later])
        self.assertEqual((second.inserted_events, second.duplicate_events), (1, 1))
        self.assertEqual(self.write([self.input, later]).status, "duplicate")
        self.assertEqual(self.counts(), (2, 2))

    def test_concurrent_retries_insert_each_event_once(self):
        with ThreadPoolExecutor(max_workers=6) as pool:
            results = list(pool.map(lambda _index: self.write([self.input]), range(12)))
        self.assertEqual(sum(result.inserted_events for result in results), 1)
        self.assertEqual(self.counts(), (1, 1))

    def test_conflicts_and_wrong_attribution_fail_without_partial_writes(self):
        self.write([self.input])
        second = replace(self.input, event_id="input-2", text="New evidence")
        changed = replace(self.input, text="Conflicting evidence")
        with self.assertRaisesRegex(ValueError, "conflicting"):
            self.write([second, changed])
        with self.assertRaises(PermissionError):
            self.write([replace(second, participant_id="different-human")])
        other_room = replace(self.scope, room_id="different-room")
        with self.assertRaisesRegex(ValueError, "conflicting"):
            self.write([self.input], scope=other_room, authorized=lambda _scope: True)
        self.assertEqual(self.counts(), (1, 1))

    def test_authorization_loss_during_write_rolls_back_evidence_and_index(self):
        calls = 0
        def changes(_scope):
            nonlocal calls
            calls += 1
            return calls < 3
        with self.assertRaises(PermissionError):
            self.write([self.input], authorized=changes)
        self.assertEqual(self.counts(), (0, 0))
        self.assertFalse(self.has_voice_index())

    def test_disclosure_revocation_during_write_rolls_back_evidence_and_index(self):
        calls = 0
        def changes(_scope, _events):
            nonlocal calls
            calls += 1
            return calls < 3
        with self.assertRaises(PermissionError):
            self.write([self.input], disclosure_allowed=changes)
        self.assertEqual(self.counts(), (0, 0))
        self.assertFalse(self.has_voice_index())

    def test_malformed_intervals_and_playback_payloads_are_rejected(self):
        invalid = [replace(self.input, end_ms=0), replace(self.input, start_ms=True),
                   VoiceEvidence("bad-1", "interrupted", text="unexpected", playback_ms=1),
                   VoiceEvidence("bad-2", "playback_progress", playback_ms=-1)]
        for event in invalid:
            with self.subTest(event_id=event.event_id), self.assertRaises(ValueError):
                self.write([event])
        self.assertEqual(self.counts(), (0, 0))

    def test_existing_history_survives_adding_the_evidence_index(self):
        self.db.add_turn(resident_id=self.scope.resident_id, room_id=self.scope.room_id,
                         speaker_role="user", speaker_id="fixture-human", content="Existing history",
                         interface="web")
        self.assertFalse(self.has_voice_index())
        self.db.initialize()
        result = self.write([self.input])
        self.assertEqual(result.inserted_events, 1)
        turns = self.db.recent_turns(self.scope.resident_id, self.scope.room_id, 10)
        self.assertEqual(turns[0]["content"], "Existing history")
        self.assertEqual(self.counts(), (2, 1))

    def test_coordinator_snapshot_crosses_the_language_boundary_without_claiming_delivery(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("Node is needed for the coordinator integration fixture")
        script = r'''
const { LiveDelegationCoordinator } = require('./delegation.cjs');
const c = new LiveDelegationCoordinator({
  sessionId: 'fixture-session', guildId: 'fixture-guild', channelId: 'fixture-channel',
  participantId: 'fixture-human', settleMs: 0, isAuthorized: () => true, send: () => {},
  backend: { readOnly: true, persistsTranscripts: false, async run(request) {
    process.stdout.write(JSON.stringify(request)); return {text: 'fixture'};
  } }
});
c.handle({type:'session.input_transcript.delta',event_id:'input-1',delta:'A lantern',start_ms:1,end_ms:10});
c.handle({type:'session.output_transcript.delta',event_id:'output-1',delta:'Maybe blue',start_ms:11,end_ms:20});
c.handle({type:'session.delegation.created',offset_ms:30,delegation:{id:'request-1',target:'client'}});
setTimeout(() => c.close(), 20);
'''
        env = {key: os.environ[key] for key in ("SYSTEMROOT", "WINDIR", "TEMP", "TMP", "PATH") if key in os.environ}
        child = subprocess.run([node, "-e", script], cwd=Path(__file__).resolve().parents[1], env=env,
                               capture_output=True, text=True, timeout=10, check=True)
        snapshot = json.loads(child.stdout)
        evidence = snapshot_to_evidence(self.scope, snapshot)
        self.assertEqual([event.event_id for event in evidence], ["input-1", "output-1"])
        self.assertEqual(self.write(evidence).inserted_events, 2)
        self.assertEqual(self.write(evidence).status, "duplicate")
        turns = self.db.recent_turns(self.scope.resident_id, self.scope.room_id, 5)
        self.assertIn("audience delivery unknown", turns[0]["content"])
        tampered = {**snapshot, "fragments": [dict(fragment) for fragment in snapshot["fragments"]]}
        tampered["fragments"][1]["delivery"] = "confirmed"
        with self.assertRaises(ValueError):
            snapshot_to_evidence(self.scope, tampered)
        tampered = {**snapshot, "fragments": [dict(fragment) for fragment in snapshot["fragments"]]}
        tampered["fragments"][0]["audio"] = "must not be accepted"
        with self.assertRaises(ValueError):
            snapshot_to_evidence(self.scope, tampered)
        with self.assertRaises(PermissionError):
            snapshot_to_evidence(replace(self.scope, channel_id="different-channel"), snapshot)

    def test_deleting_a_turn_removes_its_deduplication_index(self):
        result = self.write([self.input])
        with self.db.connect() as connection:
            connection.execute("DELETE FROM turns WHERE id=?", (result.turn_id,))
        self.assertEqual(self.counts(), (0, 0))

    def test_room_history_reaches_a_text_turn_and_keeps_cache_prefix_stable(self):
        env = {"VESTIGIA_CONTEXT_MCP_ENABLED": "false", "VESTIGIA_CURATION_ENABLED": "false"}
        with patch.dict(os.environ, env, clear=True), patch(
            "subprocess.Popen", side_effect=AssertionError("fixture must not start subprocesses")
        ):
            home = initialize_home(self.root / "home", name="Fixture Resident")
            provider = FakeProvider(["Let's continue the lantern conversation."])
            runtime = CoreRuntime(load_config(home), provider=provider, fake=True)
            scope = replace(self.scope, resident_id=runtime.resident_id, room_id=runtime.room_id)
            message = NormalizedMessage(content="Let's pick up where we left off.",
                                        room_id=runtime.room_id, interface="web")
            before = runtime.assembler.assemble(message, state=runtime.state, persist_receipt=False)
            saved = append_voice_evidence(runtime.db, scope, [self.input,
                VoiceEvidence("output-1", "output_transcript", text="It may be blue.",
                              start_ms=600, end_ms=900)], retention_consent=True,
                room_history_consent=True, authorized=lambda candidate: candidate == scope,
                disclosure_allowed=lambda _candidate, _events: True)
            after = runtime.assembler.assemble(message, state=runtime.state, persist_receipt=False)
            self.assertIsNotNone(before.cache_breakpoint)
            self.assertEqual(before.cache_breakpoint, after.cache_breakpoint)
            runtime.chat(message)
            prompt = "\n".join(str(item["content"]) for item in provider.requests[0].messages)
            self.assertIn("Where is the lantern?", prompt)
            self.assertIn("automatically transcribed and provisional", prompt)
            self.assertIn("audience delivery unknown", prompt)
            saved_turn = next(t for t in runtime.db.recent_turns(runtime.resident_id, runtime.room_id, 10)
                              if t["id"] == saved.turn_id)
            self.assertEqual(_display_speaker(saved_turn, resident_name="Resident", human_name="Human"),
                             "Voice evidence")
            cards = runtime.house._progressive_search_cards("lantern", scope="recent_conversation", limit=10)
            card = next(item for item in cards if item["reference"] == saved.turn_id)
            self.assertEqual(card["authority"], "voice_evidence_provisional")
            self.assertTrue(card["title"].startswith("voice evidence"))
            text_card = next(item for item in cards if item["reference"] != saved.turn_id)
            self.assertEqual(text_card["authority"], "verbatim_transcript")
            capsule = runtime.assembler._compressed_transcript_layer(
                1000, verbatim_turns=0, source_turns=10, current_turn_id="not-a-turn")
            self.assertIn("VOICE EVIDENCE", capsule.text)
            self.assertIn("do not establish what anyone heard", capsule.text)


if __name__ == "__main__":
    unittest.main()
