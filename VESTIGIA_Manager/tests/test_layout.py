from __future__ import annotations

import pytest

from vestigia_manager.layout import LayoutError, ManagedLayout


def test_standard_layout_is_descriptive_and_does_not_create_root(tmp_path) -> None:
    root = tmp_path / "new-install"
    layout = ManagedLayout(root)

    planned = layout.planned_paths()

    assert layout.root == root.resolve()
    assert not root.exists()
    assert ("directory", "Runtime", root / "Runtime") in planned
    assert ("directory", "MCP_Server", root / "MCP_Server") in planned
    assert ("file", "Config/installation.json", root / "Config" / "installation.json") in planned
    assert ("file", "Start VESTIGIA.cmd", root / "Start VESTIGIA.cmd") in planned


def test_managed_path_resolves_beneath_selected_root(tmp_path) -> None:
    layout = ManagedLayout(tmp_path / "install")

    assert layout.resolve_managed("Config/deployments/private.env") == (
        tmp_path / "install" / "Config" / "deployments" / "private.env"
    ).resolve()

@pytest.mark.parametrize(
    "path",
    [
        "",
        "../outside",
        "Runtime/../../outside",
        "/outside",
        "C:/outside",
        r"C:\outside",
        "Config//private.env",
        "Config/./private.env",
        "Config/../private.env",
        r"Config\private.env",
        "Config/secret:stream",
    ],
)
def test_managed_path_rejects_noncanonical_or_escaping_values(tmp_path, path: str) -> None:
    with pytest.raises(LayoutError):
        ManagedLayout(tmp_path / "install").resolve_managed(path)


def test_managed_path_rejects_existing_symlink_escape(tmp_path) -> None:
    root = tmp_path / "install"
    outside = tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    link = root / "redirect"
    try:
        link.symlink_to(outside, target_is_directory=True)
    except OSError as exc:
        pytest.skip(f"symlinks are unavailable on this runner: {exc}")

    with pytest.raises(LayoutError, match="outside"):
        ManagedLayout(root).resolve_managed("redirect/secret.txt")


def test_windows_drive_path_is_checked_independent_of_host_platform(tmp_path) -> None:
    layout = ManagedLayout(tmp_path / "install")
    with pytest.raises(LayoutError):
        layout.resolve_managed("D:/resident/Home")
