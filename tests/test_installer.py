"""Black-box installer checks against disposable local projects."""

import json
import hashlib
import shutil
import subprocess
import tempfile
import tomllib
import unittest
from pathlib import Path


CLI = Path(__file__).resolve().parents[1] / "installer" / "cli.ts"
SOURCE = CLI.parent.parent


@unittest.skipUnless(shutil.which("bun") and shutil.which("uv") and shutil.which("fzf"), "installer prerequisites")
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
            "format_version": 1, "compatible_from": ["0.1.0"]}))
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
