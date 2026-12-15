import { expect, test } from "bun:test";
import { renderUninstallPreview } from "../installer/uninstall-preview.ts";
import type { Plan } from "../installer/uninstall-plan.ts";

test("summarizes large trees and keeps setting selectors visible when uninstall can proceed", () => {
  const plan: Plan = {
    remove: [
      ...Array.from({ length: 40 }, (_, index) => ({ path: `lfw/bin/tool-${index}` })),
      { path: "lfw/.venv" },
      { path: "lfw/bin", onlyIfEmpty: true },
      { path: ".codex/hooks.json", selection: ["hooks", "Stop", 0] },
    ],
    preserve: ["/sample/.git/harness-data", "lfw/keep.txt"],
    skipped: [],
    blocked: [],
  };

  const result = renderUninstallPreview(plan, 0, "/sample", 40, true);
  expect(result).toContain("To remove  43");
  expect(result).toContain("Preserved  2");
  expect(result).not.toMatch(/Blocked\s+\d/);
  expect(result).toContain("… 36 more");
  expect(result).not.toContain("tool-39");
  expect(result).toContain(".venv/");
  expect(result).toContain(".codex/hooks.json\n");
  expect(result).toContain("hooks.Stop.0");
  expect(result).toContain("Directory cleanup (only if empty)");
  expect(result).toContain(".git/harness-data/");
  expect(result).toEndWith("ⓘ Preview complete. No changes were made.");
});

test("styles the headings and tree connectors without styling paths", () => {
  const plan: Plan = {
    remove: [{ path: "lfw/bin/harness-stop" }, { path: "lfw/bin", onlyIfEmpty: true }],
    preserve: ["keep.txt"],
    skipped: ["package.json: user script"],
    blocked: [],
  };

  const styled = renderUninstallPreview(plan, 0, "/sample", 80, true, true);
  const divider = "─".repeat(56);
  expect(styled).toStartWith(`\n\n${divider}\n\n\x1b[1mloomforwork\x1b[22m \x1b[2m/ Uninstall\x1b[22m`);
  expect(styled).toContain("\x1b[31mTo remove\x1b[39m");
  expect(styled).toContain("\x1b[32mPreserved\x1b[39m");
  expect(styled).toContain("\x1b[90mSkipped\x1b[39m");
  expect(styled).toContain("\x1b[31m    2\x1b[39m");
  expect(styled).toContain("\x1b[32m    1\x1b[39m");
  expect(styled).toContain("\x1b[90m    1\x1b[39m");
  expect(styled).toContain("\x1b[1mStandard uninstall preview\x1b[22m");
  expect(styled).toContain("\x1b[31m− Planned removals\x1b[39m");
  expect(styled).toContain("\x1b[32m✓ Preserved\x1b[39m");
  expect(styled).toContain("\x1b[90m○ Skipped\x1b[39m");
  expect(styled).toContain("\x1b[2m      └──\x1b[22m harness-stop");
  expect(styled).toContain("Directory cleanup \x1b[2m(only if empty)\x1b[22m");
  expect(styled).toEndWith("\x1b[2mⓘ Preview complete. No changes were made.\x1b[22m");

  const plain = renderUninstallPreview(plan, 0, "/sample", 80, true, false);
  expect(styled.replace(/\x1b\[\d+m/g, "")).toBe(plain);
});

test("omits the blocker section and count when uninstall can proceed", () => {
  const plan: Plan = { remove: [], preserve: [], skipped: [], blocked: [] };
  const result = renderUninstallPreview(plan, 0, "/sample", 80, false);
  expect(result).not.toContain("Blocked");
  expect(result).not.toContain("cannot be uninstalled");
});

test("keeps the overview and reason visible without the trees when uninstall is blocked", () => {
  const plan: Plan = {
    remove: [{ path: "lfw/bin/remove-me" }],
    preserve: ["lfw/keep.txt", "lfw/bin/harness-stop"],
    skipped: ["package.json: user script"],
    blocked: [{
      path: "lfw/bin/harness-stop",
      message: "lfw/bin/harness-stop: The managed file is missing or has been modified.",
    }],
  };

  const result = renderUninstallPreview(plan, 0, "/sample", 40, true, true);
  expect(result).toContain("\x1b[31mTo remove\x1b[39m  \x1b[31m1\x1b[39m");
  expect(result).toContain("\x1b[32mPreserved\x1b[39m  \x1b[32m1\x1b[39m");
  expect(result).toContain("\x1b[90mSkipped\x1b[39m    \x1b[90m1\x1b[39m");
  expect(result).toContain("\x1b[33m! LoomForWork cannot be uninstalled\x1b[39m");
  expect(result).toContain("These issues prevent the entire uninstall. No files will be removed.");
  expect(result).toContain("  \x1b[90mlfw/bin/harness-stop\x1b[39m\n");
  expect(result).toContain("\x1b[22m The managed file is missing or has been modified.");
  expect(result).not.toContain("Planned removals");
  expect(result).not.toContain("✓ Preserved");
  expect(result).not.toContain("○ Skipped");
  expect(result).not.toContain("remove-me");
  expect(result).not.toContain("keep.txt");
  expect(result).not.toContain("package.json");
  expect(result).toContain("→ Try Force uninstall to proceed.\n  Shared data will be preserved.");
  for (const mode of [1, 2] as const) {
    expect(renderUninstallPreview(plan, mode, "/sample", 40, true)).not.toContain("Try Force uninstall");
  }
});
