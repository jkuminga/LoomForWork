import assert from "node:assert/strict";
import { mkdtempSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import { parse } from "@rainbowatcher/toml-edit-js";
import { hashesFor, planSharedUpdate } from "../installer/shared-update.mjs";

function fixture(tools = ["a", "b", "c"]) {
  const root = mkdtempSync(join(tmpdir(), "lfw-array-update-"));
  mkdirSync(join(root, ".codex"));
  const desired = {
    "AGENTS.md": "guidance",
    ".gitignore": "cache/",
    ".codex/hooks.json": {},
    ".codex/config.toml": { "harness-state": { command: "uv", enabled_tools: tools } },
    "package.json": {},
  };
  const originals = {
    "AGENTS.md": "<!-- lfw:start -->\nguidance\n<!-- lfw:end -->\n",
    ".gitignore": "# lfw:start\ncache/\n# lfw:end\n",
    ".codex/hooks.json": '{"hooks":{}}\n',
    ".codex/config.toml": '# User settings\nmodel = "user-model"\n\n[mcp_servers.harness-state]\ncommand = "uv"\nenabled_tools = ["a", "b", "c"] # Keep trailing comment\n\n# User server\n[mcp_servers.custom]\ncommand = "custom-command"\n',
    "package.json": '{"scripts":{}}\n',
  };
  for (const [path, text] of Object.entries(originals)) writeFileSync(join(root, path), text);
  return { root, desired, baseline: hashesFor(desired), originals };
}

for (const [name, tools] of [
  ["middle insertion", ["a", "new-tool", "b", "c"]],
  ["reordering", ["c", "a", "b"]],
  ["removal", ["a", "c"]],
  ["empty list", []],
]) {
  test(`replace verified managed arrays with ${name}`, () => {
    const { root, desired, baseline, originals } = fixture();
    desired[".codex/config.toml"]["harness-state"].enabled_tools = tools;
    const { results } = planSharedUpdate(root, baseline, desired);
    const text = results[".codex/config.toml"];
    const parsed = parse(text);
    assert.deepEqual(parsed.mcp_servers["harness-state"].enabled_tools, tools);
    assert.equal(parsed.model, "user-model");
    assert.equal(parsed.mcp_servers.custom.command, "custom-command");
    assert(text.includes("# Keep trailing comment"));
    assert(text.includes("# User server"));
    assert.equal(readFileSync(join(root, ".codex/config.toml"), "utf8"), originals[".codex/config.toml"]);
    assert.equal(hashesFor(desired)[".codex/config.toml"]["harness-state"],
      hashesFor({ ...desired, ".codex/config.toml": { "harness-state": parsed.mcp_servers["harness-state"] } })[".codex/config.toml"]["harness-state"]);
  });
}

test("reject user changes to a managed array before replacement", () => {
  const { root, desired, baseline, originals } = fixture();
  desired[".codex/config.toml"]["harness-state"].enabled_tools = ["a", "new-tool", "b", "c"];
  const changed = originals[".codex/config.toml"].replace('["a", "b", "c"]', '["a", "user-tool", "b", "c"]');
  writeFileSync(join(root, ".codex/config.toml"), changed);
  assert.throws(() => planSharedUpdate(root, baseline, desired), { code: "SHARED_CONFLICT" });
  assert.equal(readFileSync(join(root, ".codex/config.toml"), "utf8"), changed);
});

test("add a managed array that did not exist in the installed version", () => {
  const { root, desired, baseline } = fixture();
  desired[".codex/config.toml"]["harness-state"].env_vars = ["HARNESS_STATE_DB", "HARNESS_AUTO_RUN_REQUEST_ID"];
  const { results } = planSharedUpdate(root, baseline, desired);
  const parsed = parse(results[".codex/config.toml"]);
  assert.deepEqual(parsed.mcp_servers["harness-state"].env_vars, ["HARNESS_STATE_DB", "HARNESS_AUTO_RUN_REQUEST_ID"]);
  assert.equal(parsed.mcp_servers.custom.command, "custom-command");
});

test("preserve the guard against discarding comments inside managed arrays", () => {
  const { root, desired, baseline, originals } = fixture();
  desired[".codex/config.toml"]["harness-state"].enabled_tools = ["c", "b", "a"];
  const commented = originals[".codex/config.toml"].replace('["a", "b", "c"]', '[\n"a", # User explanation\n"b", "c"\n]');
  writeFileSync(join(root, ".codex/config.toml"), commented);
  assert.throws(() => planSharedUpdate(root, baseline, desired), { code: "TOML_ARRAY_COMMENT" });
  assert.equal(readFileSync(join(root, ".codex/config.toml"), "utf8"), commented);
});
