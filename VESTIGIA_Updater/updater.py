"""Update selected archive installations from upstream, then start their launchers."""
from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import tomllib

HERE = Path(__file__).resolve().parent
CONFIG = HERE / "instances.json"
SOURCE_DIRS = {"src", "docs", "schemas", "examples", "tests", "CHANGELOG.d",
               "benchmarks", "porchlight_extension"}
SOURCE_PREFIXES = {"experiments/voice_transport"}
BOOTSTRAP_PREFIXES = {"experiments/voice_transport"}
SOURCE_FILES = {"pyproject.toml", "requirements.txt", "requirements-discord.txt",
                "uv.lock", "dev_server.py", "README.md", "CHANGELOG.md",
                "ARCHITECTURE.md", "ELI5_SETUP.md", "LICENSE",
                "mounts.example.json", "runtimes.example.json"}
COMPONENTS = {"VESTIGIA_Runtime", "VESTIGIA_MCP_Server"}
REPARSE = 0x400


class UpdateError(Exception):
    pass


@contextlib.contextmanager
def exclusive_run():
    """A second click must never race a running update."""
    lock_path = HERE / "updater.lock"
    with lock_path.open("a+b") as lock:
        lock.seek(0, os.SEEK_END)
        if lock.tell() == 0:
            lock.write(b"0")
            lock.flush()
        lock.seek(0)
        if os.name == "nt":
            import msvcrt
            try:
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                raise UpdateError("Another updater is already running") from exc
            try:
                yield
            finally:
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            yield


