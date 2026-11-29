from __future__ import annotations

import asyncio
import json
from http.client import HTTPConnection
from pathlib import Path
from urllib.parse import urlsplit

from mcp import Client
from PIL import Image

from vestigia_mcp.config import Settings
from vestigia_mcp.dashboard import serve_dashboard
from vestigia_mcp.dashboard_metrics import DashboardMetrics
from vestigia_mcp.server import create_server


def test_dashboard_observes_retrieval_without_exposing_payloads(tmp_path: Path, monkeypatch) -> None:
    archive = tmp_path / "archive"
    archive.mkdir()
    (archive / "logs").mkdir()
    (archive / "logs" / "private-title.md").write_text(
        "secret-search-phrase\nsecret-search-phrase\n", encoding="utf-8",
    )
    Image.new("RGB", (2, 2)).save(archive / "logs" / "picture.png")
    mount = tmp_path / "mount"
    mount.mkdir()
    (mount / "other.txt").write_text("mounted source", encoding="utf-8")
    registry = tmp_path / "mounts.json"
    registry.write_text(json.dumps({
        "schema_version": "vestigia.mounts.v0.1",
        "mounts": [{"id": "optional", "root": str(mount), "access": "read"}],
    }), encoding="utf-8")
    monkeypatch.setenv("VESTIGIA_MCP_LIVE_ARCHIVE_ROOT", str(archive))
    monkeypatch.setenv("VESTIGIA_MCP_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("VESTIGIA_MCP_MOUNTS_FILE", str(registry))
    metrics = DashboardMetrics("fixture")
    server = create_server(Settings.from_env())
    server.middleware.append(metrics.observe)

    async def retrieve() -> None:
        async with Client(server) as client:
            result = await client.call_tool("archive.read_text", {"source": "live", "path": "logs/private-title.md"})
            assert not result.is_error
            result = await client.call_tool("archive.search_text", {"source": "live", "query": "secret-search-phrase"})
            assert not result.is_error
            result = await client.call_tool("archive.read_media", {"source": "live", "path": "logs/picture.png"})
            assert not result.is_error
            result = await client.call_tool("mount.read_text", {"mount_id": "optional", "path": "other.txt"})
            assert not result.is_error
            result = await client.call_tool("archive.read_text", {"source": "live", "path": "logs/missing.md"})
            assert result.is_error

    asyncio.run(retrieve())

    with serve_dashboard(metrics, 0) as url:
        parsed = urlsplit(url)
        authority = parsed.netloc
        auth = {"Authorization": "Bearer " + parsed.fragment}

        def get(path: str, headers: dict[str, str] | None = None) -> tuple[int, bytes, str]:
            conn = HTTPConnection("127.0.0.1", parsed.port, timeout=3)
            try:
                conn.request("GET", path, headers=headers or {})
                response = conn.getresponse()
                return response.status, response.read(), response.headers["Content-Type"]
            finally:
                conn.close()

        assert get("/api/metrics")[0] == 401
        assert get("/api/metrics?token=" + parsed.fragment)[0] == 404
        assert get("/api/metrics", {**auth, "Host": "elsewhere.test"})[0] == 403
        assert get("/api/metrics", {**auth, "Origin": "http://elsewhere.test"})[0] == 403
        assert get("/")[:1] == (200,)
        assert get("/dashboard.js")[2].startswith("text/javascript")
        for name in ("vesti", "chloe", "liora"):
            assert get(f"/{name}.png")[1].startswith(b"\x89PNG\r\n\x1a\n")
        code, body, _ = get("/api/metrics", {**auth, "Origin": f"http://{authority}"})
        assert code == 200

    assert b"private-title" not in body and b"secret-search-phrase" not in body
    assert str(archive).encode() not in body
    snapshot = json.loads(body)
    totals = snapshot["totals"]
    assert totals["tool_calls"] == 5
    assert totals["tool_errors"] == 1
    assert totals["file_reads"] == 3
    assert totals["searches"] == 1
    assert totals["search_hits"] == 2
    assert totals["search_files_scanned"] == 1
    assert totals["received_bytes"] > 0 and totals["sent_bytes"] > 0
    assert totals.get("measurement_errors", 0) == 0
    assert len(snapshot["minutes"]) == 60
    assert sum(bucket.get("tool_calls", 0) for bucket in snapshot["minutes"]) == 5
    assert snapshot["folders"] == [
        {"source": "Archive · live", "folder": "logs", "hits": 3},
        {"source": "Mount · optional", "folder": ".", "hits": 1},
    ]
