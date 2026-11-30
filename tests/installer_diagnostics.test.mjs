import { test } from "bun:test";
import assert from "node:assert/strict";
import { mkdtempSync, readFileSync, statSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { InstallerError, recordCommand, recordStage, renderFailure, saveLog } from "../installer/diagnostics.mjs";

test("known conflicts show English cause and resolution while the log keeps the original error", () => {
  const root = mkdtempSync(join(tmpdir(), "lfw-diagnostics-test-"));
  recordStage("Plan shared project files");
  const error = new InstallerError("CONFIG_COLLISION", { path: "package.json", item: "scripts.console" },
    "package.json에 이미 다른 console 스크립트가 있습니다.");
  const log = saveLog(root, "install", error);
  const output = renderFailure(error, "install", log, false);
  assert.match(output, /Installation failed  CONFIG_COLLISION/);
  assert.match(output, /Cause\nscripts\.console in package\.json conflicts/);
  assert.match(output, /Resolution\nCheck the existing setting before retrying/);
  assert.match(output, /Log file\n/);
  assert(!output.includes("이미 다른"));
  assert(readFileSync(log, "utf8").includes("이미 다른 console 스크립트"));
  assert.equal(statSync(log).mode & 0o777, 0o600);
});

test("unexpected errors use the agreed fallback without exposing raw details", () => {
  const error = new Error("private raw detail");
  const output = renderFailure(error, "update", "/project/loomforwork-install.log", false);
  assert.match(output, /Update failed  UNEXPECTED_ERROR/);
  assert.match(output, /The installer encountered an unexpected error/);
  assert.match(output, /See the log file for details/);
  assert(!output.includes("private raw detail"));
});

test("known unsupported changes omit an uncertain resolution", () => {
  const error = new InstallerError("UNSUPPORTED_CHANGE", { path: ".codex/config.toml", item: "harness-state.enabled_tools" });
  const output = renderFailure(error, "update", "/project/loomforwork-install.log", false);
  assert.match(output, /requested change to harness-state.enabled_tools/);
  assert(!output.includes("Resolution\n"));
});

test("permission errors use their code and path, and command output stays in the log", () => {
  const root = mkdtempSync(join(tmpdir(), "lfw-diagnostics-test-"));
  const error = Object.assign(new Error("EACCES raw detail"), { code: "EACCES", path: "/project/.codex" });
  recordCommand("uv", ["sync", "--locked"], root, { status: 1, signal: null, stdout: "stdout detail", stderr: "stderr detail" });
  const log = saveLog(root, "install", error);
  const output = renderFailure(error, "install", log, false);
  assert.match(output, /Installation failed  EACCES/);
  assert.match(output, /could not access \/project\/\.codex because permission was denied/);
  assert.match(output, /Check the permissions for that path/);
  assert(!output.includes("EACCES raw detail"));
  assert(readFileSync(log, "utf8").includes("stdout detail"));
  assert(readFileSync(log, "utf8").includes("stderr detail"));
});

test("logging falls back to a temporary directory when the project cannot hold a log", () => {
  const log = saveLog("/dev/null", "install", new Error("test failure"));
  assert(log && log.startsWith(tmpdir()));
  assert(readFileSync(log, "utf8").includes("test failure"));
});

test("interactive output uses a dark box with red title and blue log path", () => {
  const error = new InstallerError("CONFIG_COLLISION", { path: "package.json", item: "scripts.console" });
  const output = renderFailure(error, "install", "/project/loomforwork-install.log", true);
  assert.match(output, /┌─/);
  assert.match(output, /\x1b\[48;2;20;22;24m/);
  assert.match(output, /\x1b\[31m✖ Installation failed/);
  assert.match(output, /\x1b\[34m/);
  assert.match(output, /└─/);
});
