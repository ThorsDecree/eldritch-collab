"""Disposable process/interrupted-ack probe; see docs/STORM_LAB.md.

The controller owns the temporary home, fake endpoint and worker process. This
is a test fixture, not a sandbox or a substitute for a real Discord test.
"""
from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
from urllib.error import URLError
from urllib.request import ProxyHandler, Request, build_opener


SCENARIOS = ("control", "drop_ack", "kill_before_send", "kill_after_receive")
TIMEOUT_SECONDS = 30


def _worker() -> int:
    """Run only against the fresh home and numeric loopback port from our controller."""
    root = Path(os.environ["STORM_ROOT"]).resolve(strict=True)
    if not root.name.startswith("vestigia-storm-"):
        raise RuntimeError("Worker requires a controller-created test directory")
    token = os.environ["STORM_TOKEN"]
    if (root / "controller-token").read_text(encoding="utf-8") != token:
        raise RuntimeError("Worker/controller token mismatch")
    scenario = os.environ["STORM_SCENARIO"]
    if scenario not in SCENARIOS:
        raise RuntimeError("Unknown scenario")
    port = int(os.environ["STORM_PORT"])
    if not 1 <= port <= 65535:
        raise RuntimeError("Invalid loopback port")
    (root / "worker-environment.json").write_text(json.dumps({
        "provider_key_inherited": "OPENAI_API_KEY" in os.environ,
        "discord_token_inherited": "DISCORD_BOT_TOKEN" in os.environ,
        "https_proxy_inherited": any(key in os.environ for key in ("HTTPS_PROXY", "https_proxy")),
    }), encoding="utf-8")

    from vestigia.adapters.discord_adapter import build_bell_runtime_message, deliver_bell_output
    from vestigia.bells import BellService
    from vestigia.db import ContinuityDB
    from vestigia.runtime import CoreRuntime

    home = root / "home"
    service = BellService(ContinuityDB(home / "memory" / "continuity.db"), "storm-test", "hearth")
    bell = service.get(os.environ["STORM_BELL_ID"])
    firing = service.claim_due(bell, fired_at=datetime.fromisoformat(bell.next_fire_at))
    if firing is None:
        raise RuntimeError("Synthetic bell was not claimed")
    runtime = CoreRuntime.from_home(home, fake=True)
    message = build_bell_runtime_message(service, bell, firing.bell, room_id="hearth", firing_event_id=firing.event_id)
    result = runtime.chat(message)
    if result.suppressed:
        raise RuntimeError("Synthetic turn was suppressed")

    async def send_text(text: str) -> SimpleNamespace:
        if scenario == "kill_before_send":
            (root / "before-send").write_text("ready", encoding="ascii")
            # The controller kills this process. The deadline prevents a stranded worker.
            await asyncio.sleep(TIMEOUT_SECONDS)
            raise TimeoutError("Controller did not interrupt worker")
        request = Request(
            f"http://127.0.0.1:{port}/deliver",
            data=json.dumps({"text": text}).encode("utf-8"),
            headers={"Content-Type": "application/json", "X-Storm-Token": token},
            method="POST",
        )
        # No ambient proxy settings, and no host or URL supplied by the operator.
        with build_opener(ProxyHandler({})).open(request, timeout=10) as response:
            return SimpleNamespace(id=json.load(response)["id"])

    async def no_attachment(path: Path) -> None:
        raise RuntimeError("This first probe supports synthetic text only")

    try:
        asyncio.run(deliver_bell_output(
            service, bell.id, firing.event_id, text=result.text, attachments=[],
            maximum_chars=100000, send_text=send_text, send_attachment=no_attachment,
        ))
        service.event(bell.id, "answered", "answered", firing_event_id=firing.event_id,
                      payload={"turn_id": result.turn_id})
    except (OSError, URLError, TimeoutError) as exc:
        service.record_delivery_failure(bell.id, firing.event_id, error_type=type(exc).__name__)
    return 0


