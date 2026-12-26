from pathlib import Path

from vestigia.config import load_config


def test_runtime_private_mcp_recipe_loads_with_runtime_config(tmp_path, monkeypatch):
    repository = Path(__file__).resolve().parents[2]
    recipe = repository / "docs" / "operation-welcome-home" / "recipes" / "runtime-private-mcp.env.example"
    archive = tmp_path / "Archive"
    archive.mkdir()
    snapshot = tmp_path / "Anima.zip"
    snapshot.write_bytes(b"synthetic snapshot placeholder")
    profile = tmp_path / "mcp-deployment.env"

    values = recipe.read_text(encoding="utf-8")
    values = values.replace(r"C:\path\to\VESTIGIA", str(archive))
    values = values.replace(r"C:\path\to\Anima.zip", str(snapshot))
    values = values.replace(r"C:\path\to\mcp-deployment.env", str(profile))
    env_file = tmp_path / "runtime.env"
    env_file.write_text(values, encoding="utf-8")

    home = tmp_path / "home"
    home.mkdir()
    (home / "home.yaml").write_text(
        "resident:\n  id: sample-resident\nroom:\n  active_resident_ids:\n    - sample-resident\n",
        encoding="utf-8",
    )
    for key in (
        "VESTIGIA_CONTEXT_MCP_ENABLED",
        "VESTIGIA_CONTEXT_MCP_LIVE_ARCHIVE_ROOT",
        "VESTIGIA_CONTEXT_MCP_SNAPSHOT_ARCHIVE_ROOT",
        "VESTIGIA_CONTEXT_MCP_RESIDENT_KEY",
        "VESTIGIA_CONTEXT_MCP_DEPLOYMENT_ENV_FILE",
    ):
        monkeypatch.delenv(key, raising=False)

    config = load_config(home, env_file=env_file)
    mcp = config.data["context_sources"]["mcp_archive"]

    assert mcp["enabled"] is True
    assert mcp["live_archive_root"] == str(archive)
    assert mcp["snapshot_archive_root"] == str(snapshot)
    assert mcp["resident_key"] == "resident-archive-prefix"
    assert mcp["deployment_env_file"] == str(profile)
