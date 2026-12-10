"""Synthetic private-pipe worker; every provider and Archive call is a fixture."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import time
from unittest.mock import patch

MAX_FRAME = 128 * 1024
ALLOWED_ENV = ("SYSTEMROOT", "WINDIR", "TEMP", "TMP", "PATH")
IDENTITY_KEYS = {"sessionId", "guildId", "channelId", "participantId", "botId"}
CONSENT_KEYS = {"participation", "external_audio_processing", "backend_inference", "audit_retention",
                "transcript_retention", "room_history"}
REQUIRED_CONSENT_KEYS = {"participation", "external_audio_processing", "backend_inference", "audit_retention"}
LIMIT_KEYS = {"duration_seconds", "max_delegations", "max_model_calls", "model_calls_per_delegation",
              "allowance_microusd", "voice_rate_microusd_per_minute",
              "voice_finalization_reserve_seconds", "per_model_call_microusd"}
ID = re.compile(r"^[A-Za-z0-9_.:-]{1,200}$")

# Defense in depth: this fixture never needs ambient provider or Archive
# credentials, even if someone invokes it outside its normal test launcher.
_kept_env = {key: os.environ[key] for key in ALLOWED_ENV if key in os.environ}
os.environ.clear()
os.environ.update(_kept_env)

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
from runtime_target import VoiceRuntimeTarget

def emit(message):
    sys.stdout.buffer.write(json.dumps(message, separators=(",", ":")).encode("utf-8") + b"\n")
    sys.stdout.buffer.flush()


def main():
    raw = sys.stdin.buffer.readline(MAX_FRAME + 1)
    if not raw or len(raw) > MAX_FRAME or not raw.endswith(b"\n"):
        raise ValueError("invalid worker bootstrap frame")
    bootstrap = json.loads(raw.decode("utf-8"))
    if (not isinstance(bootstrap, dict) or set(bootstrap) !=
            {"type", "root", "mode", "identity", "runtime_target", "session_policy", "bootstrap_digest"} or
            bootstrap["type"] != "initialize" or bootstrap["mode"] not in {"normal", "hold"}):
        raise ValueError("invalid worker bootstrap")
    digest_payload = {key: value for key, value in bootstrap.items() if key != "bootstrap_digest"}
    expected_bootstrap_digest = hashlib.sha256(json.dumps(
        digest_payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")).hexdigest()
    if (not isinstance(bootstrap["bootstrap_digest"], str) or
            not re.fullmatch(r"[0-9a-f]{64}", bootstrap["bootstrap_digest"]) or
            bootstrap["bootstrap_digest"] != expected_bootstrap_digest):
        raise ValueError("synthetic worker bootstrap digest mismatch")
    session_policy = bootstrap["session_policy"]
    if not isinstance(session_policy, dict) or set(session_policy) != {"consent", "limits", "archive_files"}:
        raise ValueError("invalid synthetic session policy")
    consent_payload = session_policy["consent"]
    if (not isinstance(consent_payload, dict) or set(consent_payload) != CONSENT_KEYS or
            any(type(value) is not bool for value in consent_payload.values()) or
            any(consent_payload[key] is not True for key in REQUIRED_CONSENT_KEYS)):
        raise ValueError("synthetic fixture requires explicit session consent")
    limits_payload = session_policy["limits"]
    if (not isinstance(limits_payload, dict) or set(limits_payload) != LIMIT_KEYS or
            any(type(value) is not int for value in limits_payload.values())):
        raise ValueError("invalid synthetic session limits")
    limits = VoiceSessionLimits(**limits_payload)
    archive_payload = session_policy["archive_files"]
    if not isinstance(archive_payload, list) or len(archive_payload) != 1:
        raise ValueError("invalid synthetic Archive grants")
    archive_grant = archive_payload[0]
    if (not isinstance(archive_grant, dict) or set(archive_grant) != {"source", "path", "sha256"} or
            archive_grant["source"] != "live" or archive_grant["path"] != "Shared/lantern.md" or
            not isinstance(archive_grant["sha256"], str) or
            not re.fullmatch(r"[0-9a-f]{64}", archive_grant["sha256"])):
        raise ValueError("invalid synthetic Archive grant")
    identity = bootstrap["identity"]
    if (not isinstance(identity, dict) or set(identity) != IDENTITY_KEYS or
            any(not isinstance(identity[key], str) or not ID.fullmatch(identity[key]) for key in IDENTITY_KEYS) or
            identity["participantId"] == identity["botId"]):
        raise ValueError("invalid worker identity")
    root_value = bootstrap["root"]
    if not isinstance(root_value, str) or len(root_value) > 4096:
        raise ValueError("invalid worker root")
    root = Path(root_value).resolve(strict=True)
    temporary_root = Path(tempfile.gettempdir()).resolve(strict=True)
    if (not root.is_dir() or root.parent != temporary_root or
            not root.name.startswith("voice-bridge-fixture-")):
        raise ValueError("worker root outside fixture boundary")
    target_payload = bootstrap["runtime_target"]
    if (not isinstance(target_payload, dict) or
            set(target_payload) != {"runtime_id", "home_path", "resident_id", "room_id"} or
            target_payload["runtime_id"] != "synthetic-fixture" or
            target_payload["resident_id"] != "fixture-resident" or
            target_payload["room_id"] != "voice-fixture" or
            not isinstance(target_payload["home_path"], str) or
            Path(target_payload["home_path"]).resolve() != (root / "home").resolve()):
        raise ValueError("invalid synthetic Runtime target")
    mode = bootstrap["mode"]
    session_id, guild_id, channel_id = identity["sessionId"], identity["guildId"], identity["channelId"]
    participant_id, bot_id = identity["participantId"], identity["botId"]
    archive = root / "archive"
    archive.mkdir(parents=True, exist_ok=True)
    os.environ.update({"VESTIGIA_CONTEXT_MCP_ENABLED": "true", "VESTIGIA_CONTEXT_MCP_LIVE_ARCHIVE_ROOT": str(archive),
                       "VESTIGIA_CURATION_ENABLED": "false"})
    content = "The synthetic lantern is blue."
    digest = hashlib.sha256(content.encode()).hexdigest()
    if archive_grant["sha256"] != digest:
        raise ValueError("synthetic Archive grant digest mismatch")
    files = [VoiceArchiveFile(**archive_grant)]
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
            (root / "provider-context.json").write_text(
                json.dumps(request.messages, ensure_ascii=False), encoding="utf-8")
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
        home = initialize_home(root / "home", name="Fixture Resident",
                               resident_id="fixture-resident", room_id="voice-fixture")
        runtime = CoreRuntime(load_config(home), provider=provider, fake=True)
        runtime_target = VoiceRuntimeTarget.from_mapping(target_payload)
        scope = VoiceScope("fixture", session_id, runtime.resident_id, runtime.room_id,
                           guild_id, channel_id, participant_id)
        bridge = GovernedSessionBridge(
            runtime, scope, bot_id=bot_id, runtime_target=runtime_target,
            limits=limits, consent=VoiceSessionConsent(**consent_payload), files=files,
            disclosure_allowed=lambda *_: True,
            context_review=lambda preview: VoiceRequestGrant.for_review(preview, approved=True), emit=emit,
            history_disclosure_allowed=lambda *_: True)
        try:
            emit({"type": "hello", "bootstrap_digest": bootstrap["bootstrap_digest"]})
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
            delegations_drained = bridge.close()
            emit({"type": "shutdown_ack", "bridge_closed": True,
                  "delegations_drained": delegations_drained})


if __name__ == "__main__":
    try:
        main()
    except Exception:
        sys.exit(1)

