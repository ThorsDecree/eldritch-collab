from __future__ import annotations

import importlib
import importlib.metadata
import importlib.util
import subprocess
import sys
from pathlib import Path
from typing import Any


def _load_profile(path: Path) -> dict[str, str]:
    """Use MCP's canonical standalone-profile validator without starting the server."""
    from vestigia_mcp.config import load_deployment_env

    return load_deployment_env(path)


def _package_status(module_name: str, distribution_name: str) -> dict[str, Any]:
    try:
        spec = importlib.util.find_spec(module_name)
    except (ImportError, ModuleNotFoundError, ValueError):
        spec = None
    try:
        version = importlib.metadata.version(distribution_name)
        installed = True
    except importlib.metadata.PackageNotFoundError:
        version = None
        installed = False

    importable = False
    import_error = None
    if spec is not None:
        try:
            importlib.import_module(module_name)
            importable = True
        except Exception as exc:
            import_error = type(exc).__name__

    origin: dict[str, Any] = {"path": spec.origin} if spec and spec.origin else {}
    if spec and spec.submodule_search_locations:
        origin["paths"] = [{"path": path} for path in spec.submodule_search_locations]
    return {
        "module": module_name,
        "distribution": distribution_name,
        "installed": installed,
        "importable": importable,
        "version": version,
        "origin": origin,
        "import_error_type": import_error,
    }


def _dependency_consistency() -> dict[str, Any]:
    try:
        result = subprocess.run(
            [sys.executable, "-I", "-m", "pip", "check"],
            capture_output=True,
            text=True,
            timeout=12,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"status": "unavailable", "error_type": type(exc).__name__}
    return {"status": "ok" if result.returncode == 0 else "failed"}


def _issue(code: str, message: str, next_step: str) -> dict[str, str]:
    return {"code": code, "message": message, "next_step": next_step}


