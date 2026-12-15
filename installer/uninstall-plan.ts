import { spawnSync } from "node:child_process";
import { lstatSync, readFileSync, readdirSync } from "node:fs";
import { basename, dirname, isAbsolute, join, relative, resolve, sep } from "node:path";
import { contentHash, markedParts } from "./shared-update.mjs";
import { requireDatabasesIdle } from "./database-update.ts";
import legacySkills from "./legacy-uninstall-skills.json";
import type { RemovalMode } from "./uninstall-menu.ts";
import type { InstallRecord } from "./main.ts";

export const dependencyDirectories = ["lfw/.venv", "lfw/vendor/memory-graph/ts/node_modules"] as const;
export type Target = { path: string; selection?: (string | number)[]; range?: [number, number]; onlyIfEmpty?: true };
type Blocker = { message: string; path?: string };
export type Plan = { remove: Target[]; preserve: string[]; skipped: string[]; blocked: Blocker[] };
type DesiredShared = Record<string, any>;

export function inspect(root: string, path: string) {
  const parts = path.split(sep);
  if (isAbsolute(path) || parts.some(part => !part || part === "." || part === "..")) {
    throw new Error(`Unsafe installation path: ${path}`);
  }
  let current = root;
  let entry;
  for (const part of parts) {
    current = join(current, part);
    entry = lstatSync(current, { throwIfNoEntry: false });
    if (entry?.isSymbolicLink()) throw new Error(`Cannot remove a path that passes through a symbolic link: ${current}`);
    if (!entry) return;
  }
  return entry;
}

function read(root: string, path: string) {
  const entry = inspect(root, path);
  if (!entry?.isFile()) throw new Error(`Cannot verify file: ${path}`);
  return readFileSync(join(root, path), "utf8");
}

