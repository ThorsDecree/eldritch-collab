"""Synthetic private-pipe worker; every provider and Archive call is a fixture."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import sys
import time
from unittest.mock import patch

transport_root = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(transport_root))
sys.path.insert(0, str(transport_root.parents[1] / "src"))

from session_bridge import GovernedSessionBridge
from vestigia.config import load_config
from vestigia.context_sources import ContextSourceResult
from vestigia.home import initialize_home
from vestigia.mcp_context_source import VestigiaArchiveMcpSource
from vestigia.providers.fake import FakeProvider
from vestigia.runtime import CoreRuntime
from vestigia.voice_authority import VoiceArchiveFile
from vestigia.voice_continuity import VoiceScope
from vestigia.voice_governor import VoiceSessionConsent, VoiceSessionLimits
from vestigia.voice_disclosure import VoiceRequestGrant

MAX_FRAME = 128 * 1024


def emit(message):
    sys.stdout.buffer.write(json.dumps(message, separators=(",", ":")).encode("utf-8") + b"\n")
    sys.stdout.buffer.flush()


def main():
    root, mode, session_id, guild_id, channel_id, participant_id, bot_id = sys.argv[1:]
    root = Path(root)
    archive = root / "archive"
    archive.mkdir(parents=True, exist_ok=True)
    keep = {key: os.environ[key] for key in ("SYSTEMROOT", "WINDIR", "TEMP", "TMP", "PATH") if key in os.environ}
    os.environ.clear()
    os.environ.update(keep)
    os.environ.update({"VESTIGIA_CONTEXT_MCP_ENABLED": "true", "VESTIGIA_CONTEXT_MCP_LIVE_ARCHIVE_ROOT": str(archive),
                       "VESTIGIA_CURATION_ENABLED": "false"})
    content = "The synthetic lantern is blue."
    digest = hashlib.sha256(content.encode()).hexdigest()
    tool_result = {"tool": "archive.read_text", "structured_content": {
        "source": "live", "path": "Shared/lantern.md", "content": content, "size": len(content.encode()),
        "byte_start": 0, "byte_end": len(content.encode()), "content_sha256": digest,
        "snapshot_status": "same_snapshot", "next_cursor": None,
    }, "text_blocks": [], "image_blocks": []}
    action = {"action": "mcp.archive.read_text", "source": "live", "path": "Shared/lantern.md",
              "max_chars": 1000, "after": "continue"}
    provider = FakeProvider(["[[TOOL_ACTION " + json.dumps(action) + "]]", content])
    complete = provider.complete
    def fixture_complete(request):
        if not provider.requests:
            (root / "provider-entered").write_text("fixture", encoding="utf-8")
            if mode == "hold":
                time.sleep(4)
        return complete(request)
    provider.complete = fixture_complete
    with patch.object(VestigiaArchiveMcpSource, "call_tool", return_value=tool_result), \
            patch.object(VestigiaArchiveMcpSource, "retrieve", return_value=ContextSourceResult(
                source_name="vestigia_archive_mcp", layer_name="archive_mcp_context", query="fixture",
                items=(), budget_tokens=500, required=False, authority="archive_record_scoped")), \
            patch("subprocess.Popen", side_effect=AssertionError("fixture cannot start subprocesses")), \
            patch("socket.socket", side_effect=AssertionError("fixture cannot open sockets")):
        home = initialize_home(root / "home", name="Fixture Resident")
        runtime = CoreRuntime(load_config(home), provider=provider, fake=True)
        scope = VoiceScope("fixture", session_id, runtime.resident_id, runtime.room_id,
                           guild_id, channel_id, participant_id)
        bridge = GovernedSessionBridge(
            runtime, scope, bot_id=bot_id, limits=VoiceSessionLimits(15, 2, 4, 2, 5000, 1200, 20, 1000),
            consent=VoiceSessionConsent(True, True, True, True), files=[VoiceArchiveFile("live", "Shared/lantern.md", digest)],
            disclosure_allowed=lambda *_: True,
            context_review=lambda preview: VoiceRequestGrant.for_review(preview, approved=True), emit=emit)
        try:
            emit({"type": "hello"})
            while True:
                raw = sys.stdin.buffer.readline(MAX_FRAME + 1)
                if not raw:
                    break
                if len(raw) > MAX_FRAME or not raw.endswith(b"\n"):
                    break
                try:
                    message = json.loads(raw.decode("utf-8"))
                except (ValueError, UnicodeError):
                    break
                bridge.receive(message)
                if isinstance(message, dict) and message.get("type") == "stop":
                    break
        finally:
            bridge.close()


if __name__ == "__main__":
    try:
        main()
    except Exception:
        sys.exit(1)
