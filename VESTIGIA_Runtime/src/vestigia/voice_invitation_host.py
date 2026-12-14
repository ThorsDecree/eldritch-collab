"""Runtime-owned lifecycle for the consent-gated Discord voice invitation host."""
from __future__ import annotations

import os
import queue
import re
import shutil
import signal
import subprocess
import threading
import time
from pathlib import Path
from typing import Any


_READY_LINE = "[voice-invitation-host] ready"
_SAFE_EVENT = re.compile(r"^\[voice-invitation-host\] [a-z0-9_:-]+$")
_SAFE_ERROR = re.compile(r"^[a-z][a-z0-9_:-]{0,100}$")
_NODE_VERSION = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)")


def _safe_node_environment() -> dict[str, str]:
    """Keep the sidecar's environment small; its secrets come from its local config."""
    allowed = {
        "PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "USERPROFILE",
        "APPDATA", "LOCALAPPDATA", "PROGRAMDATA", "HOME",
        "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY",
    }
    return {key: value for key, value in os.environ.items() if key.upper() in allowed}


def _node_at_least_22_13(version_text: str) -> bool:
    match = _NODE_VERSION.match(version_text.strip())
    if not match:
        return False
    major, minor, _patch = (int(part) for part in match.groups())
    return major > 22 or (major == 22 and minor >= 13)


