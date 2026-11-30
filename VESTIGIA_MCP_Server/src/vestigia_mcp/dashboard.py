"""Optional loopback-only HTTP sidecar for MCP operator metrics."""
from __future__ import annotations

import hmac
import json
import secrets
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
from threading import Thread

from .dashboard_metrics import DashboardMetrics

_ASSETS = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/dashboard.css": ("dashboard.css", "text/css; charset=utf-8"),
    "/dashboard.js": ("dashboard.js", "text/javascript; charset=utf-8"),
    "/vesti.png": ("vesti.png", "image/png"),
    "/chloe.png": ("chloe.png", "image/png"),
    "/liora.png": ("liora.png", "image/png"),
}


class _DashboardServer(ThreadingHTTPServer):
    def get_request(self):
        connection, address = super().get_request()
        connection.settimeout(5)
        return connection, address


@contextmanager
def serve_dashboard(metrics: DashboardMetrics, port: int) -> Iterator[str]:
    token = secrets.token_urlsafe(32)
    static = files("vestigia_mcp").joinpath("dashboard_assets")

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            return

        def send(self, code: int, media_type: str, body: bytes) -> None:
            self.send_response(code)
            self.send_header("Content-Type", media_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy",
                             "default-src 'none'; script-src 'self'; style-src 'self'; "
                             "img-src 'self'; connect-src 'self'; frame-ancestors 'none'; "
                             "base-uri 'none'; form-action 'none'")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            authority = f"127.0.0.1:{self.server.server_port}"
            origin = self.headers.get("Origin")
            if self.headers.get_all("Host") != [authority] or origin not in (None, f"http://{authority}"):
                self.send(403, "text/plain", b"Forbidden")
                return
            if self.path == "/api/metrics":
                auth = self.headers.get("Authorization", "").encode("latin-1")
                if not hmac.compare_digest(auth, f"Bearer {token}".encode("ascii")):
                    self.send(401, "text/plain", b"Open the dashboard URL from the server console.")
                    return
                self.send(200, "application/json", json.dumps(metrics.snapshot()).encode("utf-8"))
                return
            if self.path in _ASSETS:
                name, media_type = _ASSETS[self.path]
                self.send(200, media_type, static.joinpath(name).read_bytes())
                return
            self.send(404, "text/plain", b"Not found")

    with _DashboardServer(("127.0.0.1", port), Handler) as server:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/#{token}"
        finally:
            server.shutdown()
            thread.join()
