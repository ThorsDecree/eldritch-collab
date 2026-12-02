from __future__ import annotations

import asyncio
import json
import os
import sys
from http.client import HTTPConnection
from pathlib import Path
from urllib.parse import urlsplit
from zipfile import ZipFile

from mcp import Client, StdioServerParameters
import pytest

from vestigia_mcp import cli, dashboard_metrics
from vestigia_mcp.config import Settings
from vestigia_mcp.dashboard import serve_dashboard
from vestigia_mcp.dashboard_metrics import DashboardMetrics
from vestigia_mcp.server import create_server
import vestigia_mcp.server as server_module


def test_activity_map_requires_explicit_opt_in_even_with_dashboard_metrics(tmp_path: Path) -> None:
    live = tmp_path / "live"
    (live / "private-folder").mkdir(parents=True)
    (live / "private-folder" / "file.md").write_text("hello", encoding="utf-8")
    metrics = DashboardMetrics("dashboard-only")
    server = create_server(Settings(live_archive_root=live, snapshot_archive_root=None,
                                    state_dir=tmp_path / "state", deployment_id="dashboard-only"),
                           activity_metrics=metrics)
    server.middleware.append(metrics.observe)

    async def exercise() -> None:
        async with Client(server) as client:
            await client.call_tool("archive.read_text", {"source": "live", "path": "private-folder/file.md"})
            assert "house.activity_map" not in {tool.name for tool in (await client.list_tools()).tools}
            assert (await client.call_tool("house.activity_map", {})).is_error

    asyncio.run(exercise())
    assert metrics.snapshot()["folders"][0]["folder"] == "private-folder"


def test_map_counts_each_search_page_and_distinguishes_archive_sources(tmp_path: Path) -> None:
    live = tmp_path / "live"
    snapshot = tmp_path / "snapshot"
    for root in (live, snapshot):
        (root / "room").mkdir(parents=True)
        (root / "room" / "note.md").write_text("lantern\nlantern\n", encoding="utf-8")
    settings = Settings(live_archive_root=live, snapshot_archive_root=snapshot,
                        state_dir=tmp_path / "state", deployment_id="pages", activity_map_enabled=True)
    server = create_server(settings)

    async def exercise() -> None:
        async with Client(server) as client:
            first = await client.call_tool("archive.search_text", {"source": "live", "query": "lantern", "limit": 1})
            cursor = first.structured_content["next_cursor"]
            assert cursor
            second = await client.call_tool("archive.search_text", {
                "source": "live", "query": "lantern", "limit": 1, "cursor": cursor,
            })
            assert not second.is_error
            await client.call_tool("archive.read_text", {"source": "snapshot", "path": "room/note.md"})
            report = (await client.call_tool("house.activity_map", {})).structured_content
            assert report["folders"] == [
                {"source_kind": "archive", "source_id": "live", "folder": "room", "hits": 2},
                {"source_kind": "archive", "source_id": "snapshot", "folder": "room", "hits": 1},
            ]

    asyncio.run(exercise())


