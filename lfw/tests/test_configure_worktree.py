"""Tests for the worktree MCP path setup command shipped with the Harness."""

import hashlib
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path


SCRIPT = Path(__file__).resolve().parents[1] / "bin/harness-configure-worktree"


class ConfigureWorktreeTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory(prefix="lfw-worktree-test-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        (self.root / "lfw/bin").mkdir(parents=True)
        (self.root / ".codex").mkdir()
        shutil.copy2(SCRIPT, self.root / "lfw/bin/harness-configure-worktree")
        self.config = self.root / ".codex/config.toml"

    def run_script(self) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["python3", str(self.root / "lfw/bin/harness-configure-worktree")],
            cwd=self.root, capture_output=True, text=True,
        )

    def test_changes_only_harness_paths_and_is_repeatable(self) -> None:
        self.config.write_text(
            '[mcp_servers.other]\ncwd = "/keep/me"\n\n'
            '[mcp_servers.harness-state]\ncwd = "/old/one"\n\n'
            '[mcp_servers.harness-memory]\ncwd = "/old/two"\n'
        )
        first = self.run_script()
        self.assertEqual(first.returncode, 0, first.stderr)
        updated = self.config.read_text()
        self.assertEqual(updated.count(f'cwd = "{self.root}/lfw"'), 2)
        self.assertIn('cwd = "/keep/me"', updated)
        second = self.run_script()
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(self.config.read_text(), updated)

    def test_missing_harness_setting_does_not_change_file(self) -> None:
        original = '[mcp_servers.harness-state]\ncwd = "/old/one"\n'
        self.config.write_text(original)
        result = self.run_script()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.config.read_text(), original)


    @unittest.skipUnless(shutil.which("bun"), "Bun parses the installed MCP configuration")
    def test_installed_baseline_changes_only_after_verification(self) -> None:
        hasher = self.root / "lfw/src/harness/settings-hash.mjs"
        hasher.parent.mkdir(parents=True)
        shutil.copy2(SCRIPT.parents[1] / "src/harness/settings-hash.mjs", hasher)
        servers = ("harness-state", "harness-memory")

        def fingerprints(cwd: str) -> dict[str, str]:
            encoded = json.dumps({"cwd": cwd, "tool_timeout_sec": 30},
                                 ensure_ascii=False, separators=(",", ":")).encode()
            digest = hashlib.sha256(encoded).hexdigest()
            return dict.fromkeys(servers, f"sha256:{digest}")

        old_cwd = "/original/worktree/lfw"
        self.config.write_text("\n".join(
            f'[mcp_servers.{name}]\ncwd = "{old_cwd}"\ntool_timeout_sec = 30\n' for name in servers
        ))
        record = self.root / "lfw/install.json"
        original = {"shared_hashes": {".codex/config.toml": fingerprints(old_cwd),
                                      "AGENTS.md": "unchanged"}}
        record.write_text(json.dumps(original))
        result = self.run_script()
        self.assertEqual(result.returncode, 0, result.stderr)
        expected = fingerprints(str(self.root / "lfw"))
        self.assertEqual(json.loads(record.read_text())["shared_hashes"],
                         {".codex/config.toml": expected, "AGENTS.md": "unchanged"})

        self.config.write_text(self.config.read_text().replace("tool_timeout_sec = 30",
                                                               "tool_timeout_sec = 31", 1))
        before = self.config.read_bytes(), record.read_bytes()
        rejected = self.run_script()
        self.assertNotEqual(rejected.returncode, 0)
        self.assertIn("설정이 설치 기록과 다릅니다", rejected.stderr)
        self.assertEqual((self.config.read_bytes(), record.read_bytes()), before)


if __name__ == "__main__":
    unittest.main()
