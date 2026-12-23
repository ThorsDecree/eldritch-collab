from __future__ import annotations

import argparse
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
    configured = environment.get("VESTIGIA_MCP_MAIL_PRINCIPAL_ID", "").strip()
    if not configured:
        raise ValueError("Mail-enabled deployment is missing VESTIGIA_MCP_MAIL_PRINCIPAL_ID")
    if expected is not None and configured != expected:
        raise ValueError("Mail principal does not match the Runtime resident bound to this deployment")


def main() -> None:
    """Run the local stdio MCP server.

    Network transports are intentionally deferred until authentication, host/origin
    restrictions, and deployment-scoped grants are implemented and tested.
    """

    parser = argparse.ArgumentParser(description="Run the VESTIGIA MCP stdio server")
    parser.add_argument("--deployment-env", type=Path, help="Read MCP settings from this deployment file")
    parser.add_argument("--expected-mail-principal-id", help="Verify the mail principal against its Runtime resident")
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

    if port_setting is None:
        mcp.run()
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
            mcp.run()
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

