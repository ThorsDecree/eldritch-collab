import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import updater


class UpdateTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "installation"
        self.root.mkdir()
        self.project = b'[project]\nname="fixture"\ndependencies=[]\n'

    def write(self, rel, content):
        p = self.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(content)
        return p

    def test_three_way_update_preserves_untracked_and_user_data(self):
        self.write("src/app.py", b"old\n")
        self.write("src/custom.py", b"mine\n")
        self.write("homes/resident/private.txt", b"private\n")
        self.write(".env", b"secret\n")
        base = {"src/app.py": b"old\n", "pyproject.toml": self.project}
        target = {"src/app.py": b"new\n", "src/new.py": b"added\n",
                  "pyproject.toml": self.project}
        plan = updater.build_plan(self.root, base, target)
        backup = updater.apply_plan(self.root, plan, Path(self.temp.name) / "backup")
        self.assertEqual((self.root / "src/app.py").read_bytes(), b"new\n")
        self.assertEqual((self.root / "src/new.py").read_bytes(), b"added\n")
        self.assertEqual((backup / "files/src/app.py").read_bytes(), b"old\n")
        self.assertEqual((self.root / "src/custom.py").read_bytes(), b"mine\n")
        self.assertEqual((self.root / ".env").read_bytes(), b"secret\n")
        self.assertEqual((self.root / "homes/resident/private.txt").read_bytes(), b"private\n")
        self.assertEqual(json.loads((backup / "manifest.json").read_text())["status"], "applied")

    def test_force_plan_replaces_managed_edits_and_preserves_local_files(self):
        managed = self.write("src/app.py", b"local edit\n")
        custom = self.write("src/custom.py", b"keep me\n")
        self.write("pyproject.toml", self.project)
        target = {"src/app.py": b"upstream\n", "pyproject.toml": self.project}

        plan = updater.build_force_plan(self.root, target)
        backup = updater.apply_plan(self.root, plan, Path(self.temp.name) / "force-backup")

        self.assertEqual(managed.read_bytes(), b"upstream\n")
        self.assertEqual(custom.read_bytes(), b"keep me\n")
        self.assertEqual((backup / "files/src/app.py").read_bytes(), b"local edit\n")

    def test_force_plan_stops_for_dependency_changes(self):
        self.write("src/app.py", b"local edit\n")
        self.write("pyproject.toml", self.project)
        changed_project = b'[project]\nname="fixture"\ndependencies=["new-package"]\n'
        with self.assertRaisesRegex(updater.UpdateError, "Force update blocked"):
            updater.build_force_plan(
                self.root, {"src/app.py": b"upstream\n", "pyproject.toml": changed_project})

    def test_modified_file_aborts_entire_plan(self):
        self.write("src/a.py", b"user edit")
        base = {"src/a.py": b"old", "pyproject.toml": self.project}
        target = {"src/a.py": b"new", "pyproject.toml": self.project}
        with self.assertRaisesRegex(updater.UpdateError, "Locally changed"):
            updater.build_plan(self.root, base, target)
        self.assertEqual((self.root / "src/a.py").read_bytes(), b"user edit")

    def test_new_upstream_file_does_not_replace_local_collision(self):
        self.write("src/new.py", b"custom")
        with self.assertRaisesRegex(updater.UpdateError, "colliding"):
            updater.build_plan(self.root, {"pyproject.toml": self.project},
                               {"src/new.py": b"upstream", "pyproject.toml": self.project})

    def test_dependency_changes_stop_before_code_write(self):
        new_project = b'[project]\nname="fixture"\ndependencies=["new-package"]\n'
        with self.assertRaisesRegex(updater.UpdateError, "dependencies changed"):
            updater.build_plan(self.root, {"pyproject.toml": self.project},
                               {"pyproject.toml": new_project})

    def test_user_edit_after_preview_is_not_overwritten(self):
        file = self.write("src/a.py", b"old")
        plan = updater.build_plan(self.root, {"src/a.py": b"old"},
                                  {"src/a.py": b"new"})
        file.write_bytes(b"user edit")
        with self.assertRaisesRegex(updater.UpdateError, "after the preview"):
            updater.apply_plan(self.root, plan, Path(self.temp.name) / "backup")
        self.assertEqual(file.read_bytes(), b"user edit")

    def test_failure_rolls_back_and_leaves_recovery_manifest(self):
        a, b = self.write("src/a.py", b"old-a"), self.write("src/b.py", b"old-b")
        plan = updater.build_plan(self.root, {"src/a.py": b"old-a", "src/b.py": b"old-b"},
                                  {"src/a.py": b"new-a", "src/b.py": b"new-b"})
        original = updater.replace_file
        def inject(path, data):
            if path.name == "b.py":
                raise PermissionError("simulated")
            return original(path, data)
        backup = Path(self.temp.name) / "backup"
        with patch.object(updater, "replace_file", side_effect=inject):
            with self.assertRaisesRegex(updater.UpdateError, "rolled back"):
                updater.apply_plan(self.root, plan, backup)
        self.assertEqual(a.read_bytes(), b"old-a")
        self.assertEqual(b.read_bytes(), b"old-b")
        self.assertEqual(json.loads((backup / "manifest.json").read_text())["status"], "rolled_back")

    def test_tracked_deletion_is_backed_up(self):
        path = self.write("src/retired.py", b"old")
        plan = updater.build_plan(self.root, {"src/retired.py": b"old"}, {})
        backup = updater.apply_plan(self.root, plan, Path(self.temp.name) / "backup")
        self.assertFalse(path.exists())
        self.assertEqual((backup / "files/src/retired.py").read_bytes(), b"old")

    def test_path_guard_and_line_endings(self):
        self.assertTrue(updater.same(b"hello\r\n", b"hello\n"))
        self.assertFalse(updater.same(b"binary\x00\r\n", b"binary\x00\n"))
        with self.assertRaises(updater.UpdateError):
            updater.selected("../outside", "VESTIGIA_Runtime")
        self.assertFalse(updater.selected("homes/vex/home.yaml", "VESTIGIA_Runtime"))
        self.assertFalse(updater.selected(".env", "VESTIGIA_Runtime"))

    def test_git_history_finds_real_baseline_and_preserves_extra_module(self):
        repo = Path(self.temp.name) / "repo"
        repo.mkdir()
        def git(*args):
            subprocess.run(["git", "-C", str(repo), *args], check=True,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        git("init", "-q")
        git("config", "user.email", "test@example.invalid")
        git("config", "user.name", "Test")
        folder = repo / "VESTIGIA_Runtime/src/vestigia"
        folder.mkdir(parents=True)
        (folder / "app.py").write_bytes(b"old\n")
        git("add", ".")
        git("commit", "-qm", "old")
        old = updater.git(repo, "rev-parse", "HEAD").decode().strip()
        (folder / "app.py").write_bytes(b"new\n")
        git("add", ".")
        git("commit", "-qm", "new")
        new = updater.git(repo, "rev-parse", "HEAD").decode().strip()
        self.write("src/vestigia/app.py", b"old\n")
        self.write("src/vestigia/user_extra.py", b"custom\n")
        self.assertEqual(updater.find_base(repo, new, "VESTIGIA_Runtime", self.root), old)
        plan = updater.build_plan(self.root, updater.contents(repo, old, "VESTIGIA_Runtime"),
                                  updater.contents(repo, new, "VESTIGIA_Runtime"))
        updater.apply_plan(self.root, plan, Path(self.temp.name) / "backup")
        self.assertTrue(updater.same((self.root / "src/vestigia/app.py").read_bytes(), b"new\n"))
        self.assertEqual((self.root / "src/vestigia/user_extra.py").read_bytes(), b"custom\n")

    def test_complete_update_and_start_with_local_repository(self):
        workspace = Path(self.temp.name)
        repo = workspace / "remote"
        repo.mkdir()
        def git(*args):
            subprocess.run(["git", "-C", str(repo), *args], check=True,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        git("init", "-q", "-b", "main")
        git("config", "user.email", "test@example.invalid")
        git("config", "user.name", "Test")
        source = repo / "VESTIGIA_Runtime/src/vestigia/app.py"
        source.parent.mkdir(parents=True)
        source.write_bytes(b"old\n")
        project = repo / "VESTIGIA_Runtime/pyproject.toml"
        project.write_bytes(self.project)
        git("add", ".")
        git("commit", "-qm", "baseline")
        self.write("src/vestigia/app.py", b"old\n")
        self.write("pyproject.toml", self.project)
        self.write(".env", b"secret")
        source.write_bytes(b"new\n")
        git("add", ".")
        git("commit", "-qm", "update")
        launcher = workspace / "fake-launcher.bat"
        launcher.write_text("@echo off\n")
        cfg = {"repository": str(repo), "branch": "main",
               "instances": [{"id": "fixture", "label": "Fixture",
                              "root": str(self.root), "component": "VESTIGIA_Runtime",
                              "launch_group": "fixture"}],
               "launchers": [{"group": "fixture", "label": "Fixture", "path": str(launcher)}]}
        config = workspace / "instances.json"
        config.write_text(json.dumps(cfg), encoding="utf-8")
        with patch.object(updater, "HERE", workspace), patch.object(updater, "CONFIG", config), \
             patch.object(updater, "running_roots", return_value=set()), \
             patch.object(updater, "check_import"), \
             patch.object(updater.os, "startfile", create=True) as start, \
             patch("builtins.input", return_value="UPDATE"), \
             patch.object(sys, "argv", ["updater.py"]):
            self.assertEqual(updater.main(), 0)
        self.assertTrue(updater.same((self.root / "src/vestigia/app.py").read_bytes(), b"new\n"))
        self.assertEqual((self.root / ".env").read_bytes(), b"secret")
        start.assert_called_once_with(str(launcher))
        self.assertEqual(len(list((workspace / "backups").rglob("manifest.json"))), 1)

    @unittest.skipUnless(__import__("os").name == "nt", "Windows file locking")
    def test_second_updater_cannot_enter_while_first_holds_lock(self):
        other = ("import pathlib,updater; "
                 f"updater.HERE=pathlib.Path({self.temp.name!r}); "
                 "ctx=updater.exclusive_run(); ctx.__enter__()")
        with patch.object(updater, "HERE", Path(self.temp.name)):
            with updater.exclusive_run():
                result = subprocess.run([sys.executable, "-c", other], capture_output=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(b"Another updater is already running", result.stderr)


if __name__ == "__main__":
    unittest.main()