def build_mcp_preflight(config: Any) -> dict[str, Any]:
    """Inspect private MCP profile and Runtime imports without starting MCP or contacting services."""
    resident_id = str(config.get("resident.id", "")).strip()
    active_ids = config.get("room.active_resident_ids", [])
    if not isinstance(active_ids, list):
        active_ids = []
    identity_valid = bool(resident_id) and resident_id in active_ids and len(active_ids) == 1
    issues: list[dict[str, str]] = []
    if not identity_valid:
        issues.append(_issue(
            "runtime_identity_invalid",
            "The selected Home does not resolve to exactly one active resident ID.",
            "Review resident.id and room.active_resident_ids in this Home's home.yaml.",
        ))

    raw_profile = config.get("context_sources.mcp_archive.deployment_env_file", "")
    raw_profile = raw_profile.strip() if isinstance(raw_profile, str) else ""
    bells_value = config.get("context_sources.mcp_archive.mail_bells_enabled", False)
    bells_enabled = bells_value is True
    mail_bell_account = config.get("context_sources.mcp_archive.mail_bell_account", "")
    if not isinstance(bells_value, bool):
        issues.append(_issue(
            "mail_bell_setting_invalid",
            "The email-bell setting must be a boolean.",
            "Set context_sources.mcp_archive.mail_bells_enabled to true or false.",
        ))
    if bells_enabled and (
        not isinstance(mail_bell_account, str)
        or not mail_bell_account.strip()
        or mail_bell_account != mail_bell_account.strip()
        or len(mail_bell_account) > 128
        or any(ord(char) < 32 or ord(char) == 127 for char in mail_bell_account)
    ):
        issues.append(_issue(
            "mail_bell_account_invalid",
            "Email bells need one valid configured mailbox account ID.",
            "Set the Mailroom bell account to a configured account ID, or disable email bells.",
        ))

    base = {
        "schema_version": "vestigia.mcp-preflight.v0.1",
        "runtime_interpreter": {"path": str(Path(sys.executable).resolve())},
        "resident_binding": {
            "status": "valid" if identity_valid else "invalid",
            "active_resident_count": len(active_ids),
        },
        "context_source_enabled": bool(
            config.get("context_sources.mcp_archive.enabled", False)
        ),
        "mail_bells_enabled": bells_enabled,
        "issues": issues,
    }
    if not raw_profile:
        if bells_enabled:
            issues.append(_issue(
                "deployment_profile_required",
                "Email bells need a private MCP deployment profile.",
                "Set context_sources.mcp_archive.deployment_env_file to an existing absolute profile path.",
            ))
            base["status"] = "error"
        else:
            base["status"] = "error" if issues else "not_configured"
        base["deployment_profile"] = {"configured": False, "status": "missing"}
        base["packages"] = []
        base["dependency_consistency"] = {"status": "not_checked"}
        return base

    profile_path = Path(raw_profile).expanduser()
    base["deployment_profile"] = {
        "configured": True,
        "path": str(profile_path),
        "status": "pending",
    }
    if not profile_path.is_absolute():
        issues.append(_issue(
            "deployment_profile_not_absolute",
            "The MCP deployment profile path is not absolute.",
            "Use an absolute path in context_sources.mcp_archive.deployment_env_file.",
        ))
        base["deployment_profile"]["status"] = "invalid"
        base["status"] = "error"
        base["packages"] = []
        base["dependency_consistency"] = {"status": "not_checked"}
        return base
    if not profile_path.is_file():
        issues.append(_issue(
            "deployment_profile_missing",
            "The configured MCP deployment profile file does not exist or is not a file.",
            "Check the profile path and restore or create the deployment profile.",
        ))
        base["deployment_profile"]["status"] = "missing"
        base["status"] = "error"
        base["packages"] = []
        base["dependency_consistency"] = {"status": "not_checked"}
        return base

    try:
        environment = _load_profile(profile_path)
    except FileNotFoundError:
        issues.append(_issue(
            "deployment_archive_path_missing",
            "A required Archive source referenced by the MCP deployment profile does not exist.",
            "Check the live and snapshot Archive paths in the deployment profile.",
        ))
        base["deployment_profile"]["status"] = "invalid"
        base["status"] = "error"
        base["packages"] = []
        base["dependency_consistency"] = {"status": "not_checked"}
        return base
    except (OSError, UnicodeError):
        issues.append(_issue(
            "deployment_profile_unreadable",
            "The MCP deployment profile could not be read.",
            "Check file permissions and encoding; use a UTF-8 profile.",
        ))
        base["deployment_profile"]["status"] = "unreadable"
        base["status"] = "error"
        base["packages"] = []
        base["dependency_consistency"] = {"status": "not_checked"}
        return base
    except (ValueError, KeyError, TypeError):
        issues.append(_issue(
            "deployment_profile_invalid",
            "The MCP deployment profile failed required path, state-location, or deployment-ID validation.",
            "Set absolute existing Archive paths, an absolute state path outside Archive roots, and a nonblank deployment ID.",
        ))
        base["deployment_profile"]["status"] = "invalid"
        base["status"] = "error"
        base["packages"] = []
        base["dependency_consistency"] = {"status": "not_checked"}
        return base
    except ImportError:
        issues.append(_issue(
            "mcp_profile_validator_unavailable",
            "The MCP deployment profile validator is unavailable in this Runtime interpreter.",
            "Prepare this Runtime environment with its MCP context dependencies.",
        ))
        base["deployment_profile"]["status"] = "validator_unavailable"
        base["status"] = "error"
        base["packages"] = []
        base["dependency_consistency"] = {"status": "not_checked"}
        return base

    base["deployment_profile"]["status"] = "valid"
    deployment_id = environment.get("VESTIGIA_MCP_DEPLOYMENT_ID", "").strip()
    state_path = Path(environment.get("VESTIGIA_MCP_STATE_DIR", "")).resolve()
    archive_paths = [
        Path(environment["VESTIGIA_MCP_LIVE_ARCHIVE_ROOT"]).resolve(),
    ]
    snapshot_path = environment.get("VESTIGIA_MCP_SNAPSHOT_ARCHIVE_ROOT", "").strip()
    if snapshot_path:
        archive_paths.append(Path(snapshot_path).resolve())
    state_outside_archives = all(
        not state_path.is_relative_to(archive_path) for archive_path in archive_paths
    )
    base["deployment"] = {
        "id_configured": bool(deployment_id),
        "state_path": {"path": str(state_path)},
        "state_outside_archives": state_outside_archives,
        "archive_roots": [{"path": str(path)} for path in archive_paths],
    }
    if not deployment_id:
        issues.append(_issue(
            "deployment_id_missing",
            "The MCP deployment profile has no deployment ID.",
            "Set a unique nonblank VESTIGIA_MCP_DEPLOYMENT_ID in the profile.",
        ))
    if not state_outside_archives:
        issues.append(_issue(
            "state_inside_archive",
            "The MCP state directory is inside a configured Archive source.",
            "Move VESTIGIA_MCP_STATE_DIR outside all live and snapshot Archive roots.",
        ))

    transport = environment.get("VESTIGIA_MCP_TRANSPORT", "stdio").strip().lower() or "stdio"
    base["transport"] = {"configured": transport, "private_stdio_compatible": transport == "stdio"}
    if transport != "stdio":
        issues.append(_issue(
            "private_mcp_transport_mismatch",
            "The selected Runtime uses private stdio, but the deployment profile selects another transport.",
            "Use stdio for the Runtime deployment profile; configure shared HTTP separately.",
        ))
    if environment.get("VESTIGIA_MCP_HTTP_AUTH_CONFIG_FILE", "").strip():
        issues.append(_issue(
            "http_auth_on_private_stdio",
            "HTTP authentication is configured on a private stdio deployment profile.",
            "Remove the HTTP auth setting from this profile or configure a separate shared HTTP deployment.",
        ))

    mail_config = environment.get("VESTIGIA_MCP_MAIL_CONFIG_FILE", "").strip()
    mail_principal = environment.get("VESTIGIA_MCP_MAIL_PRINCIPAL_ID", "").strip()
    if bells_enabled and not mail_config:
        issues.append(_issue(
            "mail_bells_require_mailroom",
            "Email bells are enabled, but this MCP deployment has no Mailroom account configuration.",
            "Set VESTIGIA_MCP_MAIL_CONFIG_FILE in the deployment profile and enroll an account.",
        ))
    if mail_config:
        mail_config_path = Path(mail_config)
        mail_file_exists = mail_config_path.is_file()
        principal_status = (
            "missing" if not mail_principal
            else "matches" if mail_principal == resident_id
            else "mismatch"
        )
        base["mailroom"] = {
            "configured": True,
            "account_config": {"path": str(mail_config_path), "exists": mail_file_exists},
            "principal_status": principal_status,
        }
        if not mail_file_exists:
            issues.append(_issue(
                "mail_account_config_missing",
                "Mailroom is enabled but its account configuration file is missing.",
                "Check VESTIGIA_MCP_MAIL_CONFIG_FILE and provision the account configuration.",
            ))
        if principal_status == "missing":
            issues.append(_issue(
                "mail_principal_missing",
                "Mailroom is enabled without a static resident principal for private stdio.",
                "Set VESTIGIA_MCP_MAIL_PRINCIPAL_ID to the exact resident.id from this Home.",
            ))
        elif principal_status == "mismatch":
            issues.append(_issue(
                "mail_principal_mismatch",
                "The Mailroom principal does not match the selected Home's resident ID.",
                "Update the deployment profile's principal to the exact resident.id from this Home.",
            ))
    else:
        base["mailroom"] = {"configured": False, "principal_status": "not_applicable"}

    packages = [
        _package_status("mcp", "mcp"),
        _package_status("vestigia_mcp.cli", "vestigia-mcp-server"),
    ]
    if mail_config:
        packages.append(_package_status("keyring", "keyring"))
    base["packages"] = packages
    for package in packages:
        if not package["installed"] or not package["importable"]:
            issues.append(_issue(
                f"dependency_unavailable:{package['module']}",
                f"The {package['distribution']} dependency is missing or cannot be imported in this Runtime interpreter.",
                "Repair the Runtime environment using the shared environment preparation path.",
            ))

    consistency = _dependency_consistency()
    base["dependency_consistency"] = consistency
    if consistency["status"] == "failed":
        issues.append(_issue(
            "dependency_conflict",
            "The Runtime interpreter reports inconsistent installed package requirements.",
            "Run the shared environment preparation path, then repeat this preflight.",
        ))
    elif consistency["status"] == "unavailable":
        issues.append(_issue(
            "dependency_check_unavailable",
            "Package consistency could not be checked in the Runtime interpreter.",
            "Confirm that this interpreter has pip, then repeat preflight.",
        ))

    base["status"] = "error" if issues else "ok"
    return base


def format_mcp_preflight_text(report: dict[str, Any]) -> str:
    lines = [f"VESTIGIA MCP preflight: {str(report.get('status', 'unknown')).upper()}"]
    profile = report.get("deployment_profile", {})
    if profile.get("configured"):
        lines.append(f"Deployment profile: {profile.get('status', 'unknown')}")
    else:
        lines.append("Deployment profile: not configured")
    resident = report.get("resident_binding", {})
    lines.append(f"Resident binding: {resident.get('status', 'unknown')}")
    transport = report.get("transport")
    if isinstance(transport, dict):
        lines.append(f"Transport: {transport.get('configured', 'unknown')}")
    mailroom = report.get("mailroom")
    if isinstance(mailroom, dict) and mailroom.get("configured"):
        lines.append(f"Mailroom principal: {mailroom.get('principal_status', 'unknown')}")
    for issue in report.get("issues", []):
        lines.append(f"- {issue['message']}")
        lines.append(f"  Next: {issue['next_step']}")
    if report.get("status") == "not_configured":
        lines.append("No private MCP deployment is configured for this Home.")
    return "\n".join(lines)
