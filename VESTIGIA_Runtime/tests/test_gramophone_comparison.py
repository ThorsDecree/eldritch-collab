from __future__ import annotations

import json

import pytest

from vestigia.config import load_config
from vestigia.home import initialize_home
from vestigia.mcp_stdio import McpStdioClient
from vestigia.runtime import CoreRuntime


TRACK = {"track_id": "track_" + "1" * 32, "source_sha256": "2" * 64}
CONTEXT = {"interface": "web", "invocation": "conversation"}


@pytest.fixture
def listening_house(tmp_path, monkeypatch):
    config = tmp_path / "mcp.env"
    config.touch()
    monkeypatch.setenv("VESTIGIA_CONTEXT_MCP_DEPLOYMENT_ENV_FILE", str(config))
    monkeypatch.setenv("VESTIGIA_CONTEXT_MCP_ENABLED", "false")
    home = initialize_home(tmp_path / "Home", name="Resident")
    requests = []

    def call(_client, tool, arguments):
        requests.append((tool, arguments))
        if tool == "gramophone.track":
            return {"structured_content": {"sha256": TRACK["source_sha256"], "duration_ms": 1625}}
        result = {**arguments, "sha256": arguments["expected_sha256"]}
        first = arguments["start_ms"] == 0
        if tool == "gramophone.inspect":
            count = (arguments["end_ms"] - arguments["start_ms"] + 99) // 100
            result.update(bin_ms=100, bins=[{"rms": 0.1 if first else 0.2, "peak": 0.4}] * count)
        elif tool == "gramophone.rhythm":
            result.update(attack_count=1 if first else 3, attack_threshold=0.05)
        elif tool == "gramophone.stereo":
            result["summary"] = {"balance": None if first else 0.5}
        else:
            pytest.fail(f"Unexpected Gramophone call {tool}")
        return {"structured_content": result}

    monkeypatch.setattr(McpStdioClient, "call_tool", call)
    return CoreRuntime(load_config(home), fake=True).house, requests


def action(house, name, **args):
    return house.dispatch({"action": f"gramophone.{name}", **TRACK, **args},
                          turn_id="ab-test", context=CONTEXT)


def pin_pair(house, second_start=1000):
    action(house, "session.open", window_ms=500)
    for revision, (mode, args) in enumerate([
        ("pin", {"slot": "A"}),
        ("seek", {"start_ms": second_start}),
        ("resize", {"window_ms": 1000}),
        ("pin", {"slot": "B"}),
    ], start=1):
        action(house, "session.move", mode=mode, request_id=str(revision), expected_revision=revision, **args)


def test_compares_both_passages_and_keeps_note_text_private(listening_house):
    house, requests = listening_house
    pin_pair(house)
    action(house, "note.add", start_ms=1000, end_ms=1600, content="A tune in the B passage.", request_id="private")
    before = action(house, "session.view")["session"]
    card = action(house, "session.compare")
    assert card["session_revision"] == before["revision"]
    assert action(house, "session.view")["session"] == before
    assert card["plot_scale"] == {"relative_time_max_ms": 625, "rms_min": 0, "rms_max": 0.2}
    a, b = (card["passages"][slot] for slot in ("A", "B"))
    assert (a["start_ms"], a["end_ms"], b["start_ms"], b["end_ms"]) == (0, 500, 1000, 1625)
    assert a["level"]["rms"] == 0.1 and b["level"]["rms"] == 0.2
    assert a["rhythm"]["attacks_per_second"] == 2 and b["rhythm"]["attacks_per_second"] == 4.8
    assert a["stereo"]["balance"] is None and b["stereo"]["balance"] == 0.5
    assert a["notes"] == [] and b["notes"][0]["content"] == "A tune in the B passage."
    assert card["source_verified"] and len(card["images"]) == 1
    assert card["images"][0]["mime_type"] == "image/png"
    receipt = house.legible.inspect_receipt(card["receipt_id"])
    assert "A tune in the B passage." not in json.dumps(receipt)
    with house.db.connect() as connection:
        events = connection.execute("SELECT payload_json FROM house_events WHERE action='gramophone.session.compare'")
        assert all("A tune in the B passage." not in event["payload_json"] for event in events)
    assert [tool for tool, _ in requests[-6:]] == [
        "gramophone.inspect", "gramophone.rhythm", "gramophone.stereo",
        "gramophone.inspect", "gramophone.rhythm", "gramophone.stereo",
    ]


def test_short_bookmark_keeps_its_range_and_reports_available_measurements(listening_house):
    house, requests = listening_house
    pin_pair(house, second_start=1550)
    b = action(house, "session.compare")["passages"]["B"]
    assert b["duration_ms"] == 75
    assert b["rhythm"] is None and b["stereo"] is None
    assert b["level"]["rms"] == 0.2
    assert requests[-1][0] == "gramophone.inspect"


def test_requires_two_bookmarks_and_matching_source_evidence(listening_house, monkeypatch):
    house, requests = listening_house
    action(house, "session.open", window_ms=500)
    checkpoint = len(requests)
    with pytest.raises(ValueError, match="Pin both"):
        action(house, "session.compare")
    assert len(requests) == checkpoint
    pin_pair(house)
    original = McpStdioClient.call_tool

    def wrong_passage(client, tool, args):
        response = original(client, tool, args)
        response["structured_content"]["end_ms"] += 1
        return response

    monkeypatch.setattr(McpStdioClient, "call_tool", wrong_passage)
    with pytest.raises(RuntimeError, match="does not match"):
        action(house, "session.compare")
