"""Synthetic session and crash-recovery tests; no network or audio."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
from threading import Event
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "src"))

from vestigia.db import ContinuityDB
from vestigia.voice_continuity import VoiceScope
from vestigia.voice_governor import (VoiceSessionConsent, VoiceSessionDenied,
                                     VoiceSessionGovernor, VoiceSessionLimits)


class ManualTimer:
    def __init__(self, delay, callback):
        self.delay, self.callback, self.cancelled, self.started = delay, callback, False, False
    def start(self):
        self.started = True
    def cancel(self):
        self.cancelled = True
    def fire(self):
        if not self.cancelled:
            self.callback()


class VoiceGovernorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="voice-governor-fixture-")
        self.addCleanup(self.temp.cleanup)
        self.db = ContinuityDB(Path(self.temp.name) / "home" / "memory" / "continuity.db")
        self.db.initialize()
        self.scope = VoiceScope(provider="fixture-provider", session_id="session-1", resident_id="resident-1",
                                room_id="room-1", guild_id="guild-1", channel_id="channel-1",
                                participant_id="human-1")
        self.consent = VoiceSessionConsent(True, True, True, True)
        self.limits = VoiceSessionLimits(duration_seconds=20, max_delegations=2, max_model_calls=4,
                                        model_calls_per_delegation=2, allowance_microusd=5000,
                                        voice_rate_microusd_per_minute=2400,
                                        voice_finalization_reserve_seconds=5, per_model_call_microusd=1000)
        self.now = 100.0
        self.audience = True
        self.disconnects = []
        self.timers = []

    def timer(self, delay, callback):
        timer = ManualTimer(delay, callback)
        self.timers.append(timer)
        return timer

    def open(self, *, scope=None, consent=None, limits=None, disconnect=None, timer_factory=None):
        session = VoiceSessionGovernor.open(
            self.db, scope or self.scope, bot_id="bot-1", limits=limits or self.limits,
            consent=consent or self.consent, audience_ok=lambda _scope, _bot: self.audience,
            disconnect=disconnect or (lambda reason: self.disconnects.append(reason) or True),
            clock=lambda: self.now, timer_factory=timer_factory or self.timer,
        )
        self.addCleanup(session.stop)
        return session

    def has_tables(self):
        with self.db.connect() as connection:
            return bool(connection.execute("SELECT 1 FROM sqlite_master WHERE name='voice_session_governor'").fetchone())

    def test_consent_and_audience_are_required_before_any_session_table(self):
        for field in ("participation", "external_audio_processing", "backend_inference", "audit_retention"):
            with self.subTest(field=field), self.assertRaises(VoiceSessionDenied):
                self.open(consent=replace(self.consent, **{field: False}))
            self.assertFalse(self.has_tables())
        self.audience = False
        with self.assertRaises(VoiceSessionDenied):
            self.open()
        self.assertFalse(self.has_tables())
        self.assertEqual(self.disconnects, [])

    def test_transcript_retention_and_room_history_are_separate_optional_consents(self):
        consent = replace(self.consent, transcript_retention=True, room_history=False)
        session = self.open(consent=consent)
        self.assertTrue(session.consent.transcript_retention)
        self.assertFalse(session.consent.room_history)

    def test_membership_change_stops_and_requests_disconnect_once(self):
        session = self.open()
        self.assertTrue(session.observe_members(guild_id="guild-1", channel_id="channel-1",
                                                member_ids=["human-1", "bot-1"]))
        self.assertFalse(session.observe_members(guild_id="guild-1", channel_id="channel-1",
                                                 member_ids=["human-1", "bot-1", "new-person"]))
        self.assertFalse(session.stop("operator_stop"))
        self.assertEqual(self.disconnects, ["audience_changed"])
        self.assertTrue(session.stop_recorded)
        self.assertTrue(session.disconnect_requested)
        with self.assertRaises(VoiceSessionDenied):
            session.claim("request-1")

    def test_timer_and_monotonic_deadline_stop_the_session(self):
        session = self.open()
        self.assertTrue(self.timers[0].started)
        self.assertEqual(self.timers[0].delay, 20)
        self.now += 20
        self.assertFalse(session.is_session_active())
        self.assertTrue(self.timers[0].cancelled)
        self.assertEqual(self.disconnects, ["duration_limit"])

    def test_timer_callback_requests_stop_even_without_a_followup_call(self):
        session = self.open()
        self.timers[0].fire()
        self.assertEqual(self.disconnects, ["duration_limit"])
        self.assertFalse(session.is_session_active())

    def test_invalid_or_backward_clock_fails_closed_before_and_after_open(self):
        def attempt(clock):
            return VoiceSessionGovernor.open(
                self.db, self.scope, bot_id="bot-1", limits=self.limits, consent=self.consent,
                audience_ok=lambda *_: True, disconnect=lambda reason: self.disconnects.append(reason) or True,
                clock=clock, timer_factory=self.timer)
        for readings in ([100.0, float("nan")], [100.0, 99.0]):
            values = iter(readings)
            with self.assertRaises(VoiceSessionDenied):
                attempt(lambda: next(values, float("nan")))
            self.assertFalse(self.has_tables())
        session = self.open()
        self.now += 2
        self.assertTrue(session.is_session_active())
        self.now -= 1
        self.assertFalse(session.is_session_active())
        self.assertEqual(self.disconnects, ["transport_error"])

    def test_invalid_clock_after_commit_requests_disconnect(self):
        values = iter([100.0, 100.0, float("nan")])
        with self.assertRaises(VoiceSessionDenied):
            VoiceSessionGovernor.open(
                self.db, self.scope, bot_id="bot-1", limits=self.limits, consent=self.consent,
                audience_ok=lambda *_: True, disconnect=lambda reason: self.disconnects.append(reason) or True,
                clock=lambda: next(values, float("nan")), timer_factory=self.timer)
        self.assertEqual(self.disconnects, ["transport_error"])
        with self.assertRaises(VoiceSessionDenied):
            self.open()

    def test_meter_separates_elapsed_estimate_from_reserved_cost_and_provider_billing(self):
        session = self.open()
        self.now += 10
        first = session.meter()
        self.assertEqual((first["elapsed_seconds"], first["estimated_voice_microusd"]), (10, 400))
        self.assertEqual((first["voice_reservation_microusd"], first["reserved_total_microusd"]), (1000, 1000))
        self.assertIsNone(first["actual_provider_cost_microusd"])
        self.assertFalse(first["provider_account_cap"])
        session.claim("request-1")
        self.assertEqual(session.meter()["reserved_backend_microusd"], 2000)
        self.now += 2
        session.stop("operator_stop")
        self.now += 100
        self.assertEqual(session.meter()["elapsed_seconds"], 12)
        self.assertEqual(session.meter()["estimated_voice_microusd"], 480)

    def test_allowance_must_cover_voice_and_one_backend_reservation(self):
        with self.assertRaises(ValueError):
            self.open(limits=replace(self.limits, allowance_microusd=2999))
        self.assertFalse(self.has_tables())

    def test_claims_reserve_budget_and_retries_never_dispatch_again(self):
        session = self.open()
        self.assertEqual(session.claim("request-1").status, "claimed")
        self.assertTrue(session.is_authorized(self.scope, "request-1"))
        self.assertEqual(session.claim("request-1").previous_status, "claimed")
        session.finish("request-1", "completed")
        self.assertEqual(session.claim("request-1").previous_status, "completed")
        self.assertEqual(session.claim("request-2").status, "claimed")
        session.finish("request-2", "uncertain")
        self.assertEqual(VoiceSessionGovernor.inspect_claim(self.db, self.scope, "request-2"), "uncertain")
        with self.assertRaises(VoiceSessionDenied):
            session.claim("request-3")
        self.assertEqual(self.disconnects, ["budget_limit"])
        with self.db.connect() as connection:
            row = connection.execute("SELECT * FROM voice_session_governor").fetchone()
            claims = connection.execute("SELECT * FROM voice_delegation_claims").fetchall()
        self.assertEqual((row["delegations_claimed"], row["reserved_model_calls"], row["reserved_cost_microusd"]),
                         (2, 4, 5000))
        self.assertEqual(len(claims), 2)
        self.assertNotIn("human-1", str(dict(row)))
        self.assertNotIn("request-1", str([dict(item) for item in claims]))

    def test_concurrent_claims_share_one_durable_reservation(self):
        session = self.open()
        with ThreadPoolExecutor(max_workers=8) as pool:
            decisions = list(pool.map(lambda _index: session.claim("same-request"), range(20)))
        self.assertEqual(sum(item.status == "claimed" for item in decisions), 1)
        self.assertEqual(sum(item.status == "duplicate" for item in decisions), 19)
        with self.db.connect() as connection:
            row = connection.execute("SELECT * FROM voice_session_governor").fetchone()
        self.assertEqual((row["delegations_claimed"], row["reserved_model_calls"]), (1, 2))

    def test_claim_is_bound_to_original_scope_and_session_cannot_reopen(self):
        session = self.open()
        session.claim("request-1")
        other = replace(self.scope, channel_id="another-channel")
        with self.assertRaises(VoiceSessionDenied):
            VoiceSessionGovernor.inspect_claim(self.db, other, "request-1")
        with self.assertRaises(VoiceSessionDenied):
            self.open(scope=other)
        self.assertEqual(VoiceSessionGovernor.inspect_claim(self.db, self.scope, "request-1"), "uncertain")

    def test_abrupt_process_exit_leaves_a_nonreplayable_uncertain_claim(self):
        code = r'''
import os, sys
from vestigia.db import ContinuityDB
from vestigia.voice_continuity import VoiceScope
from vestigia.voice_governor import VoiceSessionConsent, VoiceSessionGovernor, VoiceSessionLimits
scope=VoiceScope('fixture-provider','session-1','resident-1','room-1','guild-1','channel-1','human-1')
limits=VoiceSessionLimits(20,2,4,2,5000,2400,5,1000)
session=VoiceSessionGovernor.open(ContinuityDB(sys.argv[1]),scope,bot_id='bot-1',limits=limits,
    consent=VoiceSessionConsent(True,True,True,True),audience_ok=lambda *_:True,disconnect=lambda _:True)
session.claim('crash-request')
os._exit(23)
'''
        env = {key: os.environ[key] for key in ("SYSTEMROOT", "WINDIR", "TEMP", "TMP", "PATH") if key in os.environ}
        env["PYTHONPATH"] = str(Path(__file__).resolve().parents[3] / "src")
        child = subprocess.run([sys.executable, "-c", code, str(self.db.path)], env=env, timeout=15)
        self.assertEqual(child.returncode, 23)
        self.assertEqual(VoiceSessionGovernor.inspect_claim(self.db, self.scope, "crash-request"), "uncertain")
        with self.assertRaises(VoiceSessionDenied):
            self.open()

    def test_disconnect_is_attempted_even_when_stop_receipt_cannot_be_written(self):
        session = self.open()
        with patch.object(self.db, "connect", side_effect=OSError("synthetic failure")):
            self.assertTrue(session.stop("consent_withdrawn"))
        self.assertFalse(session.stop_recorded)
        self.assertTrue(session.disconnect_requested)
        self.assertEqual(self.disconnects, ["consent_withdrawn"])
        self.assertFalse(session.is_session_active())
        with self.assertRaises(VoiceSessionDenied):
            self.open()

    def test_failed_disconnect_request_is_reported_without_reopening_session(self):
        session = self.open(disconnect=lambda _reason: False)
        self.assertTrue(session.stop("consent_withdrawn"))
        self.assertTrue(session.stop_recorded)
        self.assertFalse(session.disconnect_requested)
        self.assertFalse(session.is_session_active())
        self.assertEqual(session.meter()["estimate_through"], "stop_request")
        self.assertFalse(session.meter()["disconnect_requested"])

    def test_delayed_timer_does_not_hide_elapsed_time_above_limit(self):
        session = self.open()
        self.now += 25
        self.timers[0].fire()
        meter = session.meter()
        self.assertEqual(meter["elapsed_seconds"], 25)
        self.assertEqual(meter["estimated_voice_microusd"], 1000)
        self.assertEqual(meter["estimate_through"], "stop_request")

    def test_disconnect_does_not_wait_for_a_blocked_claim_database(self):
        disconnected, claim_entered = Event(), Event()
        session = self.open(disconnect=lambda _reason: disconnected.set() or True)
        held = sqlite3.connect(self.db.path, timeout=1)
        held.execute("BEGIN IMMEDIATE")
        original_connect = self.db.connect
        def marked_connect():
            claim_entered.set()
            return original_connect()
        try:
            with patch.object(self.db, "connect", side_effect=marked_connect), ThreadPoolExecutor(max_workers=2) as pool:
                claim = pool.submit(session.claim, "blocked-request")
                try:
                    self.assertTrue(claim_entered.wait(2))
                    stopped = pool.submit(session.stop, "audience_changed")
                    self.assertTrue(disconnected.wait(2), "disconnect waited on the locked database")
                finally:
                    held.rollback()
                self.assertTrue(stopped.result(timeout=5))
                with self.assertRaises(VoiceSessionDenied):
                    claim.result(timeout=5)
        finally:
            held.close()
        self.assertFalse(session.is_session_active())

    def test_audience_recheck_and_timer_setup_failure_close_safely(self):
        session = self.open()
        self.audience = False
        self.assertFalse(session.is_session_active())
        self.assertEqual(self.disconnects, ["audience_changed"])
        self.audience = True
        other = replace(self.scope, session_id="session-2")
        def broken_timer(_delay, _callback):
            raise OSError("synthetic timer failure")
        with self.assertRaises(VoiceSessionDenied):
            self.open(scope=other, timer_factory=broken_timer)
        self.assertEqual(self.disconnects, ["audience_changed", "transport_error"])


if __name__ == "__main__":
    unittest.main()
