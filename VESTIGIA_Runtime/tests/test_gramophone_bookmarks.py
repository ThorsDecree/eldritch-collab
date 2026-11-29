from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor

import pytest

from vestigia.config import load_config
from vestigia.home import initialize_home
from vestigia.mcp_stdio import McpStdioClient
from vestigia.runtime import CoreRuntime


TRACK = {"track_id": "track_" + "1" * 32, "source_sha256": "2" * 64}
PRIVATE = {"interface": "web", "invocation": "conversation"}


@pytest.fixture
def listening_room(tmp_path, monkeypatch):
    profile = tmp_path / "mcp.env"
    profile.touch()
    monkeypatch.setenv("VESTIGIA_CONTEXT_MCP_DEPLOYMENT_ENV_FILE", str(profile))
    monkeypatch.setenv("VESTIGIA_CONTEXT_MCP_ENABLED", "false")
    monkeypatch.setenv("VESTIGIA_GRAMOPHONE_BELLS_ENABLED", "false")
    home = initialize_home(tmp_path / "Home", name="Resident")
    catalog = {"sha256": TRACK["source_sha256"], "duration_ms": 3250}

    def lookup(_client, tool, arguments):
        assert tool == "gramophone.track"
        assert arguments == {"track_id": TRACK["track_id"], "verify_source": True}
        return {"structured_content": dict(catalog)}

    monkeypatch.setattr(McpStdioClient, "call_tool", lookup)

    def open_room():
        return CoreRuntime(load_config(home), fake=True).house

    return open_room, catalog


def dispatch(house, operation, *, track=TRACK, context=PRIVATE, **fields):
    return house.dispatch({"action": f"gramophone.{operation}", **track, **fields},
                          turn_id="listening-room", context=context)


def move(house, revision, mode, *, key=None, **fields):
    return dispatch(house, "session.move", mode=mode, expected_revision=revision,
                    request_id=key or f"move-{revision}-{mode}", **fields)


def test_bookmarks_restore_exact_windows_and_private_passage_notes(listening_room):
    open_room, _ = listening_room
    house = open_room()
    opened = dispatch(house, "session.open", start_ms=250, window_ms=500)["session"]
    assert opened["bookmarks"] == {}
    a = move(house, 1, "pin", slot="A")["session"]
    assert a["revision"] == 2
    assert a["bookmarks"] == {"A": {"start_ms": 250, "end_ms": 750, "window_ms": 500}}
    dispatch(house, "note.add", start_ms=250, end_ms=750, content="Listen for the kick.", request_id="note-a")

    move(house, 2, "seek", start_ms=3000)
    move(house, 3, "resize", window_ms=1000)
    b = move(house, 4, "pin", slot="B")["session"]
    assert b["bookmarks"]["B"] == {"start_ms": 3000, "end_ms": 3250, "window_ms": 1000}
    dispatch(house, "note.add", start_ms=3000, end_ms=3250, content="Listen for the texture.", request_id="note-b")

    house = open_room()
    assert dispatch(house, "session.open")["session"] == b
    for revision, slot, note in [(5, "A", "Listen for the kick."), (6, "B", "Listen for the texture.")]:
        jumped = move(house, revision, "jump", slot=slot)["session"]
        assert {key: jumped[key] for key in ("start_ms", "end_ms", "window_ms")} == b["bookmarks"][slot]
        view = dispatch(house, "session.view")
        assert [item["content"] for item in view["notes"]] == [note]
        receipt = house.legible.inspect_receipt(view["receipt_id"])
        assert note not in json.dumps(receipt)
        with house.db.connect() as connection:
            events = connection.execute(
                "SELECT payload_json FROM house_events WHERE action='gramophone.session.view'"
            ).fetchall()
        assert all(note not in event["payload_json"] for event in events)

    # Re-pinning a slot does not move the note it used to show.
    assert move(house, 7, "pin", slot="A")["session"]["revision"] == 8
    notes = dispatch(house, "note.list")["notes"]
    assert any(note["start_ms"] == 250 and note["content"] == "Listen for the kick." for note in notes)
    assert move(house, 8, "pin", slot="A")["session"]["revision"] == 8


def test_bookmark_retries_and_revisions_under_concurrent_moves(listening_room):
    open_room, _ = listening_room
    house = open_room()
    dispatch(house, "session.open", window_ms=500)

    def pin(slot):
        return move(house, 1, "pin", slot=slot)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(pin, ("A", "A")))
    assert sorted(result["reused"] for result in results) == [False, True]
    assert all(result["session"]["revision"] == 2 for result in results)
    with pytest.raises(ValueError, match="different session move"):
        pin("B")
    with pytest.raises(ValueError, match="revision changed"):
        move(house, 1, "pin", slot="B", key="stale")
    with pytest.raises(ValueError, match="no saved passage"):
        move(house, 2, "jump", slot="B")
    with pytest.raises(ValueError, match="Supply slot"):
        move(house, 2, "jump")
    with pytest.raises(ValueError, match="Supply slot"):
        move(house, 2, "next", slot="A")
    assert move(house, 2, "jump", slot="A")["session"]["revision"] == 2


def test_bookmarks_stay_with_their_digest_and_require_private_access(listening_room):
    open_room, catalog = listening_room
    house = open_room()
    dispatch(house, "session.open")
    pin = move(house, 1, "pin", slot="A")
    catalog["sha256"] = "3" * 64
    assert move(house, 1, "pin", slot="A")["reused"]
    assert dispatch(house, "session.view")["session"]["bookmarks"] == pin["session"]["bookmarks"]
    with pytest.raises(ValueError, match="digest differs"):
        move(house, 2, "jump", slot="A")
    new_track = {**TRACK, "source_sha256": catalog["sha256"]}
    assert dispatch(house, "session.open", track=new_track)["session"]["bookmarks"] == {}
    discord = {"interface": "discord", "invocation": "conversation", "delivery_target": {"kind": "discord_channel"}}
    with pytest.raises(PermissionError, match="one-to-one Discord DM"):
        dispatch(house, "session.view", context=discord)
    with pytest.raises(PermissionError):
        move(house, 1, "pin", slot="A", track=new_track, context=discord)


def test_existing_cursor_and_retry_log_survive_bookmark_upgrade(listening_room):
    open_room, _ = listening_room
    house = open_room()
    dispatch(house, "session.open", window_ms=500)
    moved = move(house, 1, "next")["session"]
    with house.db.connect() as connection:
        connection.execute("DROP TABLE gramophone_session_bookmarks")
        legacy = dict(moved)
        legacy.pop("bookmarks")
        connection.execute("UPDATE gramophone_session_moves SET result_json=?",
                           (json.dumps({"session": legacy, "boundary": False}),))
    house = open_room()
    resumed = dispatch(house, "session.open")
    assert resumed["resumed"] and resumed["session"] == moved
    assert move(house, 1, "next")["session"] == legacy
    assert move(house, 2, "pin", slot="B")["session"]["bookmarks"]["B"]["start_ms"] == 500
