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
from .lanternslide import LanternslideError, LanternslideService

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
def serve_dashboard(
    metrics: DashboardMetrics,
    port: int,
    gallery: LanternslideService | None = None,
) -> Iterator[str]:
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
                             "img-src 'self' blob:; connect-src 'self'; frame-ancestors 'none'; "
                             "base-uri 'none'; form-action 'none'")
            self.end_headers()
            self.wfile.write(body)

        def authorized(self) -> bool:
            auth = self.headers.get("Authorization", "").encode("latin-1")
            return hmac.compare_digest(auth, f"Bearer {token}".encode("ascii"))

        def gallery_unavailable(self) -> None:
            self.send(
                503,
                "application/json; charset=utf-8",
                b'{"error":"gallery_unavailable"}',
            )

        def do_GET(self) -> None:
            authority = f"127.0.0.1:{self.server.server_port}"
            origin = self.headers.get("Origin")
            if self.headers.get_all("Host") != [authority] or origin not in (None, f"http://{authority}"):
                self.send(403, "text/plain", b"Forbidden")
                return
            if self.path == "/api/metrics":
                if not self.authorized():
                    self.send(401, "text/plain", b"Open the dashboard URL from the server console.")
                    return
                self.send(200, "application/json", json.dumps(metrics.snapshot()).encode("utf-8"))
                return
            if self.path == "/api/gallery/surprise":
                if not self.authorized():
                    self.send(401, "text/plain", b"Open the dashboard URL from the server console.")
                    return
                if gallery is None:
                    self.gallery_unavailable()
                    return
                try:
                    deal = gallery.deal(1, secrets.token_urlsafe(24), unique_only=True)
                    image_id = deal["image_ids"][0]
                except (LanternslideError, IndexError, KeyError, TypeError):
                    self.gallery_unavailable()
                    return
                body = json.dumps(
                    {"image_id": image_id}, separators=(",", ":")
                ).encode("utf-8")
                self.send(200, "application/json; charset=utf-8", body)
                return
            image_prefix = "/api/gallery/image/"
            if self.path.startswith(image_prefix):
                if not self.authorized():
                    self.send(401, "text/plain", b"Open the dashboard URL from the server console.")
                    return
                image_id = self.path[len(image_prefix):]
                if gallery is None:
                    self.gallery_unavailable()
                    return
                if len(image_id) != 64 or any(
                    character not in "0123456789abcdef" for character in image_id
                ):
                    self.send(400, "text/plain", b"Invalid Lanternslide image ID.")
                    return
                try:
                    image = gallery.image(image_id)
                except (LanternslideError, KeyError, TypeError, ValueError):
                    self.send(404, "text/plain", b"Lanternslide image unavailable.")
                    return
                mime_type = image.get("mime_type")
                data = image.get("data")
                if (
                    not isinstance(mime_type, str)
                    or mime_type not in {"image/png", "image/jpeg", "image/gif", "image/webp"}
                    or not isinstance(data, bytes)
                ):
                    self.send(404, "text/plain", b"Lanternslide image unavailable.")
                    return
                self.send(200, mime_type, data)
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