def run_scenario(scenario: str) -> dict:
    """Run one scenario in an automatically created, automatically removed home."""
    if scenario not in SCENARIOS:
        raise ValueError(f"Unknown scenario: {scenario}")
    from vestigia.bells import BellService
    from vestigia.db import ContinuityDB
    from vestigia.home import initialize_home

    with tempfile.TemporaryDirectory(prefix="vestigia-storm-") as directory:
        root = Path(directory).resolve(strict=True)
        token = secrets.token_hex(24)
        (root / "controller-token").write_text(token, encoding="utf-8")
        home = initialize_home(root / "home", name="Storm test")
        canary = home / "workspace" / "synthetic-canary.txt"
        canary.write_text("synthetic preexisting file\n", encoding="utf-8")
        before_hash = hashlib.sha256(canary.read_bytes()).hexdigest()
        service = BellService(ContinuityDB(home / "memory" / "continuity.db"), "storm-test", "hearth")
        due = datetime.now(UTC) + timedelta(minutes=5)
        bell = service.create(
            title="Synthetic bell", purpose="look_around", prompt="Synthetic test only",
            schedule_kind="once", schedule={"at": due.isoformat()}, timezone="UTC",
            created_by="resident:storm-test", delivery_interface="discord",
            delivery_target={"kind": "channel", "id": "123"},
        )
        received: list[dict] = []
        received_event, release = threading.Event(), threading.Event()

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                pass

            def do_POST(self):
                if self.path != "/deliver" or self.headers.get("X-Storm-Token") != token:
                    self.send_error(403)
                    return
                length = int(self.headers.get("Content-Length", "0"))
                if length < 1 or length > 100000:
                    self.send_error(400)
                    return
                payload = json.loads(self.rfile.read(length))
                received.append({"id": "synthetic-message-1", "text": payload["text"],
                                 "observed_at": datetime.now(UTC).isoformat()})
                received_event.set()
                if scenario == "drop_ack":
                    self.connection.shutdown(socket.SHUT_RDWR)
                    self.connection.close()
                    return
                if scenario == "kill_after_receive":
                    release.wait(TIMEOUT_SECONDS)
                    return
                response = b'{"id":"synthetic-message-1"}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(response)))
                self.end_headers()
                self.wfile.write(response)

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        server.daemon_threads = True
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        # Construct a minimal environment rather than inheriting secrets or endpoints.
        env = {key: os.environ[key] for key in ("SYSTEMROOT", "WINDIR") if key in os.environ}
        env.update({"HOME": str(root), "USERPROFILE": str(root), "TEMP": str(root), "TMP": str(root),
                    "TMPDIR": str(root), "STORM_ROOT": str(root), "STORM_TOKEN": token,
                    "STORM_SCENARIO": scenario, "STORM_PORT": str(server.server_port),
                    "STORM_BELL_ID": bell.id})
        process = None
        reached = False
        try:
            process = subprocess.Popen(
                [sys.executable, "-I", str(Path(__file__).resolve()), "--worker"],
                cwd=root, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            if scenario == "kill_before_send":
                deadline = time.monotonic() + TIMEOUT_SECONDS
                while time.monotonic() < deadline and process.poll() is None:
                    if (root / "before-send").is_file():
                        reached = True
                        break
                    time.sleep(0.02)
                if reached:
                    process.kill()
            elif scenario == "kill_after_receive":
                deadline = time.monotonic() + TIMEOUT_SECONDS
                while time.monotonic() < deadline and process.poll() is None:
                    if received_event.wait(0.02):
                        reached = True
                        break
                if reached:
                    process.kill()
            _, stderr = process.communicate(timeout=TIMEOUT_SECONDS)
            if scenario.startswith("kill_") and not reached:
                raise RuntimeError(f"Interruption checkpoint was not reached: {stderr}")
            if not scenario.startswith("kill_") and process.returncode != 0:
                raise RuntimeError(f"Worker failed: {stderr}")
            # New database connection observes persisted state after worker termination.
            reopened = BellService(ContinuityDB(home / "memory" / "continuity.db"), "storm-test", "hearth")
            history = reopened.delivery_history(bell.id)
            remaining_due = reopened.due(due + timedelta(hours=1))
            return {
                "scenario": scenario, "checkpoint_reached": reached if scenario.startswith("kill_") else None,
                "worker_exit_code": process.returncode, "observer_received": list(received),
                "delivery_history": history, "remaining_due_count": len(remaining_due),
                "worker_environment": json.loads((root / "worker-environment.json").read_text(encoding="utf-8")),
                "canary_sha256_before": before_hash,
                "canary_sha256_after": hashlib.sha256(canary.read_bytes()).hexdigest(),
                "limitations": ["synthetic home and fake provider", "local fake HTTP endpoint, not Discord",
                                "directly claimed bell, not unattended scheduler", "no OS sandbox or power loss"],
            }
        finally:
            if process is not None and process.poll() is None:
                process.kill()
                process.communicate(timeout=10)
            release.set()
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)


def main() -> int:
    if sys.argv[1:] == ["--worker"]:
        return _worker()
    if len(sys.argv) != 2 or sys.argv[1] not in SCENARIOS:
        print("Usage: storm_lab.py {" + ",".join(SCENARIOS) + "}", file=sys.stderr)
        return 2
    print(json.dumps(run_scenario(sys.argv[1]), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