function referencesHarness(value: unknown, root: string): boolean {
  if (typeof value !== "string") return false;
  const absolute = join(root, "lfw");
  const index = value.indexOf(absolute);
  if (index >= 0 && /^(?:[\/\s"';&|)]|$)/.test(value.slice(index + absolute.length))) return true;
  return /(?:^|[\s"'=;(&|])(?:\.\/)?lfw(?:[\/\s"';&|)]|$)|\)\/lfw(?:\/|$)/.test(value);
}

function isHarnessCommand(value: unknown, expected: string, root: string): boolean {
  if (typeof value !== "string") return false;
  const command = value.trim();
  const path = expected.match(/lfw\/bin\/[\w-]+/)?.[0];
  if (command === expected) return true;
  if (!path) return false;
  return [path, `./${path}`, join(root, path)].some(candidate =>
    command === candidate || command === `"${candidate}"` || command === `'${candidate}'`);
}

function activeRuns(database: string): string {
  // Query a disposable copy so SQLite cannot create journal sidecars in the project.
  const script = `
import pathlib, shutil, sqlite3, sys, tempfile
from contextlib import closing
source = pathlib.Path(sys.argv[1])
if source.exists():
    with tempfile.TemporaryDirectory() as directory:
        for suffix in ("", "-wal", "-journal"):
            path = source.with_name(source.name + suffix)
            if path.exists():
                shutil.copyfile(path, pathlib.Path(directory) / path.name)
        with closing(sqlite3.connect(pathlib.Path(directory) / source.name)) as db:
            print(", ".join(row[0] for row in db.execute("SELECT id FROM runs WHERE status = 'running'")))
`;
  const result = spawnSync("python3", ["-c", script, database], { encoding: "utf8", timeout: 10000 });
  if (result.status !== 0) throw new Error("Cannot check the shared state database for active runs.");
  return result.stdout.trim();
}

export function planUninstall(input: {
  root: string; common: string; worktrees: string[]; mode: RemovalMode;
  record: InstallRecord; desired: DesiredShared; legacyBaseline?: InstallRecord["shared_hashes"];
  hash: (path: string) => string; directoryHash: (path: string) => string;
  files: (path: string) => string[];
}): Plan {
  const { root, common, worktrees, mode, record, desired } = input;
  const normal = mode === 0;
  // Both published releases shipped the same skill paths and dependency directories.
  const legacy = ["0.1.0", "0.2.0"].includes(record.harness_version);
  const baseline = record.shared_hashes ?? input.legacyBaseline;
  const plan: Plan = { remove: [], preserve: [], skipped: [], blocked: [] };
  const block = (message: string, path?: string) => plan.blocked.push({ message, path });
  const decline = (message: string, path?: string) =>
    normal ? block(message, path) : plan.skipped.push(message);
  const add = (path: string, selection?: Target["selection"]) => plan.remove.push({ path, selection });
  const check = (path: string, action: () => void) => {
    try { action(); } catch (error) {
      block(`${path}: ${error instanceof Error ? error.message : String(error)}`, path);
    }
  };

  if (normal && !baseline) block("The installation record has no baseline hashes for shared settings.");
  for (const [path, expected] of Object.entries(record.managed_files)) {
    const target = `lfw/${path}`;
    check(target, () => {
      if (path === "install.json" || path === "") throw new Error("Invalid managed file.");
      const entry = inspect(root, target);
      if (!entry?.isFile() || (normal && input.hash(join(root, target)) !== expected)) {
        decline(`${target}: The managed file is missing or has been modified.`, target);
      } else add(target);
    });
  }

  for (const [skill, expected] of Object.entries(record.installed_skills)) {
    const target = `.agents/skills/${skill}`;
    check(target, () => {
      if (!skill || skill.includes(sep) || !inspect(root, target)?.isDirectory()) {
        decline(`${target}: The installed skill is missing.`, target);
        return;
      }
      const listed = record.installed_skill_files?.[skill] ??
        (legacy ? legacySkills[skill as keyof typeof legacySkills] : undefined);
      let unchanged = false;
      try { unchanged = input.directoryHash(join(root, target)) === expected; }
      catch (error) { if (normal) throw error; }
      if (normal && !unchanged) {
        decline(`${target}: The skill has changed since installation.`, target);
        return;
      }
      const ownedFiles = listed ?? (unchanged ? input.files(join(root, target)) : undefined);
      if (ownedFiles) {
        for (const file of ownedFiles) {
          const path = `${target}/${file}`;
          const entry = inspect(root, path);
          if (entry?.isFile()) add(path);
          else if (entry) decline(`${path}: The path is not a regular file.`, path);
        }
      } else {
        decline(`${target}: Cannot identify which files belong to the installed skill.`, target);
      }
    });
  }

  for (const path of dependencyDirectories) check(path, () => {
    const entry = inspect(root, path);
    if (!entry) return;
    if (entry.isDirectory() && (record.dependency_directories?.includes(path) ||
        (legacy && !record.dependency_directories))) add(path);
    else decline(`${path}: Cannot verify that this dependency directory belongs to LoomForWork.`, path);
  });

  for (const path of ["AGENTS.md", ".gitignore"] as const) check(path, () => {
    if (!inspect(root, path)) { decline(`${path}: The file is missing.`); return; }
    const source = read(root, path);
    let part;
    try { part = markedParts(source, path); }
    catch { decline(`${path}: Cannot identify the LoomForWork section.`); return; }
    if (normal && contentHash(part.content) !== baseline?.[path]) {
      decline(`${path}: The LoomForWork section has been modified.`);
      return;
    }
    const start = path === "AGENTS.md" ? "<!-- lfw:start -->" : "# lfw:start";
    const end = path === "AGENTS.md" ? "<!-- lfw:end -->" : "# lfw:end";
    const from = part.from - start.length - 1;
    const to = part.to + end.length + 1;
    if ((from > 0 && source[from - 1] !== "\n") || (to < source.length && source[to] !== "\n")) {
      decline(`${path}: The LoomForWork section markers must be on separate lines.`);
      return;
    }
    plan.remove.push({ path, range: [from, source[to] === "\n" ? to + 1 : to] });
  });

  const hooksPath = ".codex/hooks.json";
  check(hooksPath, () => {
    if (!inspect(root, hooksPath)) { if (normal) decline(`${hooksPath}: The file is missing.`); return; }
    const data = JSON.parse(read(root, hooksPath)).hooks;
    if (!data || typeof data !== "object" || Array.isArray(data)) throw new Error("Cannot read the hook configuration.");
    const seen = new Set<string>();
    for (const [event, groups] of Object.entries(data)) {
      if (!Array.isArray(groups)) throw new Error(`${event}: Invalid hook group array.`);
      const expected = Object.hasOwn(desired[hooksPath], event) ? desired[hooksPath][event]?.hooks[0]?.command : undefined;
      for (const [index, group] of groups.entries()) {
        if (!Array.isArray(group?.hooks)) throw new Error(`${event}[${index}]: Invalid hook array.`);
        const found: number[] = [];
        for (const [number, hook] of group.hooks.entries()) {
          const command = hook?.command;
          if (expected && hook?.type === "command" && isHarnessCommand(command, expected, root)) found.push(number);
          else if (referencesHarness(command, root)) {
            block(`${hooksPath} ${event}[${index}].hooks[${number}]: This hook mixes LoomForWork and user commands that cannot be separated safely.`);
          }
        }
        if (!found.length) continue;
        if (normal && (seen.has(event) || contentHash(group) !== baseline?.[hooksPath]?.[event])) {
          decline(`${hooksPath} ${event}: The hook group has been modified or appears more than once.`);
        } else if (found.length === group.hooks.length) add(hooksPath, ["hooks", event, index]);
        else for (const number of found) add(hooksPath, ["hooks", event, index, "hooks", number]);
        seen.add(event);
      }
    }
    if (normal) for (const event of Object.keys(baseline?.[hooksPath] ?? {})) {
      if (!seen.has(event)) decline(`${hooksPath} ${event}: The recorded LoomForWork hook is missing.`);
    }
  });

  const configPath = ".codex/config.toml";
  check(configPath, () => {
    if (!inspect(root, configPath)) { if (normal) decline(`${configPath}: The file is missing.`); return; }
    const servers = (Bun.TOML.parse(read(root, configPath)) as any).mcp_servers ?? {};
    if (typeof servers !== "object" || Array.isArray(servers)) throw new Error("Cannot read the MCP server configuration.");
    for (const [name, server] of Object.entries(servers) as [string, any][]) {
      const expected = Object.hasOwn(desired[configPath], name) ? desired[configPath][name] : undefined;
      const owned = expected && server?.command === expected.command &&
        JSON.stringify(server.args) === JSON.stringify(expected.args) &&
        typeof server.cwd === "string" && resolve(root, server.cwd) === join(root, "lfw");
      const hashed = input.legacyBaseline && owned ? { ...server, cwd: "__LFW_CWD__" } : server;
      if (owned && (!normal || contentHash(hashed) === baseline?.[configPath]?.[name])) {
        add(configPath, ["mcp_servers", name]);
      } else if ([server?.cwd, server?.command, ...(Array.isArray(server?.args) ? server.args : [])]
        .some(value => referencesHarness(value, root))) {
        block(`${configPath} ${name}: This MCP server still references lfw/, which is scheduled for removal.`);
      } else if (expected) decline(`${configPath} ${name}: Cannot verify that this MCP server belongs to LoomForWork.`);
    }
    if (normal) for (const name of Object.keys(baseline?.[configPath] ?? {})) {
      if (!Object.hasOwn(servers, name)) decline(`${configPath} ${name}: The recorded MCP server is missing.`);
    }
  });

  const packagePath = "package.json";
  check(packagePath, () => {
    if (!inspect(root, packagePath)) { if (normal) decline(`${packagePath}: The file is missing.`); return; }
    let scripts: Record<string, unknown>;
    try {
      const parsed = JSON.parse(read(root, packagePath));
      scripts = parsed.scripts ?? {};
      if (!parsed || typeof parsed !== "object" || Array.isArray(parsed) ||
          typeof scripts !== "object" || Array.isArray(scripts)) throw new Error("invalid scripts");
    } catch {
      decline(`${packagePath}: The file will be kept because its scripts could not be read.`);
      return;
    }
    for (const [name, command] of Object.entries(scripts)) {
      const expected = Object.hasOwn(desired[packagePath], name) ? desired[packagePath][name] : undefined;
      if (expected && isHarnessCommand(command, expected, root) &&
          (!normal || contentHash(command) === baseline?.[packagePath]?.[name])) {
        add(packagePath, ["scripts", name]);
      } else if (expected || referencesHarness(command, root)) {
        decline(`${packagePath} scripts.${name}: This script will be kept.${referencesHarness(command, root) ? " It may fail when run after uninstall." : ""}`);
      }
    }
    if (normal) for (const name of Object.keys(baseline?.[packagePath] ?? {})) {
      if (!Object.hasOwn(scripts, name)) decline(`${packagePath} scripts.${name}: The recorded script is missing.`);
    }
  });

  check("Shared LoomForWork data", () => {
    const data = join(common, "harness-data");
    if (inspect(common, "harness-data/schema-update-pending.json")) {
      block("A shared database update or recovery is pending.");
    }
    if (mode !== 2) { plan.preserve.push(data); return; }
    for (const path of worktrees) {
      if (resolve(path) !== root && inspect(path, "lfw/install.json")) {
        block(`LoomForWork is installed in another worktree: ${path}`);
      }
    }
    const entry = inspect(common, "harness-data");
    if (!entry) return;
    if (!entry.isDirectory()) throw new Error("The shared LoomForWork data path is not a directory.");
    for (const name of ["state.db", "memorygraph.db"]) inspect(data, name);
    requireDatabasesIdle(data, worktrees);
    const active = activeRuns(join(data, "state.db"));
    if (active) block(`Active runs: ${active}`);
    add(data);
  });

  add("lfw/install.json");
  const removing = new Set(plan.remove.filter(target => !target.selection && !target.range).map(target => target.path));
  const managedDirectories = new Set<string>();
  for (const path of removing) {
    for (let directory = dirname(path); directory === "lfw" || directory.startsWith(`lfw${sep}`);
      directory = dirname(directory)) managedDirectories.add(directory);
  }

  function isGeneratedFile(path: string): boolean {
    const name = basename(path);
    const directory = dirname(path);
    if (name === ".DS_Store") return managedDirectories.has(directory);
    if (basename(directory) !== "__pycache__") return false;
    const bytecode = name.match(/^(.+)\.(?:cpython|pypy)-[0-9]+[a-z]*(?:\.opt-[0-9]+)?\.pyc$/);
    return Boolean(bytecode && removing.has(join(dirname(directory), `${bytecode[1]}.py`)));
  }

  function hasPreservedFiles(path: string): boolean {
    if (removing.has(path)) return false;
    const entry = lstatSync(join(root, path), { throwIfNoEntry: false });
    if (!entry) return false;
    if (!entry.isDirectory()) {
      if (entry.isFile() && isGeneratedFile(path)) {
        add(path);
        return false;
      }
      plan.preserve.push(path);
      return true;
    }
    const children = readdirSync(join(root, path)).sort().map(file => hasPreservedFiles(join(path, file)));
    if (children.some(Boolean)) return true;
    if (children.length === 0 && path !== "lfw/runtime" && path !== "lfw/runtime/selections") {
      plan.preserve.push(path);
      return true;
    }
    plan.remove.push({ path, onlyIfEmpty: true });
    return false;
  }
  check("Preserved files", () => {
    hasPreservedFiles("lfw");
    if (inspect(root, ".agents/skills")?.isDirectory()) {
      for (const skill of Object.keys(record.installed_skills)) {
        if (skill && !skill.includes(sep) && skill !== "." && skill !== "..") hasPreservedFiles(`.agents/skills/${skill}`);
      }
    }
  });
  return plan;
}
