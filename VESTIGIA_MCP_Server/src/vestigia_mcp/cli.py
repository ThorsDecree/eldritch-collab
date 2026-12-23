from __future__ import annotations

import argparse
import ipaddress
import logging
import os
import sys
from pathlib import Path

from .config import Settings, load_deployment_env
from .porchlight_bridge import PairingTokenStore, create_porchlight_bridge


def validate_mail_principal(environment: dict[str, str], expected: str | None) -> None:
    """Check the static MCP principal against Runtime's trusted resident binding."""
    if not environment.get("VESTIGIA_MCP_MAIL_CONFIG_FILE", "").strip():
        return
    if environment.get("VESTIGIA_MCP_HTTP_AUTH_CONFIG_FILE", "").strip():
        # Shared HTTP resolves the resident from each verified OAuth request.
        return
    configured = environment.get("VESTIGIA_MCP_MAIL_PRINCIPAL_ID", "").strip()
    if not configured:
        raise ValueError("Mail-enabled deployment is missing VESTIGIA_MCP_MAIL_PRINCIPAL_ID")
    if expected is not None and configured != expected:
        raise ValueError("Mail principal does not match the Runtime resident bound to this deployment")


def main() -> None:
    """Run MCP over stdio by default or authenticated Streamable HTTP when enabled."""

    if len(sys.argv) > 1 and sys.argv[1] == "mail":
        from .mail.admin import main as mail_admin_main

        mail_admin_main(sys.argv[2:])
        return

    parser = argparse.ArgumentParser(description="Run the VESTIGIA MCP server")
    parser.add_argument("--deployment-env", type=Path, help="Read MCP settings from this deployment file")
    parser.add_argument("--expected-mail-principal-id", help="Verify the mail principal against its Runtime resident")
    parser.add_argument("--transport", choices=("stdio", "streamable-http"), help="MCP transport; HTTP requires OAuth configuration")
    parser.add_argument("--host", help="HTTP listener host; remote-facing deployments should use a local TLS proxy")
    parser.add_argument("--port", type=int, help="Streamable HTTP listener port")
    parser.add_argument("--dashboard-port", help="Enable the localhost metrics dashboard (0 chooses a port)")
    arguments = parser.parse_args()
    if arguments.expected_mail_principal_id is not None and arguments.deployment_env is None:
        parser.error("--expected-mail-principal-id requires --deployment-env")
    if arguments.deployment_env is not None:
        environment = load_deployment_env(arguments.deployment_env)
        try:
            validate_mail_principal(environment, arguments.expected_mail_principal_id)
        except ValueError as exc:
            parser.error(str(exc))
        for key in list(os.environ):
            if key.startswith("VESTIGIA_MCP_"):
                del os.environ[key]
        os.environ.update(environment)
    transport = arguments.transport or os.getenv("VESTIGIA_MCP_TRANSPORT", "stdio").strip() or "stdio"
    if transport not in {"stdio", "streamable-http"}:
        parser.error("VESTIGIA_MCP_TRANSPORT must be stdio or streamable-http")
    host = arguments.host or os.getenv("VESTIGIA_MCP_HTTP_HOST", "127.0.0.1").strip() or "127.0.0.1"
    http_port_raw = arguments.port if arguments.port is not None else (os.getenv("VESTIGIA_MCP_HTTP_PORT", "8000").strip() or "8000")
    auth_config_path = os.getenv("VESTIGIA_MCP_HTTP_AUTH_CONFIG_FILE", "").strip()
    if transport == "streamable-http" and not auth_config_path:
        parser.error("streamable-http requires VESTIGIA_MCP_HTTP_AUTH_CONFIG_FILE")
    if transport == "stdio" and auth_config_path:
        parser.error("VESTIGIA_MCP_HTTP_AUTH_CONFIG_FILE requires the streamable-http transport")
    if transport == "streamable-http":
        try:
            ip = ipaddress.ip_address(host)
            is_loopback = ip.is_loopback
        except ValueError:
            is_loopback = host.lower() == "localhost"
        if not is_loopback:
            parser.error("Streamable HTTP must bind to loopback and use a trusted TLS reverse proxy for remote access")
        try:
            http_port = int(http_port_raw)
        except (TypeError, ValueError):
            parser.error("HTTP port must be an integer from 1 to 65535")
        if not 1 <= http_port <= 65535:
            parser.error("HTTP port must be an integer from 1 to 65535")
    port_setting = arguments.dashboard_port
    if port_setting is None:
        port_setting = os.getenv("VESTIGIA_MCP_DASHBOARD_PORT", "").strip() or None
    if port_setting is not None:
        try:
            dashboard_port = int(port_setting)
        except ValueError:
            parser.error("dashboard port must be an integer from 0 to 65535")
        if not 0 <= dashboard_port <= 65535:
            parser.error("dashboard port must be an integer from 0 to 65535")
    logging.basicConfig(level=logging.INFO)
    # The stdio server is constructed at import time. Apply the selected settings first.
    from .server import mcp, process_metrics

    def run_mcp() -> None:
        if transport == "stdio":
            mcp.run()
            return
        from .http_auth import load_http_auth_config

        auth_config = load_http_auth_config(Path(auth_config_path))
        mcp.run(
            transport="streamable-http",
            host=host,
            port=http_port,
            transport_security=auth_config.transport_security(),
        )

    if port_setting is None:
        run_mcp()
        return

    from .dashboard import serve_dashboard
    if not hasattr(mcp, "middleware"):
        parser.error("the dashboard requires an MCP SDK with server middleware (tested with 2.3)")
    observe = process_metrics.observe
    already_observing = observe in mcp.middleware
    with serve_dashboard(
        process_metrics,
        dashboard_port,
        gallery=getattr(mcp, "dashboard_gallery", None),
    ) as url:
        if not already_observing:
            mcp.middleware.append(observe)
        try:
            print(f"VESTIGIA MCP dashboard: {url}", file=sys.stderr, flush=True)
            run_mcp()
        finally:
            if not already_observing:
                mcp.middleware.remove(observe)


def porchlight_bridge_main() -> None:
    """Run the authenticated local Porchlight loopback bridge."""
    logging.basicConfig(level=logging.INFO)
    server = create_porchlight_bridge(Settings.from_env())
    try:
        print(
            f"Porchlight bridge listening at http://{server.server_address[0]}:{server.server_address[1]}",
            flush=True,
        )
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


def porchlight_pair_main() -> None:
    """Print the local token used to pair the Porchlight extension."""
    settings = Settings.from_env()
    token = PairingTokenStore(
        settings.porchlight_bridge_token_path or settings.state_dir / "porchlight-token"
    )
    print(token.read())


if __name__ == "__main__":
    main()


