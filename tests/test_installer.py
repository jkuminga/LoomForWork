"""Black-box installer checks against disposable local projects."""

import errno
import json
import os
import pty
import select
import time
from contextlib import closing
import hashlib
import shutil
import sqlite3
import subprocess
import tempfile
import tomllib
import unittest
from pathlib import Path


CLI = Path(__file__).resolve().parents[1] / "installer" / "cli.ts"
SOURCE = CLI.parent.parent


@unittest.skipUnless(shutil.which("bun") and shutil.which("uv"), "installer prerequisites")
class InstallerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        result = subprocess.run(["bun", "install", "--frozen-lockfile"], cwd=SOURCE, capture_output=True, text=True)
        if result.returncode != 0:
            raise RuntimeError(f"installer dependencies: {result.stderr}")

    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory(prefix="lfw-installer-test-")
        self.addCleanup(self.temporary.cleanup)
        self.project = Path(self.temporary.name)

    def install(self) -> subprocess.CompletedProcess[str]:
        return subprocess.run(["bun", str(CLI), "install"], cwd=self.project, capture_output=True, text=True)

    def update_package(self) -> Path:
        package_root = self.project / "package-source"
        package_root.mkdir()
        shutil.copytree(SOURCE / "installer", package_root / "installer")
        (package_root / "lfw").symlink_to(SOURCE / "lfw", target_is_directory=True)
        (package_root / "node_modules").symlink_to(SOURCE / "node_modules", target_is_directory=True)
        (package_root / "AGENTS.md").write_text((SOURCE / "AGENTS.md").read_text() + "\nNew release guidance\n")
        package = json.loads((SOURCE / "package.json").read_text())
        package["version"] = "0.2.0-test"
        package["scripts"]["verify:install"] = "lfw/bin/harness-verify-install-v2"
        (package_root / "package.json").write_text(json.dumps(package))
        templates = package_root / "installer/templates"
        ignore = (templates / "gitignore").read_text()
        (templates / "gitignore").write_text(ignore.replace("# lfw:end", "/new-harness-cache/\n# lfw:end"))
        hooks = json.loads((templates / "hooks.json").read_text())
        hooks["hooks"]["PostToolUse"][0]["hooks"][0]["timeout"] = 25
        (templates / "hooks.json").write_text(json.dumps(hooks))
        config = (templates / "config.toml").read_text()
        config = config.replace("tool_timeout_sec = 30", "tool_timeout_sec = 45", 1)
        config = config.replace('"apply_unplanned_review_recovery"', '"apply_unplanned_review_recovery", "new_tool"')
        (templates / "config.toml").write_text(config)
        (package_root / "installer/update-compatibility.json").write_text(json.dumps({
            "format_version": 1, "compatible_from": ["0.1.0", "0.2.0"]}))
        return package_root / "installer/cli.ts"

    def test_existing_project_preserves_shared_content_and_second_install_is_noop(self) -> None:
        subprocess.run(["git", "init", "-q"], cwd=self.project, check=True)
        (self.project / "AGENTS.md").write_text("Existing guidance\n")
        (self.project / ".gitignore").write_text("build/\n")
        (self.project / "package.json").write_text(json.dumps({"name": "existing-project", "scripts": {"test": "echo existing"}}))
        codex = self.project / ".codex"
        codex.mkdir()
        (codex / "hooks.json").write_text(json.dumps({"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "echo existing"}]}]}, "other": True}))
        (codex / "config.toml").write_text('[mcp_servers.other]\ncommand = "echo"\n')

        first = self.install()
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertIn("Existing guidance", (self.project / "AGENTS.md").read_text())
        self.assertIn("build/", (self.project / ".gitignore").read_text())
        hooks = json.loads((codex / "hooks.json").read_text())
        self.assertTrue(hooks["other"])
        self.assertEqual(len(hooks["hooks"]["Stop"]), 2)
        self.assertIn("[mcp_servers.other]", (codex / "config.toml").read_text())
        package = json.loads((self.project / "package.json").read_text())
        self.assertEqual(package["name"], "existing-project")
        self.assertEqual(package["scripts"]["test"], "echo existing")
        self.assertEqual(package["scripts"]["console"], "lfw/bin/harness-control-center")
        self.assertEqual(package["scripts"]["verify:install"], "lfw/bin/harness-verify-install")
        self.assertEqual(package["scripts"]["worktree:setup"], "lfw/bin/harness-configure-worktree")
        self.assertTrue((self.project / "lfw/install.json").exists())
        self.assertTrue((self.project / ".agents/skills/extract-features/SKILL.md").is_file())
        record = json.loads((self.project / "lfw/install.json").read_text())
        self.assertIn("extract-features", record["installed_skills"])
        shared_hashes = record["shared_hashes"]
        self.assertEqual(set(shared_hashes), {"AGENTS.md", ".gitignore", ".codex/hooks.json", ".codex/config.toml", "package.json"})
        agents = (self.project / "AGENTS.md").read_text()
        section = agents.split("<!-- lfw:start -->\n", 1)[1].split("\n<!-- lfw:end -->", 1)[0]
        self.assertEqual(shared_hashes["AGENTS.md"], "sha256:" + hashlib.sha256(section.encode()).hexdigest())
        ignore = (self.project / ".gitignore").read_text()
        ignore_section = ignore.split("# lfw:start\n", 1)[1].split("\n# lfw:end", 1)[0]
        self.assertEqual(shared_hashes[".gitignore"], "sha256:" + hashlib.sha256(ignore_section.encode()).hexdigest())
        self.assertEqual(set(shared_hashes[".codex/hooks.json"]), {"UserPromptSubmit", "PostToolUse", "Stop"})
        self.assertEqual(set(shared_hashes[".codex/config.toml"]), {"harness-state", "harness-memory"})
        self.assertEqual(set(shared_hashes["package.json"]), {"console", "verify:install", "worktree:setup"})
        def object_hash(value: object) -> str:
            encoded = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
            return "sha256:" + hashlib.sha256(encoded).hexdigest()
        for event, expected in shared_hashes[".codex/hooks.json"].items():
            managed = [entry for entry in hooks["hooks"][event]
                       if any("/lfw/bin/harness-" in hook["command"] for hook in entry["hooks"])]
            self.assertEqual(len(managed), 1)
            self.assertEqual(expected, object_hash(managed[0]))
        config = tomllib.loads((codex / "config.toml").read_text())
        for server, expected in shared_hashes[".codex/config.toml"].items():
            self.assertEqual(expected, object_hash(config["mcp_servers"][server]))
        self.assertEqual(shared_hashes["package.json"]["console"],
                         "sha256:" + hashlib.sha256(b"lfw/bin/harness-control-center").hexdigest())
        self.assertNotIn("Existing guidance", json.dumps(shared_hashes))
        verify = subprocess.run(
            ["python3", "lfw/bin/harness-verify-install"],
            cwd=self.project, capture_output=True, text=True,
        )
        self.assertEqual(verify.returncode, 0, verify.stderr)

        before = (self.project / "AGENTS.md").read_bytes()
        second = self.install()
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual((self.project / "AGENTS.md").read_bytes(), before)

        (self.project / ".codex/hooks.json").unlink()
        verify_missing = subprocess.run(
            ["python3", "lfw/bin/harness-verify-install"],
            cwd=self.project, capture_output=True, text=True,
        )
        self.assertNotEqual(verify_missing.returncode, 0)
        self.assertIn(".codex/hooks.json", verify_missing.stderr)

    def test_script_name_collision_preserves_package(self) -> None:
        original = '{"scripts":{"console":"other-command"}}\n'
        (self.project / "package.json").write_text(original)

        result = self.install()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Installation failed  CONFIG_COLLISION", result.stderr)
        self.assertIn("scripts.console in package.json conflicts", result.stderr)
        self.assertIn("Check the existing setting before retrying.", result.stderr)
        self.assertNotIn("이미 다른 console 스크립트", result.stderr)
        log = (self.project / "loomforwork-install.log").read_text()
        self.assertIn("이미 다른 console 스크립트", log)
        self.assertIn("Stage: Plan shared project files", log)
        self.assertEqual((self.project / "package.json").read_text(), original)
        self.assertFalse((self.project / "lfw").exists())

    def test_bootstrap_error_uses_unknown_message_and_preserves_details_in_log(self) -> None:
        broken_root = self.project / "broken-package"
        broken_root.mkdir()
        shutil.copytree(SOURCE / "installer", broken_root / "installer")
        (broken_root / "node_modules").symlink_to(SOURCE / "node_modules", target_is_directory=True)
        (broken_root / "lfw").symlink_to(SOURCE / "lfw", target_is_directory=True)
        (broken_root / "package.json").write_text("invalid package json")
        result = subprocess.run(["bun", str(broken_root / "installer/cli.ts"), "install"],
                                cwd=self.project, capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Installation failed  UNEXPECTED_ERROR", result.stderr)
        self.assertIn("The installer encountered an unexpected error.", result.stderr)
        self.assertIn("See the log file for details.", result.stderr)
        self.assertNotIn("invalid package json", result.stderr)
        self.assertIn('JSON Parse error: Unexpected identifier "invalid"',
                      (self.project / "loomforwork-install.log").read_text())

    def test_new_project_gets_package_scripts(self) -> None:
        result = self.install()
        self.assertEqual(result.returncode, 0, result.stderr)
        package = json.loads((self.project / "package.json").read_text())
        self.assertEqual(package["scripts"]["console"], "lfw/bin/harness-control-center")
        self.assertEqual(package["scripts"]["verify:install"], "lfw/bin/harness-verify-install")
        self.assertEqual(package["scripts"]["worktree:setup"], "lfw/bin/harness-configure-worktree")
        self.assertTrue((self.project / "lfw/tests/test_configure_worktree.py").is_file())
        self.assertTrue((self.project / "loomforwork-install.log").is_file())
        self.assertEqual(subprocess.run(["git", "check-ignore", "-q", "loomforwork-install.log"],
                                        cwd=self.project).returncode, 0)
        console_help = subprocess.run(["bun", "run", "console", "--help"], cwd=self.project, capture_output=True, text=True)
        self.assertEqual(console_help.returncode, 0, console_help.stderr)
        verify_command = subprocess.run(["bun", "run", "verify:install"], cwd=self.project, capture_output=True, text=True)
        self.assertEqual(verify_command.returncode, 0, verify_command.stderr)
        config = self.project / ".codex/config.toml"
        config.write_text(config.read_text().replace(str(self.project / "lfw"), "/old/worktree/lfw"))
        worktree_command = subprocess.run(["bun", "run", "worktree:setup"], cwd=self.project, capture_output=True, text=True)
        self.assertEqual(worktree_command.returncode, 0, worktree_command.stderr)
        expected_cwd = self.project.resolve() / "lfw"
        self.assertEqual(config.read_text().count(f'cwd = "{expected_cwd}"'), 2)
        self.assertTrue((self.project / ".git").is_dir())

    def test_worktree_setup_updates_only_verified_mcp_baseline(self) -> None:
        installed = self.install()
        self.assertEqual(installed.returncode, 0, installed.stderr)
        original = self.project
        copied = original / "linked-worktree"
        subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                        "commit", "--allow-empty", "-m", "Initialize fixture"],
                       cwd=original, check=True, capture_output=True)
        subprocess.run(["git", "worktree", "add", "--detach", str(copied)],
                       cwd=original, check=True, capture_output=True)
        for name in ("AGENTS.md", ".gitignore", "package.json"):
            shutil.copy2(original / name, copied / name)
        for name in ("lfw", ".agents", ".codex"):
            shutil.copytree(original / name, copied / name,
                            ignore=shutil.ignore_patterns(".venv", "node_modules", "__pycache__"))
        record = copied / "lfw/install.json"
        config = copied / ".codex/config.toml"
        before = json.loads(record.read_text())
        self.project = copied
        status, output = self.uninstall_preview(b"\r")
        self.assertEqual(status, 1, output)

        def configure():
            return subprocess.run(["bun", "run", "worktree:setup"], cwd=copied, capture_output=True, text=True)

        updated = configure()
        self.assertEqual(updated.returncode, 0, updated.stderr)
        after = json.loads(record.read_text())
        new_hashes = after["shared_hashes"][".codex/config.toml"]
        self.assertNotEqual(new_hashes, before["shared_hashes"][".codex/config.toml"])
        before["shared_hashes"][".codex/config.toml"] = new_hashes
        self.assertEqual(after, before)
        self.assertEqual(config.read_text().count(f'cwd = "{copied.resolve()}/lfw"'), 2)
        status, output = self.uninstall_preview(b"\r")
        self.assertEqual(status, 0, output)

        record_bytes = record.read_bytes()
        verified_config = config.read_bytes()
        config.write_text(config.read_text().replace("tool_timeout_sec = 30", "tool_timeout_sec = 31", 1))
        config_bytes = config.read_bytes()
        rejected = configure()
        self.assertNotEqual(rejected.returncode, 0)
        self.assertIn("설정이 설치 기록과 다릅니다", rejected.stderr)
        self.assertEqual(record.read_bytes(), record_bytes)
        self.assertEqual(config.read_bytes(), config_bytes)

        config.write_bytes(verified_config)
        common_data = original / ".git/harness-data"
        preserved = {path: path.read_bytes() for path in (
            original / "lfw/install.json", original / ".codex/config.toml",
            common_data / "state.db", common_data / "memorygraph.db",
        )}
        status, output = self.uninstall_preview(b"\x1b[A\r")
        self.assertEqual(status, 1, output)
        self.assertIn("LoomForWork is installed in another worktree", output)
        status, output = self.run_uninstall(b"\r", b"y\r", confirmation_prompt=b"[y/n]")
        self.assertEqual(status, 0, output)
        self.assertFalse(record.exists())
        self.assertEqual({path: path.read_bytes() for path in preserved}, preserved)

    def uninstall_preview(self, keys: bytes) -> tuple[int, str]:
        return self.run_uninstall(keys, preview=True, env={**os.environ, "NO_COLOR": "1"})

    def run_uninstall(self, keys: bytes, confirmation: bytes = b"", *, preview=False,
                      cli=CLI, confirmation_prompt=b" [", env=None) -> tuple[int, str]:
        master, slave = pty.openpty()
        try:
            command = ["bun", str(cli), "uninstall"]
            if preview:
                command.append("--dry-run")
            with subprocess.Popen(command, cwd=self.project, stdin=slave, stdout=slave, stderr=slave, env=env) as child:
                os.close(slave)
                slave = -1
                output = bytearray()
                deadline = time.monotonic() + 15
                sent = False
                confirmed = False
                try:
                    while time.monotonic() < deadline:
                        if not select.select([master], [], [], 0.2)[0]:
                            if child.poll() is not None:
                                break
                            continue
                        try:
                            chunk = os.read(master, 65536)
                        except OSError as error:
                            if error.errno != errno.EIO:
                                raise
                            break
                        if not chunk:
                            break
                        output.extend(chunk)
                        if not sent and b"loomforwork uninstall --dry-run" in output:
                            os.write(master, keys)
                            sent = True
                        if confirmation and not confirmed and confirmation_prompt in output:
                            os.write(master, confirmation)
                            confirmed = True
                    return child.wait(timeout=2), output.decode().replace("\r\n", "\n")
                finally:
                    if child.poll() is None:
                        child.kill()
        finally:
            os.close(master)
            if slave >= 0:
                os.close(slave)

    def test_uninstall_menu_displays_labels_and_respects_no_color(self) -> None:
        self.assertEqual(self.install().returncode, 0)
        env = os.environ.copy()
        env.pop("NO_COLOR", None)
        status, output = self.run_uninstall(b"\x1b[B\x1b", preview=True, env=env)
        self.assertEqual(status, 0, output)
        self.assertIn("loomforwork / Uninstall", output)
        self.assertIn("❯ Standard uninstall", output)
        self.assertIn("❯ Force uninstall", output)
        self.assertIn("Complete uninstall", output)
        self.assertIn("\x1b[2m  Preserve shared data.\x1b[22m", output)
        self.assertIn("↑↓ Navigate · Enter Select · Esc Cancel", output)
        self.assertIn("loomforwork uninstall --dry-run", output)

        env["NO_COLOR"] = "1"
        status, output = self.run_uninstall(b"\x1b", preview=True, env=env)
        self.assertEqual(status, 0, output)
        self.assertIn("  Permanently delete this repository’s shared data.", output)
        self.assertNotIn("\x1b[2m", output)

    def test_uninstall_previews_modes_and_preserves_project(self) -> None:
        installed = self.install()
        self.assertEqual(installed.returncode, 0, installed.stderr)
        status, output = self.uninstall_preview(b"\r")
        self.assertEqual(status, 0, output)
        self.assertIn("Standard uninstall preview", output)
        notes = self.project / ".agents/skills/work-start/team-notes.md"
        notes.write_text("User-owned")
        lfw = self.project / "lfw"
        cache = lfw / "src/harness/__pycache__"
        cache.mkdir(parents=True, exist_ok=True)
        cache.joinpath("state_store.cpython-311.pyc").write_bytes(b"generated bytecode")
        cache.joinpath("state_store.cpython-311.opt-1.pyc").write_bytes(b"optimized bytecode")
        cache.joinpath("user_tool.cpython-311.pyc").write_bytes(b"user bytecode")
        cache.joinpath("notes.txt").write_text("User-owned cache folder file")
        lfw.joinpath("vendor/.DS_Store").write_bytes(b"Finder metadata")
        lfw.joinpath("runtime/selections").mkdir(parents=True, exist_ok=True)
        package = self.project / "package.json"
        config = json.loads(package.read_text())
        config["scripts"]["console"] += " && echo user"
        package.write_text(json.dumps(config))

        def snapshot():
            return {path.relative_to(self.project): hashlib.sha256(path.read_bytes()).digest()
                    for path in self.project.rglob("*") if path.is_file() and not path.is_symlink()}

        before = snapshot()
        cancelled, output = self.uninstall_preview(b"\x1b")
        self.assertEqual(cancelled, 0, output)
        self.assertIn("Uninstall cancelled. No changes were made.", output)
        normal, output = self.uninstall_preview(b"\r")
        self.assertEqual(normal, 1, output)
        self.assertIn("! LoomForWork cannot be uninstalled", output)
        self.assertIn("The skill has changed since installation.", output)
        self.assertNotIn("− Planned removals", output)
        self.assertNotIn("✓ Preserved", output)
        self.assertNotIn("○ Skipped", output)
        force, output = self.uninstall_preview(b"\x1b[B\r")
        self.assertEqual(force, 0, output)
        self.assertIn("Force uninstall preview", output)
        planned, preserved = output.split("\n✓ Preserved\n", 1)
        self.assertIn("team-notes.md", preserved)
        self.assertIn("To remove", planned)
        self.assertIn("− Planned removals", planned)
        self.assertIn("Directory cleanup (only if empty)", planned)
        self.assertIn("…", planned)
        self.assertNotIn("state_store.cpython-311.pyc", preserved)
        self.assertNotIn("state_store.cpython-311.opt-1.pyc", preserved)
        self.assertNotIn("lfw/vendor/.DS_Store", preserved)
        self.assertIn("user_tool.cpython-311.pyc", preserved)
        self.assertIn("__pycache__/notes.txt", preserved)
        self.assertIn("scripts.console", output)
        self.assertIn("This script will be kept.", output)
        self.assertIn(".venv/", planned)

        purge, output = self.uninstall_preview(b"\x1b[A\r")
        self.assertEqual(purge, 0, output)
        self.assertIn("Complete uninstall preview", output)
        self.assertIn(".git/harness-data", output)
        self.assertIn("Shared data cannot be recovered after permanent deletion.", output)
        self.assertEqual(snapshot(), before)

        selection = lfw / "runtime/selections/user-selection.json"
        selection.write_text("{}")
        force, output = self.uninstall_preview(b"\x1b[B\r")
        self.assertEqual(force, 0, output)
        self.assertIn("lfw/runtime/selections/user-selection.json", output.split("\n✓ Preserved\n", 1)[1])

        mcp_config = self.project / ".codex/config.toml"
        original_mcp = mcp_config.read_text()
        mcp_config.write_text(original_mcp.replace("[mcp_servers.harness-state]", "[mcp_servers.renamed]"))
        before = snapshot()
        force, output = self.uninstall_preview(b"\x1b[B\r")
        self.assertEqual(force, 1, output)
        self.assertIn(".codex/config.toml renamed", output)
        self.assertIn("This MCP server still references lfw/, which is scheduled for removal.", output)
        self.assertEqual(snapshot(), before)
        mcp_config.write_text(original_mcp)

        database = self.project / ".git/harness-data/state.db"
        with closing(sqlite3.connect(database)) as connection, connection:
            version = connection.execute("PRAGMA user_version").fetchone()
            self.assertIsNotNone(version)
            purge, output = self.uninstall_preview(b"\x1b[A\r")
            self.assertEqual(purge, 1, output)
            self.assertIn("close the processes using the shared databases", output)
            connection.execute(
                "INSERT INTO work_items (id,title,kind,goal,created_at,updated_at) "
                "VALUES ('WI-preview','preview','verification','preview','now','now')"
            )
            connection.execute(
                "INSERT INTO runs (id,work_item_id,started_at) VALUES ('RUN-preview','WI-preview','now')"
            )
        before = snapshot()
        purge, output = self.uninstall_preview(b"\x1b[A\r")
        self.assertEqual(purge, 1, output)
        self.assertIn("Active runs", output)
        self.assertIn("└── RUN-preview", output)
        self.assertEqual(snapshot(), before)

        hooks = self.project / ".codex/hooks.json"
        config = json.loads(hooks.read_text())
        command = config["hooks"]["UserPromptSubmit"][0]["hooks"][0]
        command["command"] = "echo user && " + command["command"]
        hooks.write_text(json.dumps(config))
        before = snapshot()
        force, output = self.uninstall_preview(b"\x1b[B\r")
        self.assertEqual(force, 1, output)
        self.assertIn("This hook mixes LoomForWork and user commands that cannot be separated safely.", output)
        result = subprocess.run(["bun", str(CLI), "uninstall", "--dry-run"], cwd=self.project,
                                capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("interactive terminal", result.stderr)
        self.assertEqual(snapshot(), before)

    def test_confirmed_uninstall_applies_each_mode(self) -> None:
        parent = self.project
        for name, keys, confirmation in (
            ("normal", b"\r", b"y\r"),
            ("force", b"\x1b[B\r", b"y\r"),
            ("data", b"\x1b[A\r", b"DELETE\r"),
        ):
            with self.subTest(mode=name):
                self.project = parent / name
                self.project.mkdir()
                settings = self.project / ".codex"
                settings.mkdir()
                (settings / "config.toml").write_text(
                    '# User-owned\n[mcp_servers.custom]\ncommand = "echo"\n'
                )
                (settings / "hooks.json").write_text(json.dumps({
                    "hooks": {"UserPromptSubmit": [{"hooks": [{"type": "command", "command": "echo user"}]}]}
                }))
                self.assertEqual(self.install().returncode, 0)
                # A user table after the removable MCP tables must survive unchanged.
                with (settings / "config.toml").open("a") as config:
                    config.write('\n# Keep this comment\n[mcp_servers.later]\ncommand = "echo"\n')
                custom = self.project / "lfw/custom.txt"
                custom.write_text("user-owned")
                state = self.project / ".git/harness-data/state.db"
                old_db = state.read_bytes()
                if name == "force":
                    (self.project / "lfw/bin/harness-stop").write_text("local change")
                    package = self.project / "package.json"
                    data = json.loads(package.read_text())
                    data["scripts"]["console"] += " && echo user"
                    package.write_text(json.dumps(data))
                    for rejected in (b"n\r", b"Y\r", b"yes\r", b" y \r", b"\r"):
                        status, output = self.run_uninstall(keys, rejected, confirmation_prompt=b"[y/n]")
                        self.assertEqual(status, 0, output)
                        self.assertIn("Uninstall cancelled.", output)
                        self.assertTrue((self.project / "lfw/install.json").exists())
                status, output = self.run_uninstall(keys, confirmation, confirmation_prompt=(
                    b"[DELETE]" if name == "data" else b"[y/n]"
                ))
                self.assertEqual(status, 0, output)
                self.assertIn("Uninstall completed.", output)
                self.assertFalse((self.project / "lfw/install.json").exists())
                self.assertFalse((self.project / "lfw/bin/harness-stop").exists())
                self.assertEqual(custom.read_text(), "user-owned")
                text = (settings / "config.toml").read_text()
                self.assertIn("# Keep this comment", text)
                self.assertEqual(set(tomllib.loads(text)["mcp_servers"]), {"custom", "later"})
                hooks = json.loads((settings / "hooks.json").read_text())["hooks"]
                self.assertEqual(hooks["UserPromptSubmit"], [{"hooks": [{"type": "command", "command": "echo user"}]}])
                if name == "data":
                    self.assertFalse(state.parent.exists())
                else:
                    self.assertEqual(state.read_bytes(), old_db)
                self.assertFalse(list(self.project.glob(".lfw-uninstall-backup-*")))
                self.assertFalse((self.project / ".git/lfw-uninstall-pending").exists())

    def test_uninstall_recovers_before_and_after_permanent_deletion(self) -> None:
        installed = self.install()
        self.assertEqual(installed.returncode, 0, installed.stderr)
        fixture = self.project / "uninstall-fixture"
        fixture.mkdir()
        for name in ("lfw", "node_modules", "package.json", "AGENTS.md"):
            (fixture / name).symlink_to(SOURCE / name)
        shutil.copytree(SOURCE / "installer", fixture / "installer")
        transaction = fixture / "installer/uninstall-transaction.ts"
        fixture_cli = fixture / "installer/cli.ts"
        original = transaction.read_text()
        pending = self.project / ".git/lfw-uninstall-pending"
        state = self.project / ".git/harness-data/state.db"
        install_record = self.project / "lfw/install.json"
        hooks = self.project / ".codex/hooks.json"
        tracked = {path: path.read_bytes() for path in (state, install_record, hooks)}

        edit_anchor = "if (edit) renameSync(replacement, target);"
        self.assertIn(edit_anchor, original)
        transaction.write_text(original.replace(edit_anchor, edit_anchor + '\n      throw new Error("injected");'))
        status, output = self.run_uninstall(b"\r", b"y\r", cli=fixture_cli, confirmation_prompt=b"[y/n]")
        self.assertNotEqual(status, 0, output)
        self.assertIn("The original files and settings were restored.", output)
        self.assertFalse(pending.exists())
        self.assertEqual({path: path.read_bytes() for path in tracked}, tracked)

        transaction.write_text(original.replace(edit_anchor, edit_anchor + '\n      process.kill(process.pid, "SIGKILL");'))
        status, output = self.run_uninstall(b"\r", b"y\r", cli=fixture_cli, confirmation_prompt=b"[y/n]")
        self.assertNotEqual(status, 0, output)
        self.assertEqual(json.loads((pending / "journal.json").read_text())["phase"], "applying")
        status, output = self.run_uninstall(b"", b"y\r", confirmation_prompt=b"[y]")
        self.assertEqual(status, 0, output)
        self.assertIn("The interrupted uninstall was restored.", output)
        self.assertEqual({path: path.read_bytes() for path in tracked}, tracked)

        purge_anchor = "    committed = true;\n    finish(common, journal);"
        self.assertIn(purge_anchor, original)
        interrupted_purge = '    committed = true;\n    process.kill(process.pid, "SIGKILL");'
        transaction.write_text(original.replace(purge_anchor, interrupted_purge))
        status, output = self.run_uninstall(b"\x1b[A\r", b"DELETE\r", cli=fixture_cli,
                                            confirmation_prompt=b"[DELETE]")
        self.assertNotEqual(status, 0, output)
        self.assertFalse(state.parent.exists())
        self.assertTrue((pending / "shared-data/state.db").exists())
        self.assertEqual(json.loads((pending / "journal.json").read_text())["phase"], "purging")
        status, output = self.run_uninstall(b"", b"DELETE\r", confirmation_prompt=b"[DELETE]")
        self.assertEqual(status, 0, output)
        self.assertIn("Permanent deletion completed.", output)
        self.assertFalse(pending.exists())
        self.assertFalse(list(self.project.glob(".lfw-uninstall-backup-*")))

    def test_update_checks_schema_before_publishing(self) -> None:
        first = self.install()
        self.assertEqual(first.returncode, 0, first.stderr)
        data = self.project / ".git" / "harness-data"
        manifest = data / "schema-manifest.json"
        expected = manifest.read_bytes()
        record = self.project / "lfw" / "install.json"
        old_record = record.read_bytes()
        updated_cli = self.update_package()
        other = self.project / "worktree-b"
        subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                        "commit", "--allow-empty", "-m", "Initialize fixture"],
                       cwd=self.project, check=True, capture_output=True)
        subprocess.run(["git", "worktree", "add", "--detach", str(other)],
                       cwd=self.project, check=True, capture_output=True)
        installed = subprocess.run(["bun", str(CLI), "install"], cwd=other, capture_output=True, text=True)
        self.assertEqual(installed.returncode, 0, installed.stderr)

        manifest.write_text("{broken")
        result = subprocess.run(["bun", str(updated_cli), "update"], cwd=self.project, capture_output=True, text=True)
        self.assertIn("invalid schema manifest", result.stderr)
        self.assertEqual(record.read_bytes(), old_record)

        manifest.write_bytes(expected)
        database = data / "state.db"
        with closing(sqlite3.connect(database)) as connection, connection:
            connection.execute("CREATE TABLE user_schema_change (id INTEGER)")
        result = subprocess.run(["bun", str(updated_cli), "update"], cwd=self.project, capture_output=True, text=True)
        self.assertIn("schema definitions differ", result.stderr)
        self.assertEqual(record.read_bytes(), old_record)
        self.assertEqual(manifest.read_bytes(), expected)

        with closing(sqlite3.connect(database)) as connection, connection:
            connection.execute("DROP TABLE user_schema_change")
        before = database.read_bytes()
        with closing(sqlite3.connect(database)) as connection:
            connection.execute("SELECT 1 FROM sqlite_schema").fetchone()
            result = subprocess.run(["bun", str(updated_cli), "update"], cwd=self.project, capture_output=True, text=True)
            self.assertIn("close the processes using the shared databases", result.stderr)
        result = subprocess.run(["bun", str(updated_cli), "update"], cwd=self.project, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("worktree-b", result.stdout)
        self.assertEqual(manifest.read_bytes(), expected)
        previous_manifest_mtime = manifest.stat().st_mtime_ns
        result = subprocess.run(["bun", str(updated_cli), "update"], cwd=other, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(manifest.stat().st_mtime_ns, previous_manifest_mtime)
        self.assertEqual(database.read_bytes(), before)

    def test_database_migration_rolls_back_and_interrupted_publish_requires_recovery(self) -> None:
        first = self.install()
        self.assertEqual(first.returncode, 0, first.stderr)
        updated_cli = self.update_package()
        package = updated_cli.parent.parent
        (package / "lfw").unlink()
        shutil.copytree(SOURCE / "lfw", package / "lfw",
                        ignore=shutil.ignore_patterns(".venv", "node_modules", "__pycache__"))
        data = self.project / ".git" / "harness-data"
        manifest = data / "schema-manifest.json"
        before = manifest.read_bytes()
        record = self.project / "lfw" / "install.json"
        old_record = record.read_bytes()
        target = json.loads(before)
        statement = "CREATE TABLE migration_test (id INTEGER PRIMARY KEY);"
        for name in ("state.db", "memorygraph.db"):
            with closing(sqlite3.connect(data / name)) as source, closing(sqlite3.connect(":memory:")) as copy:
                source.backup(copy)
                copy.executescript(statement)
                rows = copy.execute(
                    "SELECT type,name,tbl_name,sql FROM sqlite_schema "
                    "WHERE substr(name,1,7) <> 'sqlite_' AND type IN ('table','index','view','trigger') "
                    "ORDER BY type COLLATE BINARY,name COLLATE BINARY,tbl_name COLLATE BINARY"
                ).fetchall()
                digest = hashlib.sha256(json.dumps([1, rows], ensure_ascii=False, separators=(",", ":")).encode())
                target["databases"][name]["sha256"] = digest.hexdigest()
        (package / "lfw" / "schema-fingerprints.json").write_text(json.dumps(target))
        (updated_cli.parent / "migration-test.sql").write_text(statement)
        (updated_cli.parent / "migration-data.sql").write_text("INSERT INTO migration_test VALUES (1);")
        implementation = updated_cli.parent / "database-update.ts"
        previous_schemas = json.dumps(json.loads(before)["databases"])
        implementation_text = implementation.read_text()
        start = implementation_text.index("const migrations:")
        end = implementation_text.index("\n};", start) + len("\n};")
        implementation.write_text(
            implementation_text[:start]
            + 'const migrations: Record<string, Migration> = {"0.2.0": {from: '
            + previous_schemas
            + ', scripts: {"state.db": ["./migration-test.sql", "./migration-data.sql"], '
            + '"memorygraph.db": ["./migration-test.sql", "./migration-data.sql"]}}};'
            + implementation_text[end:]
        )
        main = updated_cli.parent / "main.ts"
        original = main.read_text()

        def update():
            return subprocess.run(["bun", str(updated_cli), "update"], cwd=self.project,
                                  capture_output=True, text=True)

        failures = (
            ("copyDatabase(migrated, data, name);", "copyDatabase(migrated, data, name); throw Error('first DB');", "first DB"),
            ('recordStage("Apply shared project file update");',
             'throw Error("after database and Harness file publication");', "after database and Harness file publication"),
        )
        for before_failure, injection, message in failures:
            with self.subTest(injection=injection):
                main.write_text(original.replace(before_failure, injection, 1))
                result = update()
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(message, (self.project / "loomforwork-install.log").read_text())
                self.assertEqual(manifest.read_bytes(), before)
                self.assertEqual(record.read_bytes(), old_record)
                for name in ("state.db", "memorygraph.db"):
                    with closing(sqlite3.connect(data / name)) as connection:
                        self.assertIsNone(connection.execute(
                            "SELECT 1 FROM sqlite_schema WHERE name='migration_test'"
                        ).fetchone())
                self.assertFalse((data / "schema-update-pending.json").exists())

        main.write_text(original.replace(
            'recordStage("Write updated installation record");',
            'process.kill(process.pid, "SIGKILL");',
        ))
        self.assertNotEqual(update().returncode, 0)
        self.assertFalse(record.exists())
        marker = json.loads((data / "schema-update-pending.json").read_text())
        self.assertEqual(marker["phase"], "publishing_records")
        self.assertEqual(marker["applied_databases"], ["state.db", "memorygraph.db"])
        for name in ("state.db", "memorygraph.db"):
            with closing(sqlite3.connect(data / name)) as connection:
                self.assertEqual(connection.execute("SELECT id FROM migration_test").fetchall(), [(1,)])
        backups = Path(marker["backup_directory"])
        self.assertTrue((backups / "previous-lfw" / "install.json").is_file())
        self.assertTrue((backups / "previous-schema-manifest.json").is_file())
        self.assertIn("unfinished update", update().stderr)

    def test_update_changes_five_managed_parts_and_preserves_user_content(self) -> None:
        subprocess.run(["git", "init", "-q"], cwd=self.project, check=True)
        (self.project / "AGENTS.md").write_text("User guidance\n")
        (self.project / ".gitignore").write_text("dist/\n")
        (self.project / "package.json").write_text(json.dumps({"scripts": {"test": "echo user"}}))
        codex = self.project / ".codex"
        codex.mkdir()
        (codex / "hooks.json").write_text(json.dumps({"hooks": {
            "PostToolUse": [{"hooks": [{"type": "command", "command": "echo user"}]}]}}))
        (codex / "config.toml").write_text('[mcp_servers.user]\ncommand = "echo"\n')
        first = self.install()
        self.assertEqual(first.returncode, 0, first.stderr)
        updated_cli = self.update_package()
        config_with_comment = (codex / "config.toml").read_text().replace(
            '"apply_unplanned_review_recovery"\n]', '"apply_unplanned_review_recovery" # user comment\n]')
        (codex / "config.toml").write_text(config_with_comment)
        before = {name: (self.project / name).read_bytes() for name in
                  ["AGENTS.md", ".gitignore", ".codex/hooks.json", ".codex/config.toml", "package.json", "lfw/install.json"]}
        blocked = subprocess.run(["bun", str(updated_cli), "update"], cwd=self.project, capture_output=True, text=True)
        self.assertNotEqual(blocked.returncode, 0)
        self.assertIn("Update failed  TOML_ARRAY_COMMENT", blocked.stderr)
        self.assertIn("Move the comment outside the array", blocked.stderr)
        self.assertNotIn("배열 안에 주석", blocked.stderr)
        self.assertIn("harness-state.enabled_tools 배열 안에 주석이 있음", (self.project / "loomforwork-install.log").read_text())
        for name, content in before.items():
            self.assertEqual((self.project / name).read_bytes(), content)
        (codex / "config.toml").write_text(config_with_comment.replace(" # user comment", ""))
        result = subprocess.run(["bun", str(updated_cli), "update"], cwd=self.project, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("User guidance", (self.project / "AGENTS.md").read_text())
        self.assertIn("New release guidance", (self.project / "AGENTS.md").read_text())
        self.assertIn("dist/", (self.project / ".gitignore").read_text())
        self.assertIn("/new-harness-cache/", (self.project / ".gitignore").read_text())
        hooks = json.loads((codex / "hooks.json").read_text())
        self.assertEqual(hooks["hooks"]["PostToolUse"][1]["hooks"][0]["command"], "echo user")
        self.assertEqual(hooks["hooks"]["PostToolUse"][0]["hooks"][0]["timeout"], 25)
        config = tomllib.loads((codex / "config.toml").read_text())
        self.assertEqual(config["mcp_servers"]["user"]["command"], "echo")
        self.assertEqual(config["mcp_servers"]["harness-state"]["tool_timeout_sec"], 45)
        self.assertEqual(config["mcp_servers"]["harness-state"]["enabled_tools"][-1], "new_tool")
        package = json.loads((self.project / "package.json").read_text())
        self.assertEqual(package["scripts"]["test"], "echo user")
        self.assertEqual(package["scripts"]["verify:install"], "lfw/bin/harness-verify-install-v2")
        record = json.loads((self.project / "lfw/install.json").read_text())
        self.assertEqual(record["harness_version"], "0.2.0-test")
        self.assertEqual(record["shared_hashes"][".codex/config.toml"]["harness-state"],
                         "sha256:" + hashlib.sha256(json.dumps(config["mcp_servers"]["harness-state"],
                         sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest())

    def test_mcp_name_collision_changes_nothing(self) -> None:
        codex = self.project / ".codex"
        codex.mkdir()
        original = '[mcp_servers.harness-state]\ncommand = "other"\n'
        (codex / "config.toml").write_text(original)

        result = self.install()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Installation failed  CONFIG_COLLISION", result.stderr)
        self.assertIn("harness-state or harness-memory in .codex/config.toml", result.stderr)
        self.assertIn("이미 있습니다", (self.project / "loomforwork-install.log").read_text())
        self.assertEqual((codex / "config.toml").read_text(), original)
        self.assertFalse((self.project / "lfw").exists())
        self.assertFalse((self.project / ".git").exists())


if __name__ == "__main__":
    unittest.main()