def run(args, *, cwd=None, input_data=None, timeout=180):
    env = os.environ.copy()
    env["GIT_TERMINAL_PROMPT"] = "0"
    try:
        result = subprocess.run(args, cwd=cwd, input=input_data, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, env=env, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise UpdateError(f"Could not run {args[0]}: {type(exc).__name__}") from exc
    if result.returncode:
        # Do not print command lines or Git output: either can contain credentials.
        raise UpdateError(f"{Path(args[0]).name} failed (exit {result.returncode})")
    return result.stdout


def git(repo, *args):
    return run(["git", "-c", "safe.directory=" + str(repo).replace("\\", "/"),
                "-C", str(repo), *args])


def selected(path, component):
    parts = PurePosixPath(path).parts
    if not parts or any(x in ("", ".", "..") or ":" in x for x in parts):
        raise UpdateError(f"Unsafe upstream path: {path!r}")
    normalized = PurePosixPath(path).as_posix()
    component_prefixes = SOURCE_PREFIXES if component == "VESTIGIA_Runtime" else set()
    return (
        parts[0] in SOURCE_DIRS
        or (len(parts) == 1 and parts[0] in SOURCE_FILES)
        or any(
            normalized == prefix or normalized.startswith(prefix + "/")
            for prefix in component_prefixes
        )
    )


def no_links(root, rel=""):
    """Reject links/junctions rather than following them into another tree."""
    root = Path(root).absolute()
    current = Path(root.anchor)
    parts = root.parts[1:] + PurePosixPath(rel).parts
    for name in parts:
        current /= name
        if current.is_symlink():
            raise UpdateError(f"Link encountered: {current}")
        try:
            info = current.lstat()
        except FileNotFoundError:
            continue
        if getattr(info, "st_file_attributes", 0) & REPARSE:
            raise UpdateError(f"Reparse point encountered: {current}")


def local_bytes(root, rel):
    no_links(root, rel)
    path = Path(root) / Path(*PurePosixPath(rel).parts)
    if not path.exists():
        return None
    if not path.is_file():
        raise UpdateError(f"Expected a file: {path}")
    return path.read_bytes()


def normalized(data):
    if data is None or b"\0" in data:
        return data
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return data
    return data.replace(b"\r\n", b"\n")


def same(a, b):
    return normalized(a) == normalized(b)


def blob_id(data):
    content = normalized(data)
    return hashlib.sha1(b"blob " + str(len(content)).encode() + b"\0" + content).hexdigest()


def tree(repo, rev, component, subpath=""):
    spec = component + ("/" + subpath if subpath else "")
    raw = git(repo, "ls-tree", "-r", "-z", "--full-tree", rev, "--", spec)
    result = {}
    for item in raw.split(b"\0"):
        if not item:
            continue
        meta, raw_name = item.split(b"\t", 1)
        mode, kind, sha = meta.decode("ascii").split()
        name = raw_name.decode("utf-8")
        if not name.startswith(component + "/"):
            continue
        rel = name[len(component) + 1:]
        if not selected(rel, component):
            continue
        if mode not in {"100644", "100755"} or kind != "blob":
            raise UpdateError(f"Unsupported upstream file type: {rel}")
        result[rel] = sha
    return result


def generated_build_file(rel):
    parts = PurePosixPath(rel).parts
    return ("__pycache__" in parts or
            any(part.endswith((".egg-info", ".dist-info")) for part in parts) or
            rel.endswith((".pyc", ".pyo")))


def find_bases(repo, rev, component, root):
    """Find upstream baselines with matching installed src, newest first."""
    component_prefixes = SOURCE_PREFIXES if component == "VESTIGIA_Runtime" else set()
    managed_roots = sorted(SOURCE_DIRS | SOURCE_FILES | component_prefixes)
    pathspecs = [component + "/" + path for path in managed_roots]
    history = git(repo, "rev-list", "--first-parent", rev, "--", *pathspecs).decode().splitlines()
    tracked_names = git(repo, "log", "--format=", "--name-only", "--no-renames",
                        rev, "--", component + "/src").decode("utf-8").splitlines()
    historical_source = {n[len(component) + 1:] for n in tracked_names
                         if n.startswith(component + "/src/")}

    actual_source_paths = set()
    installed_source = {}
    src = Path(root) / "src"
    if not src.is_dir():
        raise UpdateError("The installation has no src directory")
    def walk_error(error):
        raise error
    for directory, dirs, files in os.walk(src, followlinks=False, onerror=walk_error):
        dirs[:] = [d for d in dirs if d != "__pycache__" and
                   not d.endswith((".egg-info", ".dist-info"))]
        for name in dirs + files:
            item = Path(directory) / name
            rel = item.relative_to(root).as_posix()
            no_links(root, rel)
            if name in files and not name.endswith((".pyc", ".pyo")):
                actual_source_paths.add(rel)
    for rel in sorted(actual_source_paths & historical_source):
        content = local_bytes(root, rel)
        if content is not None:
            installed_source[rel] = blob_id(content)

    managed_names = git(repo, "log", "--format=", "--name-only", "--no-renames",
                        rev, "--", *pathspecs).decode("utf-8").splitlines()
    historical_managed = {n[len(component) + 1:] for n in managed_names
                          if n.startswith(component + "/") and
                          selected(n[len(component) + 1:], component) and
                          not generated_build_file(n[len(component) + 1:])}
    installed_managed = {}
    for rel in sorted(historical_managed):
        content = local_bytes(root, rel)
        if content is not None:
            installed_managed[rel] = blob_id(content)

    matches = []
    closest = None
    for candidate in history:
        source_tree = tree(repo, candidate, component, "src")
        if not source_tree:
            continue
        source_paths = set(source_tree)
        installed_paths = actual_source_paths & historical_source
        differing = sorted(
            source_paths ^ installed_paths
            | {rel for rel in source_paths & installed_paths
               if installed_source.get(rel) != source_tree[rel]}
        )
        if closest is None or len(differing) < len(closest[1]):
            closest = (candidate, differing)
        if set(source_tree) != (actual_source_paths & historical_source):
            continue
        if not all(installed_source.get(rel) == sha
                   for rel, sha in source_tree.items()):
            continue

        # A target revision is a valid baseline only if the whole installed
        # managed tree already matches it. Otherwise it could hide a partial
        # install or a local edit by making old and new content appear equal.
        if candidate == rev:
            candidate_tree = tree(repo, candidate, component)
            if (set(candidate_tree) != set(installed_managed) or
                    not all(installed_managed.get(rel) == sha
                            for rel, sha in candidate_tree.items())):
                continue
        matches.append(candidate)

    if not matches:
        if closest is None:
            raise UpdateError("No upstream revision contains source files for this component")
        revision, differing = closest
        shown = ", ".join(differing[:12]) or "unknown source mismatch"
        remaining = len(differing) - min(len(differing), 12)
        suffix = f" (+{remaining} more)" if remaining else ""
        raise UpdateError(
            f"No upstream revision matches installed src; closest is {revision[:12]} "
            f"with {len(differing)} differing path(s): {shown}{suffix}; manual review needed"
        )
    for rel in sorted(actual_source_paths - historical_source):
        print(f"    Local source preserved: {rel}")
    return matches


def find_base(repo, rev, component, root):
    """Return the newest source-matching baseline for older callers."""
    return find_bases(repo, rev, component, root)[0]


def contents(repo, rev, component):
    # Read the archive into memory without extracting filesystem paths.
    raw = git(repo, "archive", "--format=tar", rev, component)
    result = {}
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as tar:
        for item in tar:
            if not item.name.startswith(component + "/"):
                continue
            rel = item.name[len(component) + 1:]
            if not rel or not selected(rel, component) or item.isdir():
                continue
            if not item.isfile():
                raise UpdateError(f"Unsupported archive item: {rel}")
            if item.size > 25_000_000:
                raise UpdateError(f"Upstream file is unexpectedly large: {rel}")
            result[rel] = tar.extractfile(item).read()
    return result


def pending_backup(instance_id):
    for manifest in (HERE / "backups").glob(f"*/{instance_id}/manifest.json"):
        try:
            data = json.loads(manifest.read_text(encoding="utf-8"))
            if data.get("status") in {"prepared", "needs_recovery"}:
                return manifest
        except (OSError, ValueError):
            return manifest
    return None


def check_import(root, component):
    python = Path(root) / ".venv" / "Scripts" / "python.exe"
    if not python.is_file():
        raise UpdateError("Instance virtual environment is missing")
    module = "vestigia" if component == "VESTIGIA_Runtime" else "vestigia_mcp"
    code = ("import importlib.util,pathlib,sys; "
            "s=importlib.util.find_spec(sys.argv[1]); "
            "assert s and s.origin and "
            "pathlib.Path(s.origin).resolve().is_relative_to(pathlib.Path(sys.argv[2]).resolve()/'src')")
    try:
        run([str(python), "-I", "-c", code, module, str(root)], timeout=30)
    except UpdateError as exc:
        raise UpdateError("Instance virtual environment does not import its own source") from exc


def dependencies(project):
    if project is None:
        return None
    try:
        data = tomllib.loads(project.decode("utf-8"))
        p = data.get("project", {})
        return {"dependencies": p.get("dependencies", []),
                "optional": p.get("optional-dependencies", {}),
                "requires_python": p.get("requires-python"),
                "dynamic": p.get("dynamic", []),
                "scripts": p.get("scripts", {}),
                "gui_scripts": p.get("gui-scripts", {}),
                "entry_points": p.get("entry-points", {}),
                "build": data.get("build-system", {}),
                "setuptools": data.get("tool", {}).get("setuptools", {})}
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise UpdateError("Could not inspect dependency manifest") from exc


def build_plan(root, base, target):
    """Three-way comparison; refuse the entire component on any conflict."""
    if dependencies(base.get("pyproject.toml")) != dependencies(target.get("pyproject.toml")):
        raise UpdateError("Upstream Python dependencies changed; environment update needs review")
    for dep in ("requirements.txt", "requirements-discord.txt", "uv.lock"):
        if not same(base.get(dep), target.get(dep)):
            raise UpdateError(f"Upstream {dep} changed; environment update needs review")
    actions, conflicts = [], []
    for rel in sorted(base.keys() | target.keys()):
        old, new = base.get(rel), target.get(rel)
        current = local_bytes(root, rel)
        # This subtree was added to the updater's allowlist after Runtime installs
        # already existed, so many have no local copy of its historical files.
        # Treat each missing bootstrap file as an addition; preserve conflicts for
        # files that are actually present and locally edited.
        if current is None and any(
            rel == prefix or rel.startswith(prefix + "/")
            for prefix in BOOTSTRAP_PREFIXES
        ):
            old = None
        if same(old, new):
            continue
        if same(current, new):
            continue
        if not same(current, old):
            conflicts.append(rel)
            continue
        actions.append({"path": rel, "before": current, "after": new})
    if conflicts:
        raise UpdateError("Locally changed or colliding files: " + ", ".join(conflicts[:8]) +
                          (f" (+{len(conflicts)-8} more)" if len(conflicts) > 8 else ""))
    return actions


def build_force_plan(root, target):
    """Replace upstream-managed files and retain local-only files."""
    current_project = local_bytes(root, "pyproject.toml")
    if dependencies(current_project) != dependencies(target.get("pyproject.toml")):
        raise UpdateError("Force update blocked: Python dependencies differ; review the environment first")
    for dep in ("requirements.txt", "requirements-discord.txt", "uv.lock"):
        current = local_bytes(root, dep)
        if not same(current, target.get(dep)):
            raise UpdateError(f"Force update blocked: {dep} differs; review the environment first")

    actions = []
    for rel, new in sorted(target.items()):
        current = local_bytes(root, rel)
        if not same(current, new):
            actions.append({"path": rel, "before": current, "after": new})
    return actions


def sha(data):
    return None if data is None else hashlib.sha256(data).hexdigest()


def replace_file(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix=".vestigia-update-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def apply_plan(root, actions, backup_root):
    """Back up exact bytes, then replace; roll back this component on error."""
    if not actions:
        return None
    for entry in actions:
        if local_bytes(root, entry["path"]) != entry["before"]:
            raise UpdateError("A file changed after the preview; update cancelled")
    backup_root.mkdir(parents=True, exist_ok=False)
    metadata = []
    for entry in actions:
        rel = entry["path"]
        if entry["before"] is not None:
            dest = backup_root / "files" / Path(*PurePosixPath(rel).parts)
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(entry["before"])
        metadata.append({"path": rel, "before_sha256": sha(entry["before"]),
                         "after_sha256": sha(entry["after"])})
    (backup_root / "manifest.json").write_text(json.dumps(
        {"root": str(root), "status": "prepared", "files": metadata},
        indent=2) + "\n", encoding="utf-8")
    applied = []
    try:
        for entry in actions:
            rel = entry["path"]
            if local_bytes(root, rel) != entry["before"]:
                raise UpdateError("A file changed during update")
            path = Path(root) / Path(*PurePosixPath(rel).parts)
            if entry["after"] is None:
                path.unlink()
            else:
                replace_file(path, entry["after"])
            applied.append(entry)
        (backup_root / "manifest.json").write_text(json.dumps(
            {"root": str(root), "status": "applied", "files": metadata},
            indent=2) + "\n", encoding="utf-8")
    except Exception as exc:
        errors = []
        for entry in reversed(applied):
            try:
                rel = entry["path"]
                # Never overwrite a concurrent edit while rolling back.
                if local_bytes(root, rel) != entry["after"]:
                    errors.append(rel)
                    continue
                path = Path(root) / Path(*PurePosixPath(rel).parts)
                if entry["before"] is None:
                    path.unlink()
                else:
                    replace_file(path, entry["before"])
            except Exception:
                errors.append(entry["path"])
        try:
            (backup_root / "manifest.json").write_text(json.dumps(
                {"root": str(root), "status": "needs_recovery" if errors else "rolled_back",
                 "files": metadata}, indent=2) + "\n", encoding="utf-8")
        except OSError:
            pass
        detail = "; manual recovery needed for " + ", ".join(errors) if errors else "; applied files rolled back"
        raise UpdateError(f"Update failed ({type(exc).__name__}){detail}; backup: {backup_root}") from exc
    return backup_root


def source_repo(config):
    repo = HERE / "cache" / "eldritch-collab"
    repo.mkdir(parents=True, exist_ok=True)
    if not (repo / ".git").exists():
        run(["git", "init", "--quiet", str(repo)])
        git(repo, "remote", "add", "origin", config["repository"])
    remote = git(repo, "remote", "get-url", "origin").decode().strip()
    if remote != config["repository"]:
        raise UpdateError("Updater cache has an unexpected remote; no fetch performed")
    branch = config["branch"]
    if not re.fullmatch(r"[A-Za-z0-9._/-]+", branch) or ".." in branch:
        raise UpdateError("Invalid configured branch")
    git(repo, "fetch", "--no-tags", "origin",
        f"+refs/heads/{branch}:refs/remotes/origin/{branch}")
    return repo, git(repo, "rev-parse", f"refs/remotes/origin/{branch}").decode().strip()


def running_roots(roots):
    if os.name != "nt":
        return set()
    script = ("$ErrorActionPreference='Stop'; "
              "Get-CimInstance Win32_Process | "
              "Select-Object ProcessId,ExecutablePath,CommandLine | ConvertTo-Json -Compress")
    raw = run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script], timeout=30)
    try:
        processes = json.loads(raw.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise UpdateError("Could not inspect running processes; no updates or starts performed") from exc
    if isinstance(processes, dict):
        processes = [processes]
    active = set()
    for p in processes:
        if p.get("ProcessId") in {os.getpid(), os.getppid()}:
            continue
        haystack = (str(p.get("ExecutablePath") or "") + " " +
                    str(p.get("CommandLine") or "")).casefold()
        for root in roots:
            if str(root).casefold() in haystack:
                active.add(str(root))
    return active


def install_voice_transport_dependencies(root):
    """Install the lockfile-pinned voice host dependencies without lifecycle scripts."""
    package_dir = Path(root) / "experiments" / "voice_transport"
    package_json = package_dir / "package.json"
    lock_file = package_dir / "package-lock.json"
    if not package_json.is_file() or not lock_file.is_file():
        raise UpdateError("Liora voice host package or lockfile is missing")

    node = shutil.which("node")
    npm = shutil.which("npm.cmd") or shutil.which("npm")
    if not node or not npm:
        raise UpdateError("Liora voice host requires Node.js 22.13 or newer with npm")

    try:
        version = run([node, "--version"], timeout=10).decode("ascii", "replace").strip()
    except UpdateError as exc:
        raise UpdateError("Could not inspect Node.js for the Liora voice host") from exc
    match = re.match(r"^v?(\d+)\.(\d+)\.(\d+)", version)
    if not match:
        raise UpdateError("Could not parse the installed Node.js version")
    major, minor, _patch = (int(part) for part in match.groups())
    if major < 22 or (major == 22 and minor < 13):
        raise UpdateError("Liora voice host requires Node.js 22.13 or newer")

    if os.name == "nt":
        npm_cli = Path(npm).resolve().parent / "node_modules" / "npm" / "bin" / "npm-cli.js"
        if not npm_cli.is_file():
            raise UpdateError("Could not locate npm's CLI script")
        command = [node, str(npm_cli), "ci", "--ignore-scripts"]
    else:
        command = [npm, "ci", "--ignore-scripts"]

    print("    Installing the lockfile-pinned Node voice dependencies...")
    try:
        run(command, cwd=package_dir, timeout=600)
    except UpdateError as exc:
        raise UpdateError("npm ci failed for the Liora voice host") from exc


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="preview only; don't update or start")
    parser.add_argument("--force", action="store_true",
                        help="replace upstream-managed files when the installed source baseline is unknown")
    parser.add_argument("--instance", action="append", metavar="ID",
                        help="limit this run to an instance ID; may be repeated")
    args = parser.parse_args()
    config = json.loads(CONFIG.read_text(encoding="utf-8"))
    all_instances = config["instances"]
    known_ids = {instance["id"] for instance in all_instances}
    requested_ids = set(args.instance or [])
    unknown_ids = requested_ids - known_ids
    if unknown_ids:
        raise UpdateError("Unknown instance ID(s): " + ", ".join(sorted(unknown_ids)))
    instances = [instance for instance in all_instances
                 if not requested_ids or instance["id"] in requested_ids]
    if not instances:
        raise UpdateError("No instances selected")
    if any(not re.fullmatch(r"[a-z0-9-]+", x["id"]) for x in instances):
        raise UpdateError("Invalid instance ID in configuration")
    roots = [Path(x["root"]).absolute() for x in instances]
    if len({str(p).casefold() for p in roots}) != len(roots):
        raise UpdateError("Duplicate installation path")
    print("Fetching the configured main branch from GitHub...")
    repo, latest = source_repo(config)
    print(f"Upstream revision: {latest}")
    active = running_roots(roots)
    versions = {}
    plans = []
    for instance, root in zip(instances, roots):
        label, component = instance["label"], instance["component"]
        try:
            if component not in COMPONENTS or not root.is_dir():
                raise UpdateError("Missing or invalid component directory")
            no_links(root)
            if (root / ".git").exists():
                raise UpdateError("This installation is now a Git checkout; review it separately")
            pending = pending_backup(instance["id"])
            if pending:
                raise UpdateError(f"Unfinished prior update; inspect backup {pending}")
            if str(root) in active:
                raise UpdateError("An associated process appears to be running")
            if (latest, component) not in versions:
                versions[(latest, component)] = contents(repo, latest, component)
            if args.force:
                plan = build_force_plan(root, versions[(latest, component)])
                print(f"  {label}: FORCE plan, {len(plan)} upstream-managed file changes")
                print("    Existing upstream-managed files may be replaced; each is backed up.")
            else:
                check_import(root, component)
                candidate_bases = find_bases(repo, latest, component, root)
                selected_base = None
                plan = None
                last_plan_error = None
                for candidate_base in candidate_bases:
                    if (candidate_base, component) not in versions:
                        versions[(candidate_base, component)] = contents(repo, candidate_base, component)
                    try:
                        candidate_plan = build_plan(
                            root, versions[(candidate_base, component)], versions[(latest, component)])
                    except UpdateError as exc:
                        last_plan_error = exc
                        continue
                    selected_base, plan = candidate_base, candidate_plan
                    break
                if selected_base is None:
                    if last_plan_error:
                        raise last_plan_error
                    raise UpdateError("No conflict-free upstream baseline; manual review needed")
                print(f"  {label}: baseline {selected_base[:12]}, {len(plan)} file changes")
            for item in plan:
                print("    " + item["path"])
            plans.append((instance, root, plan, None))
        except (UpdateError, OSError) as exc:
            print(f"  {label}: SKIPPED — {exc}")
            plans.append((instance, root, None, str(exc)))
    if args.check:
        print("Preview only; no installation or launcher was changed.")
        return 0 if all(p[2] is not None for p in plans) else 1
    print("\nThis updates only upstream-managed software files and keeps per-instance backups.")
    print("Close any running instances first; process detection is best-effort.")
    confirmation = "FORCE UPDATE" if args.force else "UPDATE"
    if input(f"Type {confirmation} to apply the plans and start their launchers: ").strip() != confirmation:
        print("Cancelled; nothing was updated or started.")
        return 1
    active = running_roots(roots)
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    statuses = {}
    for instance, root, plan, error in plans:
        group = instance["launch_group"]
        if plan is None or str(root) in active:
            statuses[group] = False
            if str(root) in active:
                print(f"  {instance['label']}: SKIPPED — process appears to be running")
            continue
        try:
            backup = apply_plan(root, plan, HERE / "backups" / stamp / instance["id"])
            print(f"  {instance['label']}: {'updated' if plan else 'already current'}" +
                  (f"; backup: {backup}" if backup else ""))
            if instance.get("voice_transport"):
                voice_dir = root / "experiments" / "voice_transport"
                host_missing = any(
                    not (voice_dir / "node_modules" / package / "package.json").is_file()
                    for package in ("discord.js", "@discordjs/voice")
                )
                lock_changed = any(
                    item["path"] in {
                        "experiments/voice_transport/package.json",
                        "experiments/voice_transport/package-lock.json",
                    }
                    for item in plan
                )
                if host_missing or lock_changed:
                    install_voice_transport_dependencies(root)
            statuses[group] = statuses.get(group, True)
        except (UpdateError, OSError) as exc:
            print(f"  {instance['label']}: FAILED — {exc}")
            statuses[group] = False
    print("\nStarting launchers for components that passed their update checks...")
    active = running_roots(roots)
    for instance, root in zip(instances, roots):
        if str(root) in active:
            statuses[instance["launch_group"]] = False
    incomplete = False
    selected_groups = {instance["launch_group"] for instance in instances}
    for launcher in config["launchers"]:
        if launcher["group"] not in selected_groups:
            continue
        group, path = launcher["group"], launcher.get("path")
        if not statuses.get(group):
            print(f"  {launcher['label']}: not started; update check did not pass")
            incomplete = True
        elif not path or not Path(path).is_file():
            print(f"  {launcher['label']}: not started; launcher not configured or missing")
            incomplete = True
        else:
            try:
                os.startfile(path)
                print(f"  {launcher['label']}: launcher opened (service readiness not verified)")
            except OSError as exc:
                print(f"  {launcher['label']}: launcher failed ({type(exc).__name__})")
                incomplete = True
    print("\nDone. Inspect each launcher window for its own status.")
    return 1 if incomplete else 0


if __name__ == "__main__":
    try:
        with exclusive_run():
            raise SystemExit(main())
    except (UpdateError, OSError, ValueError, KeyError, json.JSONDecodeError) as exc:
        print(f"Updater stopped: {exc}", file=sys.stderr)
        raise SystemExit(1)
