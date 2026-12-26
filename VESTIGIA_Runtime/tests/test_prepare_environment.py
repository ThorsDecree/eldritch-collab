from __future__ import annotations

import tempfile
import unittest
import importlib.util
from pathlib import Path

_TOOL = Path(__file__).with_name("prepare_environment.py")
if not _TOOL.is_file():
    _TOOL = Path(__file__).parents[1] / "tools" / "prepare_environment.py"
_SPEC = importlib.util.spec_from_file_location("prepare_environment", _TOOL)
assert _SPEC is not None and _SPEC.loader is not None
prepare_environment = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(prepare_environment)


class PrepareEnvironmentTests(unittest.TestCase):
    def test_runtime_install_uses_only_selected_extras_and_local_mcp_source(self) -> None:
        runtime = Path("/suite/Runtime")
        mcp = Path("/suite/MCP_Server")
        command, cwd = prepare_environment.runtime_install_command(
            Path("/suite/Runtime/.venv/bin/python"),
            runtime,
            mcp,
            discord=False,
        )

        self.assertEqual(cwd, runtime)
        self.assertIn(".[web-ui,mcp-context]", command)
        self.assertNotIn(".[web-ui,discord,mcp-context]", command)
        self.assertEqual(command[-2:], ["-e", str(mcp)])

    def test_discord_extra_is_selected_for_discord_launch(self) -> None:
        command, _ = prepare_environment.runtime_install_command(
            Path("python"), Path("Runtime"), None, discord=True
        )
        self.assertIn(".[web-ui,discord]", command)

    def test_standalone_mcp_prepares_both_local_projects_in_its_own_venv(self) -> None:
        runtime = Path("/suite/Runtime")
        mcp = Path("/suite/MCP_Server")
        command, cwd = prepare_environment.standalone_mcp_install_command(
            Path("/suite/MCP_Server/.venv/bin/python"), runtime, mcp
        )
        self.assertEqual(cwd, mcp)
        self.assertEqual(command[-4:], ["-e", str(mcp), "-e", str(runtime)])

    def test_runtime_mcp_probe_checks_keyring_and_sibling_import_origin(self) -> None:
        probe = prepare_environment._runtime_probe(
            Path("/suite/Runtime"), Path("/suite/MCP_Server"), discord=False
        )
        self.assertIn("import keyring, vestigia_mcp.cli", probe)
        self.assertIn("is_relative_to(mcp_root / 'src')", probe)

    def test_standalone_mcp_probe_checks_console_entry_point(self) -> None:
        probe = prepare_environment._mcp_probe(
            Path("/suite/Runtime"), Path("/suite/MCP_Server")
        )
        self.assertIn("vestigia-mcp.exe", probe)
        self.assertIn("assert script.is_file()", probe)

    def test_project_metadata_change_invalidates_preparation_fingerprint(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            project = root / "project"
            project.mkdir()
            metadata = project / "pyproject.toml"
            metadata.write_text("[project]\nversion='1'\n", encoding="utf-8")
            first = prepare_environment._dependency_fingerprint((project,), ("runtime",))
            metadata.write_text("[project]\nversion='2'\n", encoding="utf-8")
            second = prepare_environment._dependency_fingerprint((project,), ("runtime",))
            self.assertNotEqual(first, second)


if __name__ == "__main__":
    unittest.main()
