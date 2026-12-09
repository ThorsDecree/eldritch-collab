"""Voice tool-boundary tests against a disposable Runtime and mocked MCP."""
from __future__ import annotations

import hashlib
import json
import os
import sys
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from governed_preview import governed_preview
from runtime_preview import preview_snapshot
from vestigia.bell_retrieval import resolve_retrieval_request
from vestigia.config import load_config
from vestigia.context_sources import ContextSourceResult
from vestigia.home import initialize_home
from vestigia.mcp_context_source import VestigiaArchiveMcpSource
from vestigia.models import NormalizedMessage, ProviderRequest
from vestigia.providers.fake import FakeProvider
from vestigia.runtime import CoreRuntime
from vestigia.voice_authority import VoiceAccessDenied, VoiceArchiveFile, VoiceReadAuthority
from vestigia.voice_continuity import VoiceScope
from vestigia.voice_governor import VoiceSessionConsent, VoiceSessionGovernor, VoiceSessionLimits
from vestigia.voice_disclosure import VoiceRequestGrant


def approve_fixture_request(preview):
    """The fixture owns all synthetic context; this is not real consent."""
    return VoiceRequestGrant.for_review(preview, approved=True)


class ManualTimer:
    def __init__(self, _delay, callback):
        self.callback = callback
        self.cancelled = False
    def start(self):
        pass
    def cancel(self):
        self.cancelled = True


class VoiceAuthorityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="voice-authority-fixture-")
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        archive = root / "archive"
        archive.mkdir()
        env = {key: os.environ[key] for key in ("SYSTEMROOT", "WINDIR", "TEMP", "TMP", "PATH") if key in os.environ}
        env.update({"VESTIGIA_CONTEXT_MCP_ENABLED": "true",
                    "VESTIGIA_CONTEXT_MCP_LIVE_ARCHIVE_ROOT": str(archive),
                    "VESTIGIA_CURATION_ENABLED": "false"})
        env_patch = patch.dict(os.environ, env, clear=True)
        env_patch.start()
        self.addCleanup(env_patch.stop)
        for index, guard in enumerate([
            patch("subprocess.Popen", side_effect=AssertionError("fixture must not start subprocesses")),
            patch.object(VestigiaArchiveMcpSource, "retrieve", return_value=ContextSourceResult(
                source_name="vestigia_archive_mcp", layer_name="archive_mcp_context", query="fixture",
                items=(), budget_tokens=500, required=False, authority="archive_record_scoped")),
        ]):
            started = guard.start()
            if index == 1:
                self.context_retrieve = started
            self.addCleanup(guard.stop)
        self.content = "The synthetic lantern is blue."
        self.path = "Shared/lantern.md"
        self.digest = hashlib.sha256(self.content.encode()).hexdigest()
        self.result = self.mcp_result(self.content)
        self.mcp_patch = patch.object(VestigiaArchiveMcpSource, "call_tool", return_value=self.result)
        self.mcp = self.mcp_patch.start()
        self.addCleanup(self.mcp_patch.stop)
        home = initialize_home(root / "home", name="Fixture Resident")
        self.provider = FakeProvider([])
        self.runtime = CoreRuntime(load_config(home), provider=self.provider, fake=True)
        self.scope = VoiceScope(provider="fixture", session_id="session-1", resident_id=self.runtime.resident_id,
                                room_id=self.runtime.room_id, guild_id="guild-1", channel_id="channel-1",
                                participant_id="human-1")
        self.metadata = {"interface": "discord_voice", "invocation": "voice_delegation",
                         "resident_id": self.scope.resident_id, "room_id": self.scope.room_id,
                         "guild_id": self.scope.guild_id, "channel_id": self.scope.channel_id,
                         "participant_id": self.scope.participant_id, "voice_session_id": self.scope.session_id,
                         "voice_delegation_id": "delegation-1",
                         "delivery_target": {"kind": "discord_voice_channel", "id": self.scope.channel_id}}

    def mcp_result(self, content):
        raw = content.encode("utf-8")
        return {"tool": "archive.read_text", "structured_content": {
            "source": "live", "path": self.path, "content": content, "size": len(raw),
            "byte_start": 0, "byte_end": len(raw), "content_sha256": hashlib.sha256(raw).hexdigest(),
            "snapshot_status": "same_snapshot", "next_cursor": None,
        }, "text_blocks": [], "image_blocks": []}

    def authority(self, *, active=lambda _scope, _delegation: True,
                  disclosure=lambda _scope, _text: True, context_review=approve_fixture_request,
                  max_reads=2, max_model_calls=2):
        return VoiceReadAuthority(scope=self.scope, delegation_id="delegation-1",
            files=[VoiceArchiveFile("live", self.path, self.digest)], active=active,
            disclosure_allowed=disclosure, context_review=context_review, audit_retention_consent=True, max_reads=max_reads,
            max_model_calls=max_model_calls)

    def action(self, **overrides):
        return {"action": "mcp.archive.read_text", "source": "live", "path": self.path,
                "max_chars": 1000, "after": "continue", **overrides}

    def run_turn(self, replies, authority=None, metadata=None):
        self.provider.replies.clear()
        self.provider.replies.extend(replies)
        message = NormalizedMessage(content="Synthetic voice: look up the lantern.",
                                    interface="discord_voice", speaker_id=self.scope.participant_id,
                                    room_id=self.scope.room_id)
        assembly = self.runtime.assembler.assemble(message, state=self.runtime.state, persist_receipt=False)
        return self.runtime._complete_with_house_tools(
            turn_id=assembly.turn_id, model_route="default", messages=assembly.messages,
            metadata=metadata or self.metadata, context_assembly=assembly, voice_authority=authority,
        ), assembly

    @staticmethod
    def envelope(payload, kind="TOOL_ACTION"):
        return "[[" + kind + " " + json.dumps(payload) + "]]"

    def snapshot(self):
        def fragment(event_id, sequence, kind, participant, text):
            return {"eventId": event_id, "sequence": sequence, "kind": kind,
                    "participantId": participant, "text": text, "startMs": sequence,
                    "endMs": sequence + 1, "delivery": None if participant else "unknown"}
        return {"sessionId": self.scope.session_id, "guildId": self.scope.guild_id,
                "channelId": self.scope.channel_id, "participantId": self.scope.participant_id,
                "delegationId": "delegation-1", "offsetMs": 50,
                "fragments": [fragment("old", 1, "participant_transcript", "human-1", "Old request."),
                              fragment("part-1", 2, "participant_transcript", "human-1", "Find"),
                              fragment("space", 3, "participant_transcript", "human-1", " "),
                              fragment("output", 4, "generated_audio_transcript", None, "Unheard fixture."),
                              fragment("part-2", 5, "participant_transcript", "human-1", "lantern")],
                "freshInputSequences": [2, 3, 5], "transcriptCompleteness": "provisional",
                "generatedAudioDelivery": "unknown"}

    def governor(self, disconnect=None):
        session = VoiceSessionGovernor.open(
            self.runtime.db, self.scope, bot_id="bot-1", consent=VoiceSessionConsent(True, True, True, True),
            limits=VoiceSessionLimits(30, 2, 4, 2, 5000, 1200, 20, 1000),
            audience_ok=lambda *_: True, disconnect=disconnect or (lambda _reason: True),
            timer_factory=ManualTimer,
        )
        self.addCleanup(session.stop)
        return session

    def test_authorized_read_uses_existing_tool_pipeline_and_returns_only_a_draft(self):
        (reply, _receipts, attachments, reactions), assembly = self.run_turn(
            [self.envelope(self.action()), "The synthetic lantern is blue."], self.authority())
        self.assertEqual(reply.text, "The synthetic lantern is blue.")
        self.assertEqual((attachments, reactions), ([], []))
        self.assertEqual(len(self.provider.requests), 2)
        self.assertIn(self.content, json.dumps(self.provider.requests[1].messages))
        self.assertEqual(self.provider.requests[0].cache_breakpoint, assembly.cache_breakpoint)
        self.assertEqual(self.runtime.db.recent_turns(self.runtime.resident_id, self.runtime.room_id, 10), [])
        self.context_retrieve.assert_not_called()
        self.mcp.assert_called_once_with("archive.read_text", {"source": "live", "path": self.path})
        receipts = self.runtime.house.legible.list_receipts(action="mcp.archive.read_text")
        self.assertEqual(receipts[0]["status"], "succeeded")

    def test_preview_builds_attributed_context_and_returns_unspoken_draft(self):
        self.provider.replies.extend([self.envelope(self.action()), "The synthetic lantern is blue."])
        message = NormalizedMessage(content="Look up the lantern.", interface="discord_voice",
                                    speaker_id=self.scope.participant_id, room_id=self.scope.room_id)
        with patch.object(self.runtime.assembler, "assemble", wraps=self.runtime.assembler.assemble) as assemble:
            draft = self.runtime.preview_voice_draft(message, authority=self.authority())
        voice_message = assemble.call_args.args[0]
        self.assertEqual(resolve_retrieval_request(voice_message).semantic_seed, "Look up the lantern.")
        self.assertEqual(draft.text, "The synthetic lantern is blue.")
        self.assertEqual(draft.delivery, "unknown")
        prompt = json.dumps(self.provider.requests[0].messages)
        self.assertIn("Automatic voice transcript", prompt)
        self.assertIn("Look up the lantern.", prompt)
        self.assertIsNotNone(self.provider.requests[0].cache_breakpoint)
        self.assertEqual(self.runtime.db.recent_turns(self.runtime.resident_id, self.runtime.room_id, 10), [])
        self.context_retrieve.assert_not_called()

    def test_prepared_voice_request_can_be_reviewed_without_holding_the_runtime_lock(self):
        message = NormalizedMessage(content="Synthetic prepared speech.", interface="discord_voice",
                                    speaker_id=self.scope.participant_id, room_id=self.scope.room_id)
        authority = self.authority(context_review=lambda _preview: None)
        preparation = self.runtime.prepare_voice_draft(message, authority=authority)
        review = preparation.inspect()
        self.assertEqual(self.provider.requests, [])
        def acquire_runtime():
            with self.runtime._lock:
                return True
        with ThreadPoolExecutor(max_workers=1) as executor:
            self.assertTrue(executor.submit(acquire_runtime).result(timeout=2))
        self.provider.replies.append("Synthetic unspoken draft.")
        result = self.runtime.complete_prepared_voice_draft(
            preparation, authority=authority, grant=VoiceRequestGrant.for_review(review, approved=True))
        self.assertEqual((result.text, result.delivery), ("Synthetic unspoken draft.", "unknown"))
        self.assertEqual([(item.role, item.content) for item in review.messages],
                         [(item["role"], item["content"]) for item in self.provider.requests[0].messages])
        self.assertEqual(review.cache_breakpoint, self.provider.requests[0].cache_breakpoint)
        with self.assertRaises(VoiceAccessDenied):
            preparation.inspect()
        self.assertEqual(self.runtime.db.recent_turns(self.runtime.resident_id, self.runtime.room_id, 10), [])

    def test_prepared_voice_request_is_refused_if_context_or_destination_changes(self):
        message = NormalizedMessage(content="Synthetic prepared speech.", interface="discord_voice",
                                    speaker_id=self.scope.participant_id, room_id=self.scope.room_id)
        authority = self.authority()
        preparation = self.runtime.prepare_voice_draft(message, authority=authority)
        grant = VoiceRequestGrant.for_review(preparation.inspect(), approved=True)
        (self.runtime.home / "identity" / "identity_context.md").write_text(
            "Synthetic changed private identity.", encoding="utf-8")
        with self.assertRaises(VoiceAccessDenied):
            self.runtime.complete_prepared_voice_draft(preparation, authority=authority, grant=grant)
        self.assertEqual(self.provider.requests, [])

        preparation = self.runtime.prepare_voice_draft(message, authority=authority)
        grant = VoiceRequestGrant.for_review(preparation.inspect(), approved=True)
        self.provider.admission_identity = lambda _route: {"provider": "fake", "model": "different-model"}
        with self.assertRaises(VoiceAccessDenied):
            self.runtime.complete_prepared_voice_draft(preparation, authority=authority, grant=grant)
        self.assertEqual(self.provider.requests, [])

    def test_preparation_rejects_wrong_grant_authority_revocation_cancel_and_expiry(self):
        message = NormalizedMessage(content="Synthetic prepared speech.", interface="discord_voice",
                                    speaker_id=self.scope.participant_id, room_id=self.scope.room_id)
        active = {"value": True}
        authority = self.authority(active=lambda *_: active["value"])
        preparation = self.runtime.prepare_voice_draft(message, authority=authority)
        review = preparation.inspect()
        grant = VoiceRequestGrant.for_review(review, approved=True)
        with self.assertRaises(VoiceAccessDenied):
            self.runtime.complete_prepared_voice_draft(preparation, authority=authority,
                                                       grant=VoiceRequestGrant("0" * 64))
        with self.assertRaises(VoiceAccessDenied):
            self.runtime.complete_prepared_voice_draft(preparation, authority=self.authority(), grant=grant)
        active["value"] = False
        with self.assertRaises(VoiceAccessDenied):
            preparation.inspect()
        with self.assertRaises(VoiceAccessDenied):
            self.runtime.complete_prepared_voice_draft(preparation, authority=authority, grant=grant)
        self.assertFalse(preparation.cancel())

        active["value"] = True
        preparation = self.runtime.prepare_voice_draft(message, authority=authority)
        grant = VoiceRequestGrant.for_review(preparation.inspect(), approved=True)
        self.assertTrue(preparation.cancel())
        with self.assertRaises(VoiceAccessDenied):
            self.runtime.complete_prepared_voice_draft(preparation, authority=authority, grant=grant)

        with patch("vestigia.voice_preflight.monotonic") as clock:
            clock.return_value = 100.0
            preparation = self.runtime.prepare_voice_draft(message, authority=authority, lifetime_seconds=2)
            grant = VoiceRequestGrant.for_review(preparation.inspect(), approved=True)
            clock.return_value = 102.0
            with self.assertRaises(VoiceAccessDenied):
                self.runtime.complete_prepared_voice_draft(preparation, authority=authority, grant=grant)
        self.assertEqual(self.provider.requests, [])

    def test_concurrent_prepared_dispatch_uses_one_request(self):
        message = NormalizedMessage(content="Synthetic prepared speech.", interface="discord_voice",
                                    speaker_id=self.scope.participant_id, room_id=self.scope.room_id)
        authority = self.authority()
        preparation = self.runtime.prepare_voice_draft(message, authority=authority)
        grant = VoiceRequestGrant.for_review(preparation.inspect(), approved=True)
        self.provider.replies.append("One synthetic draft.")
        def dispatch():
            try:
                return self.runtime.complete_prepared_voice_draft(preparation, authority=authority, grant=grant).text
            except VoiceAccessDenied:
                return "denied"
        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(lambda _: dispatch(), range(2)))
        self.assertCountEqual(results, ["One synthetic draft.", "denied"])
        self.assertEqual(len(self.provider.requests), 1)

    def test_preparation_refuses_review_and_dispatch_after_governor_revokes_audience(self):
        session = self.governor()
        self.assertEqual(session.claim("delegation-1").status, "claimed")
        authority = self.authority(active=session.is_authorized)
        message = NormalizedMessage(content="Synthetic prepared speech.", interface="discord_voice",
                                    speaker_id=self.scope.participant_id, room_id=self.scope.room_id)
        preparation = self.runtime.prepare_voice_draft(message, authority=authority)
        grant = VoiceRequestGrant.for_review(preparation.inspect(), approved=True)
        session.observe_members(guild_id="guild-1", channel_id="channel-1",
                                member_ids=["human-1", "bot-1", "entrant"])
        with self.assertRaises(VoiceAccessDenied):
            preparation.inspect()
        with self.assertRaises(VoiceAccessDenied):
            self.runtime.complete_prepared_voice_draft(preparation, authority=authority, grant=grant)
        self.assertEqual(self.provider.requests, [])
        self.assertEqual(VoiceSessionGovernor.inspect_claim(self.runtime.db, self.scope, "delegation-1"),
                         "uncertain")

    def test_expiry_drops_the_preparations_own_reference_but_not_a_reviewers_copy(self):
        message = NormalizedMessage(content="Synthetic prepared speech.", interface="discord_voice",
                                    speaker_id=self.scope.participant_id, room_id=self.scope.room_id)
        preparation = self.runtime.prepare_voice_draft(message, authority=self.authority(), lifetime_seconds=1)
        review = preparation.inspect()
        self.assertTrue(preparation._timer.finished.wait(5))
        self.assertIsNone(preparation._values)
        with self.assertRaises(VoiceAccessDenied):
            preparation.inspect()
        self.assertIn("Synthetic prepared speech.", " ".join(item.content for item in review.messages))

    def test_prepared_grant_does_not_approve_a_later_tool_result(self):
        message = NormalizedMessage(content="Synthetic prepared speech.", interface="discord_voice",
                                    speaker_id=self.scope.participant_id, room_id=self.scope.room_id)
        authority = self.authority(context_review=lambda _preview: None)
        preparation = self.runtime.prepare_voice_draft(message, authority=authority)
        grant = VoiceRequestGrant.for_review(preparation.inspect(), approved=True)
        self.provider.replies.extend([self.envelope(self.action()), "must not run"])
        with self.assertRaises(VoiceAccessDenied):
            self.runtime.complete_prepared_voice_draft(preparation, authority=authority, grant=grant)
        self.assertEqual(len(self.provider.requests), 1)
        self.assertEqual(self.mcp.call_count, 1)

    def test_snapshot_uses_only_fresh_attributed_speech_and_preserves_spaces(self):
        snapshot = self.snapshot()
        self.provider.replies.extend([self.envelope(self.action()), "The synthetic lantern is blue."])
        draft = preview_snapshot(self.runtime, snapshot, authority=self.authority())
        self.assertEqual(draft.delivery, "unknown")
        prompt = json.dumps(self.provider.requests[0].messages)
        self.assertIn("Find lantern", prompt)
        self.assertNotIn("Old request.", prompt)
        self.assertNotIn("Unheard fixture.", prompt)
        for bad in ([4], [2, 2], [2, 99]):
            with self.subTest(fresh=bad), self.assertRaises(VoiceAccessDenied):
                preview_snapshot(self.runtime, {**snapshot, "freshInputSequences": bad}, authority=self.authority())

    def test_governed_preview_claims_once_and_never_replays_a_draft(self):
        session = self.governor()
        self.provider.replies.extend([self.envelope(self.action()), "The synthetic lantern is blue."])
        file = VoiceArchiveFile("live", self.path, self.digest)
        first = governed_preview(self.runtime, self.snapshot(), governor=session, files=[file],
                                 disclosure_allowed=lambda *_: True, context_review=approve_fixture_request)
        self.assertEqual(first.status, "completed")
        self.assertEqual(first.draft.delivery, "unknown")
        duplicate = governed_preview(self.runtime, self.snapshot(), governor=session, files=[file],
                                     disclosure_allowed=lambda *_: True, context_review=approve_fixture_request)
        self.assertEqual((duplicate.status, duplicate.previous_status, duplicate.draft),
                         ("duplicate", "completed", None))
        self.assertEqual(len(self.provider.requests), 2)
        self.assertEqual(self.mcp.call_count, 1)
        self.assertEqual(self.runtime.db.recent_turns(self.runtime.resident_id, self.runtime.room_id, 10), [])
        with self.runtime.db.connect() as connection:
            rows = connection.execute("SELECT * FROM voice_delegation_claims").fetchall()
        self.assertNotIn("Find lantern", str([dict(row) for row in rows]))

    def _assert_runtime_lock_available(self):
        def acquire_runtime_lock():
            with self.runtime._lock:
                return True

        executor = ThreadPoolExecutor(max_workers=1)
        future = executor.submit(acquire_runtime_lock)
        try:
            self.assertTrue(future.result(timeout=2))
        finally:
            executor.shutdown(wait=False, cancel_futures=True)

    def test_governed_preflight_reviews_each_request_outside_lock_after_claim(self):
        session = self.governor()
        self.provider.replies.extend([self.envelope(self.action()), "The synthetic lantern is blue."])
        review_rounds = []

        def review(preview):
            round_index = json.loads(preview.metadata_json)["house_tool_round"]
            review_rounds.append(round_index)
            self.assertTrue(session.is_authorized(self.scope, "delegation-1"))
            self.assertEqual(round_index, len(self.provider.requests))
            self._assert_runtime_lock_available()
            return approve_fixture_request(preview)

        result = governed_preview(
            self.runtime,
            self.snapshot(),
            governor=session,
            files=[VoiceArchiveFile("live", self.path, self.digest)],
            disclosure_allowed=lambda *_: True,
            context_review=review,
        )
        self.assertEqual("completed", result.status)
        self.assertEqual([0, 1], review_rounds)
        self.assertEqual(2, len(self.provider.requests))

    def test_follow_up_review_releases_lock_and_rechecks_withdrawn_consent(self):
        disconnects = []
        session = self.governor(disconnect=lambda reason: disconnects.append(reason) or True)
        self.provider.replies.extend([self.envelope(self.action()), "must not run after withdrawal"])
        review_rounds = []

        def review(preview):
            round_index = json.loads(preview.metadata_json)["house_tool_round"]
            review_rounds.append(round_index)
            self._assert_runtime_lock_available()
            if round_index == 1:
                session.stop("consent_withdrawn")
            return approve_fixture_request(preview)

        with self.assertRaises(VoiceAccessDenied):
            governed_preview(
                self.runtime,
                self.snapshot(),
                governor=session,
                files=[VoiceArchiveFile("live", self.path, self.digest)],
                disclosure_allowed=lambda *_: True,
                context_review=review,
            )

        self.assertEqual([0, 1], review_rounds)
        self.assertEqual(["consent_withdrawn"], disconnects)
        self.assertEqual(1, len(self.provider.requests))
        self.assertEqual(1, self.mcp.call_count)
        self.assertEqual(VoiceSessionGovernor.inspect_claim(self.runtime.db, self.scope, "delegation-1"),
                         "uncertain")

    def test_follow_up_review_timeout_after_lock_release_blocks_provider_call(self):
        session = self.governor()
        self.provider.replies.extend([self.envelope(self.action()), "must not run after review timeout"])
        review_started = threading.Event()
        finish_review = threading.Event()
        review_rounds = []

        def review(preview):
            round_index = json.loads(preview.metadata_json)["house_tool_round"]
            review_rounds.append(round_index)
            if round_index == 1:
                self._assert_runtime_lock_available()
                review_started.set()
                self.assertTrue(finish_review.wait(timeout=2))
            return approve_fixture_request(preview)

        original_wait_for = threading.Condition.wait_for

        def short_review_wait(condition, predicate, timeout=None):
            self.assertEqual(60, timeout)
            return original_wait_for(condition, predicate, timeout=0.02)

        try:
            with patch("threading.Condition.wait_for", new=short_review_wait):
                with self.assertRaises(VoiceAccessDenied):
                    governed_preview(
                        self.runtime,
                        self.snapshot(),
                        governor=session,
                        files=[VoiceArchiveFile("live", self.path, self.digest)],
                        disclosure_allowed=lambda *_: True,
                        context_review=review,
                    )
        finally:
            finish_review.set()

        self.assertTrue(review_started.is_set())
        self.assertEqual([0, 1], review_rounds)
        self.assertEqual(1, len(self.provider.requests))
        self.assertEqual(1, self.mcp.call_count)
        self.assertEqual(VoiceSessionGovernor.inspect_claim(self.runtime.db, self.scope, "delegation-1"),
                         "uncertain")

    def test_governed_revocation_during_provider_call_suppresses_result(self):
        disconnects = []
        session = self.governor(disconnect=lambda reason: disconnects.append(reason) or True)
        self.provider.replies.extend([self.envelope(self.action()), "should not run"])
        complete = self.provider.complete
        def revoke(request):
            reply = complete(request)
            session.stop("consent_withdrawn")
            return reply
        with patch.object(self.provider, "complete", side_effect=revoke):
            with self.assertRaises(VoiceAccessDenied):
                governed_preview(self.runtime, self.snapshot(), governor=session,
                                 files=[VoiceArchiveFile("live", self.path, self.digest)],
                                 disclosure_allowed=lambda *_: True, context_review=approve_fixture_request)
        self.assertEqual(disconnects, ["consent_withdrawn"])
        self.assertEqual(VoiceSessionGovernor.inspect_claim(self.runtime.db, self.scope, "delegation-1"),
                         "uncertain")
        self.assertEqual(len(self.provider.requests), 1)
        self.mcp.assert_not_called()

    def test_governed_audience_change_during_mcp_suppresses_result(self):
        disconnects = []
        session = self.governor(disconnect=lambda reason: disconnects.append(reason) or True)
        self.provider.replies.extend([self.envelope(self.action()), "should not run"])
        def new_participant(*_args, **_kwargs):
            session.observe_members(guild_id="guild-1", channel_id="channel-1",
                                    member_ids=["human-1", "bot-1", "new-person"])
            return self.result
        with patch.object(VestigiaArchiveMcpSource, "call_tool", side_effect=new_participant):
            with self.assertRaises(VoiceAccessDenied):
                governed_preview(self.runtime, self.snapshot(), governor=session,
                                 files=[VoiceArchiveFile("live", self.path, self.digest)],
                                 disclosure_allowed=lambda *_: True, context_review=approve_fixture_request)
        self.assertEqual(disconnects, ["audience_changed"])
        self.assertEqual(VoiceSessionGovernor.inspect_claim(self.runtime.db, self.scope, "delegation-1"),
                         "uncertain")
        self.assertEqual(len(self.provider.requests), 1)
        self.assertEqual(self.runtime.db.recent_turns(self.runtime.resident_id, self.runtime.room_id, 10), [])

    def test_invalid_governed_snapshot_does_not_claim_or_dispatch(self):
        session = self.governor()
        snapshot = self.snapshot()
        snapshot["freshInputSequences"] = [4]
        with self.assertRaises(VoiceAccessDenied):
            governed_preview(self.runtime, snapshot, governor=session,
                             files=[VoiceArchiveFile("live", self.path, self.digest)],
                             disclosure_allowed=lambda *_: True, context_review=approve_fixture_request)
        self.assertIsNone(VoiceSessionGovernor.inspect_claim(self.runtime.db, self.scope, "delegation-1"))
        self.assertEqual(session.meter()["reserved_model_calls"], 0)
        self.assertEqual(self.provider.requests, [])
        self.mcp.assert_not_called()

    def test_preview_checks_admission_before_context_and_refuses_first_statement_homes(self):
        message = NormalizedMessage(content="synthetic", interface="discord_voice",
                                    speaker_id=self.scope.participant_id, room_id=self.scope.room_id)
        with patch.object(self.runtime.model_approval, "admit", side_effect=PermissionError("fixture denial")), \
             patch.object(self.runtime.assembler, "assemble") as assemble:
            with self.assertRaises(PermissionError):
                self.runtime.preview_voice_draft(message, authority=self.authority())
            assemble.assert_not_called()
        self.runtime.first_statement_enabled = True
        with patch.object(self.runtime.assembler, "assemble") as assemble:
            with self.assertRaises(VoiceAccessDenied):
                self.runtime.preview_voice_draft(message, authority=self.authority())
            assemble.assert_not_called()

    def test_truncated_voice_input_is_refused_before_model_inference(self):
        message = NormalizedMessage(content="word " * 3000, interface="discord_voice",
                                    speaker_id=self.scope.participant_id, room_id=self.scope.room_id)
        with self.assertRaises(VoiceAccessDenied):
            self.runtime.preview_voice_draft(message, authority=self.authority())
        self.assertEqual(self.provider.requests, [])
        self.mcp.assert_not_called()

    def test_missing_authority_and_ordinary_voice_chat_fail_before_inference_or_history(self):
        with self.assertRaises(VoiceAccessDenied):
            self.run_turn(["not used"], None)
        with self.assertRaises(VoiceAccessDenied):
            self.runtime.chat(NormalizedMessage(content="synthetic", interface="discord_voice"))
        self.assertEqual(self.provider.requests, [])
        self.assertEqual(self.runtime.db.recent_turns(self.runtime.resident_id, self.runtime.room_id, 10), [])
        self.mcp.assert_not_called()

    def test_missing_false_or_failed_review_refuses_before_provider_dispatch(self):
        with self.assertRaises(VoiceAccessDenied):
            self.authority(context_review=None)
        def failed(_preview):
            raise RuntimeError("private exception must not escape")
        for reviewer in (lambda _: True, lambda _: None,
                         lambda _: VoiceRequestGrant("0" * 64), failed):
            with self.subTest(reviewer=reviewer), self.assertRaises(VoiceAccessDenied) as error:
                self.run_turn(["must not run"], self.authority(context_review=reviewer))
            self.assertNotIn("private exception", str(error.exception))
        self.assertEqual(self.provider.requests, [])
        self.mcp.assert_not_called()

    def test_each_review_contains_the_exact_prompt_and_declared_destination(self):
        previews = []
        def review(preview):
            previews.append(preview)
            return approve_fixture_request(preview)
        self.run_turn([self.envelope(self.action()), "The synthetic lantern is blue."],
                      self.authority(context_review=review))
        self.assertEqual(len(previews), 2)
        for preview, request in zip(previews, self.provider.requests):
            self.assertEqual([(item.role, item.content) for item in preview.messages],
                             [(item["role"], item["content"]) for item in request.messages])
            self.assertEqual(json.loads(preview.metadata_json), request.metadata)
            self.assertEqual((preview.provider, preview.model, preview.endpoint), ("fake", "fake-default", None))
            self.assertEqual(preview.cache_breakpoint, request.cache_breakpoint)
            self.assertNotIn("Synthetic voice:", repr(preview))
        self.assertNotEqual(previews[0].sha256, previews[1].sha256)
        self.assertNotIn(self.content, " ".join(item.content for item in previews[0].messages))
        self.assertIn(self.content, " ".join(item.content for item in previews[1].messages))

    def test_review_can_refuse_a_private_identity_layer_before_inference(self):
        private = "Synthetic resident identity that must stay local."
        (self.runtime.home / "identity" / "identity_context.md").write_text(private, encoding="utf-8")
        seen = []
        def decline(preview):
            seen.append(preview)
            return None
        with self.assertRaises(VoiceAccessDenied):
            self.run_turn(["must not run"], self.authority(context_review=decline))
        self.assertEqual(len(seen), 1)
        self.assertIn(private, " ".join(item.content for item in seen[0].messages))
        self.assertEqual(self.provider.requests, [])
        self.mcp.assert_not_called()

    def test_denied_second_review_never_sends_the_tool_result_to_inference(self):
        previews = []
        def review(preview):
            previews.append(preview)
            return approve_fixture_request(preview) if len(previews) == 1 else None
        with self.assertRaises(VoiceAccessDenied):
            self.run_turn([self.envelope(self.action()), "must not run"],
                          self.authority(context_review=review))
        self.assertEqual(len(previews), 2)
        self.assertEqual(len(self.provider.requests), 1)
        self.assertEqual(self.mcp.call_count, 1)
        self.assertIn(self.content, " ".join(item.content for item in previews[1].messages))

    def test_first_round_grant_cannot_approve_a_later_request(self):
        grants = []
        def stale_grant(preview):
            if not grants:
                grants.append(approve_fixture_request(preview))
            return grants[0]
        with self.assertRaises(VoiceAccessDenied):
            self.run_turn([self.envelope(self.action()), "must not run"],
                          self.authority(context_review=stale_grant))
        self.assertEqual(len(self.provider.requests), 1)
        self.assertEqual(self.mcp.call_count, 1)

    def test_changed_request_or_destination_during_review_is_refused(self):
        message = {"role": "user", "content": "synthetic reviewed text"}
        request = ProviderRequest(turn_id="turn-1", model_route="default", messages=(message,),
                                  metadata={**self.metadata, "house_tool_round": 0})
        def mutate(preview):
            message["content"] = "changed after review"
            return approve_fixture_request(preview)
        with self.assertRaises(VoiceAccessDenied):
            self.authority(context_review=mutate).authorize_model_call(request, self.runtime.provider, self.metadata)
        self.assertEqual(self.provider.requests, [])

        def change_destination(preview):
            self.provider.admission_identity = lambda _route: {"provider": "fake", "model": "changed"}
            return approve_fixture_request(preview)
        with self.assertRaises(VoiceAccessDenied):
            self.authority(context_review=change_destination).authorize_model_call(request, self.runtime.provider, self.metadata)
        self.assertEqual(self.provider.requests, [])

    def test_reused_or_revoked_request_grants_are_refused(self):
        message = {"role": "user", "content": "synthetic"}
        request = ProviderRequest(turn_id="turn-1", model_route="default", messages=(message,),
                                  metadata={**self.metadata, "house_tool_round": 0})
        authority = self.authority()
        authority.authorize_model_call(request, self.runtime.provider, self.metadata)
        with self.assertRaises(VoiceAccessDenied):
            authority.authorize_model_call(request, self.runtime.provider, self.metadata)

        active = {"value": True}
        def revoke(preview):
            active["value"] = False
            return approve_fixture_request(preview)
        authority = self.authority(active=lambda *_: active["value"], context_review=revoke)
        with self.assertRaises(VoiceAccessDenied):
            authority.authorize_model_call(request, self.runtime.provider, self.metadata)
        self.assertEqual(self.provider.requests, [])

    def test_revocation_during_destination_recheck_is_refused(self):
        request = ProviderRequest(turn_id="turn-1", model_route="default",
                                  messages=({"role": "user", "content": "synthetic"},),
                                  metadata={**self.metadata, "house_tool_round": 0})
        active, calls = {"value": True}, []
        def declared(_route):
            calls.append(1)
            if len(calls) == 2:
                active["value"] = False
            return {"provider": "fake", "model": "fake-default"}
        self.provider.admission_identity = declared
        authority = self.authority(active=lambda *_: active["value"])
        with self.assertRaises(VoiceAccessDenied):
            authority.authorize_model_call(request, self.runtime.provider, self.metadata)
        self.assertEqual(len(calls), 2)
        self.assertEqual(self.provider.requests, [])

    def test_audit_consent_and_the_actual_runtime_context_are_required(self):
        with self.assertRaises(VoiceAccessDenied):
            VoiceReadAuthority(scope=self.scope, delegation_id="delegation-1",
                files=[VoiceArchiveFile("live", self.path, self.digest)],
                active=lambda *_: True, disclosure_allowed=lambda *_: True)
        message = NormalizedMessage(content="synthetic", interface="discord_voice", room_id=self.runtime.room_id)
        assembly = self.runtime.assembler.assemble(message, state=self.runtime.state, persist_receipt=False)
        altered = (*assembly.messages, {"role": "user", "content": "unapproved extra context"})
        with self.assertRaises(VoiceAccessDenied):
            self.runtime._complete_with_house_tools(turn_id=assembly.turn_id, model_route="default",
                messages=altered, metadata=self.metadata, context_assembly=assembly,
                voice_authority=self.authority())
        self.assertEqual(self.provider.requests, [])

    def test_external_context_is_not_automatically_retrieved_for_voice(self):
        message = NormalizedMessage(content="synthetic", interface="discord_voice", room_id=self.runtime.room_id)
        with self.assertRaises(PermissionError):
            self.runtime.assembler.assemble(message, state=self.runtime.state)
        assembly = self.runtime.assembler.assemble(message, state=self.runtime.state, persist_receipt=False)
        self.assertTrue(all(item.source_name == "runtime_memory" for item in assembly.source_results))
        self.assertTrue(assembly.receipt["retrieval"]["external_sources_suppressed_for_voice"])
        self.context_retrieve.assert_not_called()
        class RequiredSource:
            name = "fixture_required"
            required = True
            def retrieve(self, _request):
                raise AssertionError("voice must not call required external sources")
        self.runtime.assembler.context_sources += (RequiredSource(),)
        with self.assertRaises(PermissionError):
            self.runtime.assembler.assemble(message, state=self.runtime.state, persist_receipt=False)

    def test_nonvoice_context_cannot_be_reused_for_voice_inference(self):
        message = NormalizedMessage(content="synthetic", interface="web", room_id=self.runtime.room_id)
        assembly = self.runtime.assembler.assemble(message, state=self.runtime.state, persist_receipt=False)
        with self.assertRaises(VoiceAccessDenied):
            self.runtime._complete_with_house_tools(turn_id=assembly.turn_id, model_route="default",
                messages=assembly.messages, metadata=self.metadata, context_assembly=assembly,
                voice_authority=self.authority())
        self.assertEqual(self.provider.requests, [])

    def test_voice_context_must_match_the_attributed_participant_and_room(self):
        wrong = NormalizedMessage(content="synthetic", interface="discord_voice",
                                  speaker_id="someone-else", room_id=self.runtime.room_id)
        assembly = self.runtime.assembler.assemble(wrong, state=self.runtime.state, persist_receipt=False)
        with self.assertRaises(VoiceAccessDenied):
            self.runtime._complete_with_house_tools(turn_id=assembly.turn_id, model_route="default",
                messages=assembly.messages, metadata=self.metadata, context_assembly=assembly,
                voice_authority=self.authority())
        ambient = NormalizedMessage(content="synthetic", interface="discord_voice", speaker_id="human-1",
                                    room_id=self.runtime.room_id, ambient_context="unattributed speech")
        with self.assertRaises(PermissionError):
            self.runtime.assembler.assemble(ambient, state=self.runtime.state, persist_receipt=False)
        other_room = NormalizedMessage(content="synthetic", interface="discord_voice", speaker_id="human-1",
                                       room_id="different-room")
        with self.assertRaises(PermissionError):
            self.runtime.assembler.assemble(other_room, state=self.runtime.state, persist_receipt=False)
        self.assertEqual(self.provider.requests, [])

    def test_unapproved_actions_and_paths_are_rejected_before_any_mcp_call(self):
        denied = [self.action(path="Private/secret.md"), self.action(path="Shared/../secret.md"),
                  self.action(source="snapshot"), self.action(max_chars=50000),
                  {"action": "memory.propose", "content": "synthetic"}]
        for payload in denied:
            with self.subTest(payload=payload), self.assertRaises(VoiceAccessDenied):
                self.run_turn([self.envelope(payload)], self.authority())
        with self.assertRaises(VoiceAccessDenied):
            self.run_turn([self.envelope(self.action(), "HOUSE_TOOL")], self.authority())
        # A mixed batch is rejected before the otherwise-authorized first call.
        with self.assertRaises(VoiceAccessDenied):
            self.run_turn([self.envelope(self.action()) + self.envelope(denied[-1])], self.authority())
        self.mcp.assert_not_called()

    def test_wrong_audience_and_revocation_suppress_work(self):
        wrong = {**self.metadata, "channel_id": "other-channel"}
        with self.assertRaises(VoiceAccessDenied):
            self.run_turn([self.envelope(self.action())], self.authority(), metadata=wrong)
        with self.assertRaises(VoiceAccessDenied):
            self.run_turn([self.envelope(self.action())], self.authority(active=lambda *_: False))
        self.assertEqual(self.provider.requests, [])
        self.mcp.assert_not_called()

    def test_mismatched_content_never_reaches_the_next_provider_call_or_success_receipt(self):
        secret = "Synthetic unapproved content."
        self.mcp.return_value = self.mcp_result(secret)
        # A claimed approved digest is insufficient if the actual bytes differ.
        self.mcp.return_value["structured_content"]["content_sha256"] = self.digest
        with self.assertRaises(VoiceAccessDenied):
            self.run_turn([self.envelope(self.action()), "should not run"], self.authority())
        self.assertEqual(len(self.provider.requests), 1)
        with self.runtime.db.connect() as connection:
            records = connection.execute("SELECT result_json FROM house_receipts").fetchall()
            events = connection.execute("SELECT payload_json FROM house_events").fetchall()
        self.assertNotIn(secret, str([tuple(row) for row in records + events]))

    def test_revocation_during_provider_or_mcp_work_suppresses_late_results(self):
        active = {"value": True}
        grant = self.authority(active=lambda *_: active["value"])
        complete = self.provider.complete
        def revoked_completion(request):
            reply = complete(request)
            active["value"] = False
            return reply
        with patch.object(self.provider, "complete", side_effect=revoked_completion):
            with self.assertRaises(VoiceAccessDenied):
                self.run_turn([self.envelope(self.action())], grant)
        self.mcp.assert_not_called()
        active["value"] = True
        grant = self.authority(active=lambda *_: active["value"])
        def revoked_read(*_args, **_kwargs):
            active["value"] = False
            return self.result
        self.mcp.side_effect = revoked_read
        with self.assertRaises(VoiceAccessDenied):
            self.run_turn([self.envelope(self.action()), "should not run"], grant)
        self.assertEqual(len(self.provider.requests), 2)
        receipts = self.runtime.house.legible.list_receipts(action="mcp.archive.read_text")
        self.assertTrue(all(item["status"] != "succeeded" for item in receipts))

    def test_partial_or_tampered_archive_result_is_refused(self):
        for change in ({"byte_end": 1}, {"snapshot_status": "changed"},
                       {"next_cursor": "cursor"}, {"content_sha256": "0" * 64}):
            result = self.mcp_result(self.content)
            result["structured_content"].update(change)
            self.mcp.return_value = result
            with self.subTest(change=change), self.assertRaises(VoiceAccessDenied):
                self.run_turn([self.envelope(self.action())], self.authority())
        self.assertEqual(len(self.provider.requests), 4)

    def test_unapproved_extra_mcp_fields_never_reach_provider_or_receipts(self):
        hidden = "Synthetic secret outside approved content."
        self.mcp.return_value["structured_content"]["unexpected"] = hidden
        self.mcp.return_value["server_name"] = hidden
        self.run_turn([self.envelope(self.action()), "Approved answer."], self.authority())
        self.assertNotIn(hidden, json.dumps(self.provider.requests[1].messages))
        with self.runtime.db.connect() as connection:
            rows = connection.execute("SELECT result_json FROM house_receipts").fetchall()
        self.assertNotIn(hidden, str([tuple(row) for row in rows]))

    def test_disclosure_policy_and_unsupported_controls_block_final_draft(self):
        with self.assertRaises(VoiceAccessDenied):
            self.run_turn(["Sensitive synthetic answer"], self.authority(disclosure=lambda *_: False))
        with self.assertRaises(VoiceAccessDenied):
            self.run_turn(['[[IDENTITY_CONTROL {"action":"claim"}]]'], self.authority())
        self.assertEqual(self.runtime.db.recent_turns(self.runtime.resident_id, self.runtime.room_id, 10), [])
        self.assertEqual(self.runtime.house.legible.latest_activity()["status"], "failed")

    def test_read_budget_and_untrusted_direct_dispatch_are_enforced(self):
        context = {**self.metadata, "source_envelope": "TOOL_ACTION"}
        with self.assertRaises(VoiceAccessDenied):
            self.runtime.house.dispatch(self.action(), context=context)
        authority = self.authority(max_reads=1)
        context["voice_authority"] = authority
        self.runtime.house.dispatch(self.action(), context=context)
        with self.assertRaises(VoiceAccessDenied):
            self.runtime.house.dispatch(self.action(), context=context)
        self.assertEqual(self.mcp.call_count, 1)

    def test_application_model_call_limit_stops_before_the_next_call(self):
        previews = []
        def review(preview):
            previews.append(preview)
            return approve_fixture_request(preview)
        with self.assertRaises(VoiceAccessDenied):
            self.run_turn([self.envelope(self.action()), "should not run"],
                          self.authority(max_model_calls=1, context_review=review))
        self.assertEqual(len(self.provider.requests), 1)
        self.assertEqual(len(previews), 1)
        self.assertEqual(self.mcp.call_count, 1)


if __name__ == "__main__":
    unittest.main()

