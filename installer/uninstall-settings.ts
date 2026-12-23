import { readFileSync } from "node:fs";
import { join } from "node:path";
import { applyEdits, modify } from "jsonc-parser";
import { contentHash } from "./shared-update.mjs";
import type { Plan, Target } from "./uninstall-plan.ts";

export type SettingsEdit = { path: string; original: string; replacement: string };

function stripTomlServers(source: string, names: string[]): string {
  const original = Bun.TOML.parse(source) as any;
  for (const name of names) delete original.mcp_servers[name];
  // Remove only explicit MCP table sections. Check the re-parsed result so
  // unusual TOML syntax cannot silently alter a neighbouring user table.
  const headers = [...source.matchAll(/^\s*\[([^\r\n]+)\][ \t]*(?:#.*)?(?=\r?$)/gm)]
    .map(match => ({ start: match.index + match[0].search(/\[/), key: match[1].trim() }));
  let replacement = source;
  for (let index = headers.length - 1; index >= 0; index--) {
    const { start, key } = headers[index];
    const name = names.find(name => [name, `"${name}"`, `'${name}'`].some(part =>
      key === `mcp_servers.${part}` || key.startsWith(`mcp_servers.${part}.`)));
    if (!name) continue;
    const limit = headers[index + 1]?.start ?? source.length;
    const section = source.slice(start, limit);
    const trailing = section.match(/(?:^[ \t]*(?:#[^\r\n]*)?\r?\n)+$/m);
    const end = trailing && trailing.index! + trailing[0].length === section.length
      ? start + trailing.index! : limit;
    replacement = replacement.slice(0, start) + replacement.slice(end);
  }
  const result = Bun.TOML.parse(replacement) as any;
  if (Object.keys(original.mcp_servers).length === 0 && !result.mcp_servers) delete original.mcp_servers;
  if (contentHash(result) !== contentHash(original)) {
    throw new Error("Cannot safely remove the LoomForWork server entries from .codex/config.toml.");
  }
  return replacement;
}

function stripJson(source: string, selections: NonNullable<Target["selection"]>[]): string {
  // Selectors describe the original JSON, so remove array indexes in reverse.
  for (const selection of selections.reverse()) {
    source = applyEdits(source, modify(source, selection, undefined, {}));
  }
  JSON.parse(source);
  return source;
}

export function planSettingsEdits(root: string, plan: Plan): SettingsEdit[] {
  const paths = new Set(plan.remove.filter(item => item.selection || item.range).map(item => item.path));
  const edits: SettingsEdit[] = [];
  for (const path of paths) {
    const original = readFileSync(join(root, path), "utf8");
    const targets = plan.remove.filter(item => item.path === path);
    const range = targets[0].range;
    const selections = targets.flatMap(item => item.selection ? [item.selection] : []);
    let replacement;
    if (range) replacement = original.slice(0, range[0]) + original.slice(range[1]);
    else if (path === ".codex/config.toml") replacement = stripTomlServers(original, selections.map(item => String(item[1])));
    else replacement = stripJson(original, selections);
    edits.push({ path, original, replacement });
  }
  return edits;
}
