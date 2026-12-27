from __future__ import annotations

import hmac
import json
import secrets
import webbrowser
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
from urllib.parse import parse_qs, urlsplit
from typing import Any

from . import __version__
from .catalog import catalog_report, load_catalog
from .layout import ManagedLayout
from .operations import OperationError, OperationRegistry
from .planning import build_install_plan


_UI_ASSETS = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/styles.css": ("styles.css", "text/css; charset=utf-8"),
    "/wizard-state.js": ("wizard-state.js", "text/javascript; charset=utf-8"),
}
_CONTENT_SECURITY_POLICY = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self'; "
    "img-src 'self' data:; "
    "connect-src 'self'; "
    "object-src 'none'; "
    "base-uri 'none'; "
    "form-action 'none'; "
    "frame-ancestors 'none'"
)
_MAX_OPERATION_BODY_BYTES = 2 * 1024 * 1024


class _ManagerUiHandler(BaseHTTPRequestHandler):
    server_version = "VESTIGIA-Manager"
    sys_version = ""

    def _send_bytes(
        self,
        status: int,
        content_type: str,
        body: bytes,
        *,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Security-Policy", _CONTENT_SECURITY_POLICY)
        for name, value in (extra_headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _send_json(
        self,
        status: int,
        value: dict[str, Any],
        *,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        body = json.dumps(value, ensure_ascii=False, indent=2).encode("utf-8")
        self._send_bytes(status, "application/json; charset=utf-8", body, extra_headers=extra_headers)

    def _valid_host(self) -> bool:
        port = self.server.server_port
        expected = "127.0.0.1" if port == 80 else f"127.0.0.1:{port}"
        supplied = self.headers.get("Host", "").strip().casefold()
        if supplied == expected.casefold():
            return True
        self._send_json(400, {"error": "invalid_host", "message": "Use the Manager's local loopback address."})
        return False

    def _valid_origin(self) -> bool:
        supplied = self.headers.get("Origin")
        if supplied is None:
            return True
        expected = self.server.origin
        if supplied.rstrip("/").casefold() == expected.casefold():
            return True
        self._send_json(403, {"error": "invalid_origin", "message": "This local interface accepts same-origin requests only."})
        return False

    def _valid_session(self) -> bool:
        supplied = self.headers.get("X-VESTIGIA-Session", "")
        expected = self.server.session_token
        if hmac.compare_digest(supplied.encode("utf-8"), expected.encode("utf-8")):
            return True
        self._send_json(401, {"error": "session_required", "message": "Open the Manager from its local launch link."})
        return False

    def do_GET(self) -> None:
        if len(self.path) > 8192:
            self._send_json(414, {"error": "request_too_long"})
            return
        if not self._valid_host() or not self._valid_origin():
            return

        parsed = urlsplit(self.path)
        asset = _UI_ASSETS.get(parsed.path)
        if asset is not None:
            asset_name, content_type = asset
            try:
                body = files("vestigia_manager").joinpath("ui_assets", asset_name).read_bytes()
            except OSError:
                self._send_json(500, {"error": "ui_asset_unavailable"})
                return
            self._send_bytes(200, content_type, body)
            return

        if not parsed.path.startswith("/api/"):
            self._send_json(404, {"error": "not_found"})
            return
        if not self._valid_session():
            return

        if parsed.path == "/api/status":
            self._send_json(200, {
                "schema_version": "vestigia.manager-ui-status.v0.1",
                "manager_version": __version__,
                "read_only": True,
                "bind": "127.0.0.1",
                "available_views": ["catalog", "layout", "recovery"],
                "available_actions": ["inspect_transactions", "acquire_pinned_sources", "install_verified_sources", "confirmed_recovery"],
            })
            return

        if parsed.path == "/api/catalog":
            try:
                catalog, origin = load_catalog()
                report = catalog_report(catalog, origin)
            except (OSError, ValueError):
                self._send_json(500, {"error": "catalog_unavailable", "read_only": True})
                return
            self._send_json(200, {**report, "read_only": True})
            return

        if parsed.path == "/api/plan":
            query = parse_qs(parsed.query, keep_blank_values=True)
            allowed = {"root", "suite", "minimum_free_bytes"}
            if set(query) - allowed:
                self._send_json(400, {
                    "error": "unexpected_plan_parameter",
                    "message": "Use only destination, suite, and free-space threshold values.",
                })
                return
            roots = query.get("root", [])
            suites = query.get("suite", [])
            thresholds = query.get("minimum_free_bytes", [])
            if (
                len(roots) != 1
                or not roots[0].strip()
                or len(roots[0]) > 4096
                or len(suites) != 1
                or not suites[0].strip()
                or len(suites[0]) > 128
                or len(thresholds) > 1
            ):
                self._send_json(400, {
                    "error": "invalid_plan_request",
                    "message": "Provide one destination and one catalog suite. The free-space threshold is optional.",
                })
                return
            if not Path(roots[0]).expanduser().is_absolute():
                self._send_json(400, {
                    "error": "destination_must_be_absolute",
                    "message": "Choose a full absolute path for the installation destination.",
                })
                return
            minimum_free_bytes = None
            if thresholds:
                raw_threshold = thresholds[0]
                if not raw_threshold.isdecimal():
                    self._send_json(400, {
                        "error": "invalid_free_space_threshold",
                        "message": "The free-space threshold must be a positive number of bytes.",
                    })
                    return
                minimum_free_bytes = int(raw_threshold)
                if not 0 < minimum_free_bytes <= 2**63 - 1:
                    self._send_json(400, {
                        "error": "invalid_free_space_threshold",
                        "message": "The free-space threshold must be a positive number of bytes.",
                    })
                    return
            try:
                plan = build_install_plan(
                    roots[0],
                    suite_id=suites[0],
                    minimum_free_bytes=minimum_free_bytes,
                )
            except (OSError, ValueError, RuntimeError):
                self._send_json(400, {
                    "error": "plan_unavailable",
                    "message": "Could not build this plan. Check the destination and selected catalog suite.",
                })
                return
            self._send_json(200, plan)
            return

        if parsed.path.startswith("/api/operations/"):
            operation_id = parsed.path.removeprefix("/api/operations/")
            try:
                snapshot = self.server.operations.get(operation_id)
            except OperationError as exc:
                self._send_json(exc.status, {"error": exc.code, "message": str(exc)})
                return
            self._send_json(200, snapshot)
            return

        if parsed.path == "/api/recovery":
            query = parse_qs(parsed.query, keep_blank_values=True)
            roots = query.get("root", [])
            if set(query) != {"root"} or len(roots) != 1:
                self._send_json(400, {"error": "invalid_recovery_request", "message": "Provide one destination to inspect."})
                return
            try:
                report = self.server.operations.discover_root(roots[0])
            except OperationError as exc:
                self._send_json(exc.status, {"error": exc.code, "message": str(exc)})
                return
            self._send_json(200, report)
            return

        if parsed.path == "/api/layout":
            values = parse_qs(parsed.query, keep_blank_values=True).get("root", [])
            if len(values) != 1 or not values[0] or len(values[0]) > 4096:
                self._send_json(400, {
                    "error": "invalid_root",
                    "message": "Provide one installation root path to preview.",
                    "read_only": True,
                })
                return
            try:
                layout = ManagedLayout(values[0])
                directories = [
                    {"path": relative, "absolute_path": str(path)}
                    for kind, relative, path in layout.planned_paths()
                    if kind == "directory"
                ]
                files_to_create = [
                    {"path": relative, "absolute_path": str(path)}
                    for kind, relative, path in layout.planned_paths()
                    if kind == "file"
                ]
            except (OSError, ValueError):
                self._send_json(400, {"error": "invalid_root", "read_only": True})
                return
            self._send_json(200, {
                "schema_version": "vestigia.manager-layout-preview.v0.1",
                "root": str(layout.root),
                "writes_files": False,
                "read_only": True,
                "directories": directories,
                "files": files_to_create,
            })
            return

        self._send_json(404, {"error": "not_found"})

    def do_POST(self) -> None:
        if len(self.path) > 8192:
            self._send_json(414, {"error": "request_too_long"})
            return
        if not self._valid_host() or not self._valid_origin() or not self._valid_session():
            return
        parsed = urlsplit(self.path)
        if parsed.query or parsed.path not in {
            "/api/operations/acquire",
            "/api/operations/install",
            "/api/recovery/preview",
            "/api/recovery/confirm",
        }:
            self._send_json(404, {"error": "not_found"})
            return
        if self.headers.get_content_type() != "application/json":
            self._send_json(415, {"error": "json_required", "message": "Send the confirmed operation as JSON."})
            return
        raw_length = self.headers.get("Content-Length", "")
        if not raw_length.isdecimal():
            self._send_json(411, {"error": "content_length_required"})
            return
        length = int(raw_length)
        if length <= 0 or length > _MAX_OPERATION_BODY_BYTES:
            self._send_json(413, {"error": "request_body_too_large"})
            return
        try:
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError, RecursionError):
            self._send_json(400, {"error": "invalid_json", "message": "The operation request must be valid JSON."})
            return
        if not isinstance(payload, dict):
            self._send_json(400, {"error": "invalid_operation_request"})
            return
        try:
            if parsed.path == "/api/operations/acquire":
                if set(payload) != {"operation_id", "plan", "confirm"}:
                    raise OperationError("invalid_operation_request", "Review the plan and confirm source acquisition.")
                if payload["confirm"] is not True:
                    raise OperationError("confirmation_required", "Check the source-acquisition confirmation before continuing.")
                snapshot = self.server.operations.start_acquisition(payload["operation_id"], payload["plan"])
            elif parsed.path == "/api/operations/install":
                if set(payload) != {"operation_id", "preview_digest", "confirm"}:
                    raise OperationError("invalid_operation_request", "Review the install preview and confirm installation.")
                if payload["confirm"] is not True:
                    raise OperationError("confirmation_required", "Check the install confirmation after reviewing its effects.")
                snapshot = self.server.operations.start_install(payload["operation_id"], payload["preview_digest"])
            elif parsed.path == "/api/recovery/preview":
                if set(payload) != {"root", "transaction_id", "action"}:
                    raise OperationError("invalid_recovery_request", "Choose a transaction and action from the current inspection.")
                snapshot = self.server.operations.preview_recovery(payload["root"], payload["transaction_id"], payload["action"])
                self._send_json(200, snapshot)
                return
            else:
                expected = {"operation_id", "root", "transaction_id", "action", "preview_digest", "confirm"}
                if set(payload) != expected:
                    raise OperationError("invalid_recovery_request", "Review the current recovery preview and confirm the selected action.")
                if payload["confirm"] is not True:
                    raise OperationError("confirmation_required", "Check the recovery confirmation after reviewing the effects.")
                snapshot = self.server.operations.start_recovery(
                    payload["operation_id"], payload["root"], payload["transaction_id"], payload["action"], payload["preview_digest"]
                )
        except OperationError as exc:
            self._send_json(exc.status, {"error": exc.code, "message": str(exc)})
            return
        self._send_json(202, snapshot)

    def _method_not_allowed(self) -> None:
        if self._valid_host():
            self._send_json(405, {"error": "method_not_allowed", "message": "This route does not accept that method."},
                            extra_headers={"Allow": "GET, POST"})

    do_PUT = _method_not_allowed
    do_PATCH = _method_not_allowed
    do_DELETE = _method_not_allowed
    do_OPTIONS = _method_not_allowed

    def send_error(self, code: int, message: str | None = None, explain: str | None = None) -> None:
        del explain
        self._send_json(code, {"error": "http_error", "message": message or "The request could not be served."})

    def log_message(self, format: str, *args: object) -> None:
        # Avoid recording local paths or request material in terminal output.
        del format, args


class _ManagerUiServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, port: int):
        self.session_token = secrets.token_urlsafe(32)
        self.operations = OperationRegistry()
        super().__init__(("127.0.0.1", port), _ManagerUiHandler)

    @property
    def origin(self) -> str:
        port = self.server_port
        suffix = "" if port == 80 else f":{port}"
        return f"http://127.0.0.1{suffix}"


def create_ui_server(port: int = 0) -> _ManagerUiServer:
    """Create a loopback-only HTTP server without starting a background service."""
    if isinstance(port, bool) or not isinstance(port, int) or not 0 <= port <= 65535:
        raise ValueError("UI port must be an integer from 0 to 65535")
    return _ManagerUiServer(port)


def _launch_url(server: _ManagerUiServer) -> str:
    return f"{server.origin}/#session={server.session_token}"


def run_ui(*, port: int = 0, open_browser: bool = True) -> int:
    """Serve the local read-only Manager UI in the foreground until stopped."""
    server = create_ui_server(port)
    url = _launch_url(server)
    print(f"VESTIGIA Manager UI is available at {server.origin}")
    try:
        if open_browser:
            try:
                opened = webbrowser.open(url, new=1)
            except (OSError, webbrowser.Error):
                opened = False
            if not opened:
                print(f"Open this local URL in your browser: {url}")
        else:
            print(f"Open this local URL in your browser: {url}")
        print("This process stays in the foreground. Press Ctrl+C to stop it.")
        try:
            server.serve_forever(poll_interval=0.25)
        except KeyboardInterrupt:
            print("Stopping VESTIGIA Manager UI.")
            return 130
        return 0
    finally:
        server.server_close()
