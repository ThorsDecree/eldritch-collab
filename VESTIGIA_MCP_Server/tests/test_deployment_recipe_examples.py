from pathlib import Path

from vestigia_mcp.config import load_deployment_env


def test_mcp_deployment_recipe_loads_with_mcp_profile_loader(tmp_path):
    repository = Path(__file__).resolve().parents[2]
    recipe = repository / "docs" / "operation-welcome-home" / "recipes" / "mcp-private-deployment.env.example"
    archive = tmp_path / "Archive"
    archive.mkdir()
    state = tmp_path / "mcp-state"

    values = recipe.read_text(encoding="utf-8")
    values = values.replace(r"C:\path\to\VESTIGIA", str(archive))
    values = values.replace(r"C:\path\to\mcp-state", str(state))
    profile = tmp_path / "mcp-deployment.env"
    profile.write_text(values, encoding="utf-8")

    environment = load_deployment_env(profile)

    assert Path(environment["VESTIGIA_MCP_LIVE_ARCHIVE_ROOT"]).resolve() == archive.resolve()
    assert Path(environment["VESTIGIA_MCP_STATE_DIR"]).resolve() == state.resolve()
    assert not Path(environment["VESTIGIA_MCP_STATE_DIR"]).resolve().is_relative_to(archive.resolve())
    assert environment["VESTIGIA_MCP_DEPLOYMENT_ID"] == "resident-desktop"
    assert environment["VESTIGIA_MCP_GAMETABLE_ENABLED"] == "0"
