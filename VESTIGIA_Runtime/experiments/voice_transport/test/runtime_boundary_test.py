"""Characterize the existing Runtime using synthetic data and a disposable home.

This is deliberately not a voice adapter or a production authorization check.
The provider and MCP response are fixtures; no network or real Archive is used.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "src"))

from vestigia.config import load_config
from vestigia.context_sources import ContextSourceResult
from vestigia.home import initialize_home
from vestigia.mcp_context_source import VestigiaArchiveMcpSource
from vestigia.models import NormalizedMessage
from vestigia.providers.fake import FakeProvider
from vestigia.runtime import CoreRuntime


class RuntimeVoiceBoundaryTest(unittest.TestCase):
    def test_synthetic_voice_like_turn_reaches_tool_pipeline_but_is_persisted_early(self):
        with tempfile.TemporaryDirectory(prefix="vestigia-voice-fixture-") as temporary:
            root = Path(temporary)
            archive = root / "archive"
            archive.mkdir()
            env = {
                "VESTIGIA_CONTEXT_MCP_ENABLED": "true",
                "VESTIGIA_CONTEXT_MCP_LIVE_ARCHIVE_ROOT": str(archive),
                "VESTIGIA_CURATION_ENABLED": "false",
            }
            provider = FakeProvider([
                '[[TOOL_ACTION {"action":"mcp.archive.read_text","source":"live",'
                '"path":"fixture.md","after":"continue"}]]',
                "The synthetic lantern is blue.",
            ])
            mcp_result = {
                "tool": "archive.read_text",
                "structured_content": {"source": "live", "path": "fixture.md",
                                       "content": "The synthetic lantern is blue."},
                "text_blocks": [], "image_blocks": [],
            }
            with patch.dict(os.environ, env, clear=True), patch.object(
                VestigiaArchiveMcpSource, "call_tool", return_value=mcp_result
            ) as mcp, patch.object(
                VestigiaArchiveMcpSource, "retrieve", return_value=ContextSourceResult(
                    source_name="vestigia_archive_mcp", layer_name="archive_mcp_context",
                    query="fixture", items=(), budget_tokens=500, required=False,
                    authority="archive_record_scoped",
                )
            ), patch("subprocess.Popen", side_effect=AssertionError("fixture must not start subprocesses")):
                home = initialize_home(root / "home", name="Fixture Resident")
                runtime = CoreRuntime(load_config(home), provider=provider, fake=True)
                result = runtime.chat(NormalizedMessage(
                    content="Synthetic voice transcript: look up the lantern.",
                    interface="voice_fixture", speaker_id="fixture-human",
                    room_id=runtime.room_id, external_id="fixture-session:request-1",
                ))
                turns = runtime.db.recent_turns(runtime.resident_id, runtime.room_id, 10)

            mcp.assert_called_once_with("archive.read_text", {"source": "live", "path": "fixture.md"})
            self.assertEqual(len(provider.requests), 2)
            self.assertIn("The synthetic lantern is blue.", json.dumps(provider.requests[1].messages))
            self.assertIn("The synthetic lantern is blue.", result.text)
            # No audio was generated or played in this fixture. Yet the normal
            # chat path writes both sides immediately; a real bridge must not
            # equate this assistant turn with speech heard by a participant.
            self.assertTrue(any(t["speaker_role"] == "user" and "voice transcript" in t["content"] for t in turns))
            self.assertTrue(any(t["speaker_role"] == "assistant" and "synthetic lantern" in t["content"] for t in turns))


if __name__ == "__main__":
    unittest.main()