def test_map_reports_folder_limit_without_hiding_dropped_hits(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(dashboard_metrics, "_MAX_FOLDERS", 3)
    live = tmp_path / "live"
    for number in range(5):
        folder = live / f"room-{number}"
        folder.mkdir(parents=True)
        (folder / "note.md").write_text("hello", encoding="utf-8")
    settings = Settings(live_archive_root=live, snapshot_archive_root=None,
                        state_dir=tmp_path / "state", deployment_id="bounded", activity_map_enabled=True)
    server = create_server(settings)

    async def exercise() -> None:
        async with Client(server) as client:
            for number in range(5):
                result = await client.call_tool("archive.read_text", {"source": "live", "path": f"room-{number}/note.md"})
                assert not result.is_error
            report = (await client.call_tool("house.activity_map", {})).structured_content
            assert report["tracked_folders"] == 3
            assert report["tracking_folder_limit"] == 3
            assert report["untracked_folder_hits"] == 2
            assert len(report["folders"]) == 3

    asyncio.run(exercise())


def test_map_counts_media_with_long_snapshot_member_names(tmp_path: Path) -> None:
    snapshot = tmp_path / "snapshot.zip"
    filename = "x" * 5000 + ".png"
    with ZipFile(snapshot, "w") as archive:
        archive.writestr(filename, b"\x89PNG\r\n\x1a\nfixture")
    settings = Settings(live_archive_root=None, snapshot_archive_root=snapshot,
                        state_dir=tmp_path / "state", deployment_id="long-name", activity_map_enabled=True)
    server = create_server(settings)

    async def exercise() -> None:
        async with Client(server) as client:
            result = await client.call_tool("archive.read_media", {"source": "snapshot", "path": filename})
            assert not result.is_error
            report = (await client.call_tool("house.activity_map", {})).structured_content
            assert report["folders"] == [
                {"source_kind": "archive", "source_id": "snapshot", "folder": ".", "hits": 1}
            ]

    asyncio.run(exercise())


@pytest.mark.parametrize("tool", ["archive.read_text", "archive.read_bytes", "mount.read_text"])
def test_map_does_not_count_invalidated_read_pages(tmp_path: Path, tool: str) -> None:
    live = tmp_path / "live"
    (live / "room").mkdir(parents=True)
    target = live / "room" / "note.txt"
    target.write_text("a" * 500, encoding="utf-8")
    registry = tmp_path / "mounts.json"
    registry.write_text(json.dumps({"schema_version": "vestigia.mounts.v0.1", "mounts": [
        {"id": "optional", "root": str(live), "access": "read"}
    ]}), encoding="utf-8")
    settings = Settings(live_archive_root=live, snapshot_archive_root=None,
                        state_dir=tmp_path / "state", deployment_id="changed-page",
                        mounts_file=registry, activity_map_enabled=True)
    server = create_server(settings)
    args = {"path": "room/note.txt", "page_bytes": 256}
    if tool.startswith("mount."):
        args["mount_id"] = "optional"
    else:
        args["source"] = "live"

    async def exercise() -> None:
        async with Client(server) as client:
            first = await client.call_tool(tool, args)
            assert not first.is_error, first.content
            assert first.structured_content["next_cursor"]
            target.write_text("b" * 500, encoding="utf-8")
            changed = await client.call_tool(tool, {**args, "cursor": first.structured_content["next_cursor"]})
            if tool.startswith("mount."):
                assert changed.is_error
            else:
                assert not changed.is_error, changed.content
                assert changed.structured_content["snapshot_status"] == "file_changed_during_browse"
            report = (await client.call_tool("house.activity_map", {})).structured_content
            assert len(report["folders"]) == 1
            assert report["folders"][0]["hits"] == 1

    asyncio.run(exercise())


def test_metrics_cannot_be_shared_between_server_instances(tmp_path: Path) -> None:
    metrics = DashboardMetrics("same-deployment")
    settings = Settings(live_archive_root=None, snapshot_archive_root=None,
                        state_dir=tmp_path / "state", deployment_id="same-deployment",
                        activity_map_enabled=True)
    create_server(settings, activity_metrics=metrics)
    with pytest.raises(ValueError, match="already bound"):
        create_server(settings, activity_metrics=metrics)


def test_metrics_deployment_id_must_match_server(tmp_path: Path) -> None:
    metrics = DashboardMetrics("other-deployment")
    settings = Settings(live_archive_root=None, snapshot_archive_root=None,
                        state_dir=tmp_path / "state", deployment_id="expected-deployment",
                        activity_map_enabled=True)
    with pytest.raises(ValueError, match="deployment"):
        create_server(settings, activity_metrics=metrics)


def test_map_reports_more_tracked_folders_than_it_displays(tmp_path: Path) -> None:
    live = tmp_path / "live"
    for number in range(31):
        folder = live / f"room-{number:02}"
        folder.mkdir(parents=True)
        (folder / "note.md").write_text("hello", encoding="utf-8")
    settings = Settings(live_archive_root=live, snapshot_archive_root=None,
                        state_dir=tmp_path / "state", deployment_id="display", activity_map_enabled=True)
    server = create_server(settings)

    async def exercise() -> None:
        async with Client(server) as client:
            for number in range(31):
                await client.call_tool("archive.read_text", {"source": "live", "path": f"room-{number:02}/note.md"})
            report = (await client.call_tool("house.activity_map", {})).structured_content
            assert report["tracked_folders"] == 31
            assert report["omitted_tracked_folders"] == 1
            assert len(report["folders"]) == 30

    asyncio.run(exercise())


@pytest.mark.parametrize("enabled", [False, True])
def test_cli_dashboard_uses_one_observer_and_restores_prior_state(tmp_path: Path, monkeypatch, enabled: bool) -> None:
    live = tmp_path / "live"
    (live / "room").mkdir(parents=True)
    (live / "room" / "note.md").write_text("hello", encoding="utf-8")
    settings = Settings(live_archive_root=live, snapshot_archive_root=None, state_dir=tmp_path / "state",
                        deployment_id="cli", activity_map_enabled=enabled)
    metrics = DashboardMetrics("cli")
    server = create_server(settings, activity_metrics=metrics)

    def run_server() -> None:
        async def exercise() -> None:
            async with Client(server) as client:
                result = await client.call_tool("archive.read_text", {"source": "live", "path": "room/note.md"})
                assert not result.is_error
                if enabled:
                    report = (await client.call_tool("house.activity_map", {})).structured_content
                    assert report["folders"][0]["hits"] == 1

        asyncio.run(exercise())

    monkeypatch.setattr(server, "run", run_server)
    monkeypatch.setattr(server_module, "mcp", server)
    monkeypatch.setattr(server_module, "process_metrics", metrics)
    monkeypatch.setattr(sys, "argv", ["vestigia-mcp", "--dashboard-port", "0"])
    cli.main()
    assert metrics.snapshot()["folders"][0]["hits"] == 1
    assert (metrics.observe in server.middleware) is enabled


def test_enabled_map_shares_dashboard_counts_without_exposing_contents(tmp_path: Path, monkeypatch) -> None:
    live = tmp_path / "live"
    (live / "logs").mkdir(parents=True)
    (live / "logs" / "private-title.md").write_text("secret-search-phrase\nsecret-search-phrase\n", encoding="utf-8")
    (live / "notes").mkdir()
    (live / "notes" / "other.md").write_text("secret-search-phrase\n", encoding="utf-8")
    mount = tmp_path / "mount"
    mount.mkdir()
    (mount / "other.txt").write_text("private mount contents", encoding="utf-8")
    registry = tmp_path / "mounts.json"
    registry.write_text(json.dumps({"schema_version": "vestigia.mounts.v0.1", "mounts": [
        {"id": "optional", "root": str(mount), "access": "read"}
    ]}), encoding="utf-8")
    monkeypatch.setenv("VESTIGIA_MCP_ACTIVITY_MAP_ENABLED", "true")
    monkeypatch.setenv("VESTIGIA_MCP_LIVE_ARCHIVE_ROOT", str(live))
    monkeypatch.setenv("VESTIGIA_MCP_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("VESTIGIA_MCP_MOUNTS_FILE", str(registry))
    settings = Settings.from_env()
    metrics = DashboardMetrics(settings.deployment_id)
    server = create_server(settings, activity_metrics=metrics)

    async def exercise() -> dict:
        async with Client(server) as client:
            tools = {tool.name: tool for tool in (await client.list_tools()).tools}
            assert tools["house.activity_map"].annotations.read_only_hint is True
            assert not (await client.call_tool("archive.read_text", {"source": "live", "path": "logs/private-title.md"})).is_error
            assert not (await client.call_tool("archive.search_text", {"source": "live", "query": "secret-search-phrase"})).is_error
            assert not (await client.call_tool("mount.read_text", {"mount_id": "optional", "path": "other.txt"})).is_error
            assert (await client.call_tool("archive.read_text", {"source": "live", "path": "logs/missing.md"})).is_error
            result = await client.call_tool("house.activity_map", {})
            assert not result.is_error
            return result.structured_content

    report = asyncio.run(exercise())
    assert report["scope"] == "this_mcp_server_instance"
    assert report["started_at"] == metrics.started_at
    assert report["folders"] == [
        {"source_kind": "archive", "source_id": "live", "folder": "logs", "hits": 2},
        {"source_kind": "archive", "source_id": "live", "folder": "notes", "hits": 1},
        {"source_kind": "mount", "source_id": "optional", "folder": ".", "hits": 1},
    ]
    serialized = json.dumps(report)
    for secret in ("private-title", "secret-search-phrase", "private mount contents", str(live), str(mount)):
        assert secret not in serialized

    with serve_dashboard(metrics, 0) as url:
        parsed = urlsplit(url)
        conn = HTTPConnection("127.0.0.1", parsed.port, timeout=3)
        try:
            conn.request("GET", "/api/metrics", headers={"Authorization": "Bearer " + parsed.fragment})
            response = conn.getresponse()
            assert response.status == 200
            dashboard = json.loads(response.read())
        finally:
            conn.close()
    assert [(item["folder"], item["hits"]) for item in dashboard["folders"]] == [
        ("logs", 2), ("notes", 1), (".", 1)
    ]


def test_activity_map_is_fresh_for_each_server_instance(tmp_path: Path, monkeypatch) -> None:
    live = tmp_path / "live"
    (live / "used").mkdir(parents=True)
    (live / "used" / "note.md").write_text("hello", encoding="utf-8")
    monkeypatch.setenv("VESTIGIA_MCP_ACTIVITY_MAP_ENABLED", "true")
    monkeypatch.setenv("VESTIGIA_MCP_LIVE_ARCHIVE_ROOT", str(live))
    monkeypatch.setenv("VESTIGIA_MCP_STATE_DIR", str(tmp_path / "state"))
    settings = Settings.from_env()
    first = create_server(settings)
    second = create_server(settings)

    async def exercise() -> None:
        async with Client(first) as client:
            await client.call_tool("archive.read_text", {"source": "live", "path": "used/note.md"})
            report = await client.call_tool("house.activity_map", {})
            assert report.structured_content["folders"][0]["folder"] == "used"
        async with Client(second) as client:
            report = await client.call_tool("house.activity_map", {})
            assert report.structured_content["folders"] == []

    asyncio.run(exercise())


def test_map_is_available_in_an_opted_in_stdio_process(tmp_path: Path) -> None:
    live = tmp_path / "live"
    (live / "room").mkdir(parents=True)
    (live / "room" / "note.md").write_text("hello", encoding="utf-8")
    environment = {key: value for key, value in os.environ.items() if not key.startswith("VESTIGIA_MCP_")}
    environment.update({
        "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src"),
        "PYTHONDONTWRITEBYTECODE": "1",
        "VESTIGIA_MCP_ACTIVITY_MAP_ENABLED": "true",
        "VESTIGIA_MCP_LIVE_ARCHIVE_ROOT": str(live),
        "VESTIGIA_MCP_STATE_DIR": str(tmp_path / "state"),
        "VESTIGIA_MCP_DEPLOYMENT_ID": "stdio-fixture",
    })
    params = StdioServerParameters(
        command=sys.executable, args=["-m", "vestigia_mcp.cli"], env=environment,
    )

    async def exercise() -> None:
        async with Client(params) as client:
            await client.call_tool("archive.read_text", {"source": "live", "path": "room/note.md"})
            report = (await client.call_tool("house.activity_map", {})).structured_content
            assert report["deployment_id"] == "stdio-fixture"
            assert report["folders"] == [
                {"source_kind": "archive", "source_id": "live", "folder": "room", "hits": 1}
            ]

    asyncio.run(exercise())
