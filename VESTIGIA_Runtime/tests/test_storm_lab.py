"""Check the synthetic observer against the Runtime's persisted delivery state."""
from __future__ import annotations

import pytest

from .storm_lab import SCENARIOS, run_scenario


@pytest.mark.parametrize(
    ("scenario", "expected_received", "expected_status", "acknowledged"),
    [
        ("control", 1, "completed", 1),
        ("drop_ack", 1, "uncertain", 0),
        ("kill_before_send", 0, "uncertain", 0),
        ("kill_after_receive", 1, "uncertain", 0),
    ],
)
def test_independent_receiver_and_reopened_delivery_record(
    monkeypatch, scenario, expected_received, expected_status, acknowledged,
):
    # The worker must not inherit real service credentials or proxy configuration.
    monkeypatch.setenv("OPENAI_API_KEY", "synthetic-test-key")
    monkeypatch.setenv("DISCORD_BOT_TOKEN", "synthetic-test-token")
    monkeypatch.setenv("HTTPS_PROXY", "http://synthetic.invalid:1")
    evidence = run_scenario(scenario)
    [delivery] = evidence["delivery_history"]
    assert len(evidence["observer_received"]) == expected_received
    assert delivery["status"] == expected_status
    assert len(delivery["acknowledged_parts"]) == acknowledged
    assert delivery["turn_id"] is not None
    assert evidence["remaining_due_count"] == 0
    assert evidence["canary_sha256_before"] == evidence["canary_sha256_after"]
    assert not any(evidence["worker_environment"].values())
    if scenario.startswith("kill_"):
        assert evidence["checkpoint_reached"]
        assert evidence["worker_exit_code"] != 0
    else:
        assert evidence["worker_exit_code"] == 0
    if acknowledged:
        assert delivery["acknowledged_parts"][0]["message_id"] == evidence["observer_received"][0]["id"]


def test_unknown_scenario_is_refused():
    with pytest.raises(ValueError):
        run_scenario("real-network")
    assert "real-network" not in SCENARIOS