class VoiceInvitationHostSupervisor:
    """Start, readiness-check, and stop the Runtime's local Node voice host."""

    def __init__(
        self,
        runtime_root: str | Path,
        *,
        config_path: str | Path | None = None,
        startup_timeout: float = 45.0,
        shutdown_timeout: float = 45.0,
    ) -> None:
        self.runtime_root = Path(runtime_root).expanduser().resolve()
        self.config_path = Path(config_path).expanduser() if config_path else None
        self.startup_timeout = startup_timeout
        self.shutdown_timeout = shutdown_timeout
        self._process: subprocess.Popen[str] | None = None
        self._ready = False
        self._stopping = False
        self._lines: queue.Queue[str | None] = queue.Queue()
        self._reader: threading.Thread | None = None
        self._consumer: threading.Thread | None = None
        self._startup_error: str | None = None

    @property
    def is_ready(self) -> bool:
        process = self._process
        return self._ready and process is not None and process.poll() is None

    def _paths(self) -> tuple[Path, Path, Path]:
        host_dir = self.runtime_root / "experiments" / "voice_transport"
        script = host_dir / "runtime_voice_invitation_host.cjs"
        selected_config = self.config_path or host_dir / "runtime-canary.local.json"
        if not selected_config.is_absolute():
            selected_config = self.runtime_root / selected_config
        return host_dir, script, selected_config.resolve()

    def _report_line(self, line: str) -> None:
        if _SAFE_EVENT.fullmatch(line):
            print(line, flush=True)
        elif _SAFE_ERROR.fullmatch(line):
            self._startup_error = line

    def _read_output(self, stream: Any) -> None:
        try:
            for raw_line in stream:
                self._lines.put(raw_line.rstrip("\r\n"))
        except (OSError, ValueError):
            pass
        finally:
            self._lines.put(None)

    def _consume_output(self) -> None:
        while not self._stopping:
            try:
                line = self._lines.get(timeout=0.5)
            except queue.Empty:
                continue
            if line is None:
                process = self._process
                if not self._stopping:
                    self._ready = False
                    code = process.poll() if process is not None else None
                    print(
                        "[voice-invitation-host] process_exited"
                        + (f":{code}" if code is not None else ""),
                        flush=True,
                    )
                return
            self._report_line(line)

    def _check_prerequisites(
        self, host_dir: Path, script: Path, config_path: Path
    ) -> str:
        if not script.is_file():
            raise RuntimeError(
                "Voice invitations are enabled, but the Runtime voice host is missing. "
                "Update the Runtime installation before starting it."
            )
        if not config_path.is_file():
            raise RuntimeError(
                "Voice invitations are enabled, but runtime-canary.local.json is missing. "
                "Place the private host config in experiments/voice_transport or set "
                "VESTIGIA_DISCORD_VOICE_INVITATION_HOST_CONFIG."
            )
        if not (host_dir / "package-lock.json").is_file():
            raise RuntimeError("Runtime voice host package-lock.json is missing.")
        for package in ("discord.js", "@discordjs/voice"):
            if not (host_dir / "node_modules" / package / "package.json").is_file():
                raise RuntimeError(
                    "Runtime voice host dependencies are not installed. "
                    "Run the Runtime updater or npm ci --ignore-scripts in "
                    "experiments/voice_transport."
                )

        node = shutil.which("node")
        if not node:
            raise RuntimeError("Node.js 22.13 or newer is required for voice invitations.")
        try:
            result = subprocess.run(
                [node, "--version"],
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
                env=_safe_node_environment(),
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise RuntimeError("Could not check the Runtime voice host's Node.js version.") from exc
        if result.returncode or not _node_at_least_22_13(result.stdout):
            raise RuntimeError("Node.js 22.13 or newer is required for voice invitations.")
        return node

    def start(self) -> None:
        if self.is_ready:
            return
        host_dir, script, config_path = self._paths()
        node = self._check_prerequisites(host_dir, script, config_path)
        command = [node, str(script), "--config", str(config_path)]
        creationflags = (
            subprocess.CREATE_NEW_PROCESS_GROUP
            if os.name == "nt" and hasattr(subprocess, "CREATE_NEW_PROCESS_GROUP")
            else 0
        )
        try:
            process = subprocess.Popen(
                command,
                cwd=host_dir,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                env=_safe_node_environment(),
                creationflags=creationflags,
            )
        except OSError as exc:
            raise RuntimeError("Could not start the Runtime voice invitation host.") from exc

        self._process = process
        self._stopping = False
        self._ready = False
        self._startup_error = None
        self._reader = threading.Thread(
            target=self._read_output,
            args=(process.stdout,),
            name="vestigia-voice-host-output",
            daemon=True,
        )
        self._reader.start()

        deadline = time.monotonic() + self.startup_timeout
        try:
            while time.monotonic() < deadline:
                remaining = max(0.05, min(0.5, deadline - time.monotonic()))
                try:
                    line = self._lines.get(timeout=remaining)
                except queue.Empty:
                    if process.poll() is not None:
                        break
                    continue
                if line is None:
                    break
                if line == _READY_LINE:
                    if process.poll() is not None:
                        break
                    self._ready = True
                    self._consumer = threading.Thread(
                        target=self._consume_output,
                        name="vestigia-voice-host-monitor",
                        daemon=True,
                    )
                    self._consumer.start()
                    print("[voice-invitation-host] runtime_supervised_ready", flush=True)
                    return
                self._report_line(line)
                if process.poll() is not None:
                    break
            detail = f" ({self._startup_error})" if self._startup_error else ""
            raise RuntimeError(
                "Runtime voice invitation host exited before reporting readiness" + detail
            )
        except Exception:
            self.stop()
            raise

    def stop(self) -> None:
        process = self._process
        if process is None:
            return
        self._stopping = True
        self._ready = False
        if process.poll() is None:
            try:
                if os.name == "nt" and hasattr(signal, "CTRL_BREAK_EVENT"):
                    process.send_signal(signal.CTRL_BREAK_EVENT)
                else:
                    process.send_signal(signal.SIGINT)
            except (OSError, ValueError):
                try:
                    process.terminate()
                except OSError:
                    pass
            try:
                process.wait(timeout=self.shutdown_timeout)
            except subprocess.TimeoutExpired:
                try:
                    process.terminate()
                    process.wait(timeout=5)
                except (OSError, subprocess.TimeoutExpired):
                    try:
                        process.kill()
                        process.wait(timeout=5)
                    except (OSError, subprocess.TimeoutExpired):
                        pass
        if process.stdout is not None:
            try:
                process.stdout.close()
            except OSError:
                pass
        if self._reader is not None:
            self._reader.join(timeout=1)
        if self._consumer is not None:
            self._consumer.join(timeout=1)
        self._process = None
        self._reader = None
        self._consumer = None
        print("[voice-invitation-host] runtime_supervised_stopped", flush=True)
