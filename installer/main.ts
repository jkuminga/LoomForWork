/** Install the packaged Harness into the current Git project. */
import { createHash } from "node:crypto";
import { spawnSync } from "node:child_process";
import { cpSync, existsSync, lstatSync, mkdirSync, mkdtempSync, readFileSync, readdirSync, renameSync, rmSync, statSync, unlinkSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join, relative, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { contentHash, hashesFor, markedContent, planSharedUpdate } from "./shared-update.mjs";
import { InstallerError, recordCommand, recordStage } from "./diagnostics.mjs";

import { backupDatabases, checkSchemas, copyDatabase, names, publishManifest, requireDatabasesIdle,
  requireNoPendingUpdate, stageMigration, verifyTargetDatabases, writeAtomic, type DatabaseName } from "./database-update.ts";

import { chooseRemovalMode, confirmRemoval, type RemovalMode } from "./uninstall-menu.ts";
import { dependencyDirectories, planUninstall } from "./uninstall-plan.ts";
import { renderUninstallPreview } from "./uninstall-preview.ts";
import { planSettingsEdits } from "./uninstall-settings.ts";
import { applyUninstall, pendingUninstall, readUninstallJournal, recoverUninstall } from "./uninstall-transaction.ts";

export type InstallRecord = {
  format_version: 1;
  harness_version: string;
  integrations: string[];
  managed_files: Record<string, string>;
  installed_skills: Record<string, string>;
  installed_skill_files?: Record<string, string[]>;
  dependency_directories?: string[];
  shared_hashes: {
    "AGENTS.md": string;
    ".gitignore": string;
    ".codex/hooks.json": Record<string, string>;
    ".codex/config.toml": Record<string, string>;
    "package.json": Record<string, string>;
  };
};

const packageRoot = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const projectRoot = resolve(process.cwd());
const harnessSource = join(packageRoot, "lfw");
const harnessTarget = join(projectRoot, "lfw");
const recordPath = join(harnessTarget, "install.json");
const requiredSkills = ["work-start", "work-finish", "memory-finalize", "work-item-create", "mvp-to-prd", "verify-prd", "extract-features"];
const integrations = ["AGENTS.md", ".gitignore", ".codex/config.toml", ".codex/hooks.json", "package.json"];
const projectScriptNames = ["console", "verify:install", "worktree:setup"];
const packageScripts = JSON.parse(readFileSync(join(packageRoot, "package.json"), "utf8")).scripts;
const projectScripts: Record<string, string> = Object.fromEntries(projectScriptNames.map((name) =>
  [name, packageScripts[name]]));
const excludedNames = new Set([".DS_Store", ".venv", "node_modules", "__pycache__", "runtime", "install.json"]);

// Extracted from a clean install of the published loomforwork@0.1.0 package.
// MCP server cwd values use the installed template's __LFW_CWD__ placeholder.
const LEGACY_0_1_0_SHARED_HASHES: InstallRecord["shared_hashes"] = {
  "AGENTS.md": "sha256:3c2737e7332baee92be7af1068b5f7de52dca278e7f82e0199aedcea1220e37f",
  ".gitignore": "sha256:d8223145d1c54b7fd6df9c0248cbf670d61cd7a8a79ccb73bcc0fa50da7a8a17",
  ".codex/hooks.json": {
    "UserPromptSubmit": "sha256:b0486c2194e58d344a79a65d2501ddc84e42c5f33cfad85ac798ea30e0658d51",
    "PostToolUse": "sha256:72f7a1bcd5a5486132ade73ffd2301a4b3cb5579c2996662f19f406b1598d0b9",
    "Stop": "sha256:1c9b68d49e2bd47996653f7b1d77a699370645a2223d024ceaeb21ee33a0bfa4"
  },
  ".codex/config.toml": {
    "harness-state": "sha256:b32063172ec90baabedb3872e673f8b4c721940c9d72cd660617aa7f9cf35167",
    "harness-memory": "sha256:4129ad0b0d73e24dfe67e059e27de47e68ceebc43ea6ecc43cf95b9979c94129"
  },
  "package.json": {
    "console": "sha256:3b3ea68f93d5b96bbe3005382fea65338e9061dec1ed4e1b20808c1443177d8e",
    "verify:install": "sha256:a2bb0ccd135403e45a25a1eb3b05e34983c0d8d03430e946d7e9a00c2b3f13d0",
    "worktree:setup": "sha256:3ba12e8f44138d5d1d9ce382c9bb3ca60683ab2ff775d917e4d0e0e96d8869a0"
  }
};

function fail(message: string, code = "UNEXPECTED_ERROR", details: Record<string, string> = {}): never {
  throw new InstallerError(code, details, message);
}
function read(path: string): string { return readFileSync(path, "utf8"); }
function json(path: string): any { return JSON.parse(read(path)); }
function run(program: string, args: string[], cwd = projectRoot, failureCode = "COMMAND_FAILED", stage = `${program} ${args[0] ?? ""}`): string {
  recordStage(stage);
  const result = spawnSync(program, args, { cwd, encoding: "utf8", stdio: ["ignore", "pipe", "pipe"] });
  recordCommand(program, args, cwd, result);
  if (result.error || result.status !== 0) {
    throw new InstallerError(failureCode, { command: program, stage },
      `${program} ${args.join(" ")} failed: ${result.error?.message ?? result.stderr.trim()}`, result.error);
  }
  return result.stdout.trim();
}
function hash(path: string): string { return `sha256:${createHash("sha256").update(readFileSync(path)).digest("hex")}`; }
function files(root: string): string[] {
  const result: string[] = [];
  function visit(directory: string): void {
    for (const entry of readdirSync(directory, { withFileTypes: true })) {
      if (excludedNames.has(entry.name) || entry.name.endsWith(".pyc")) continue;
      const path = join(directory, entry.name);
      if (entry.isSymbolicLink()) fail(`심볼릭 링크는 배포 파일로 사용할 수 없습니다: ${path}`);
      if (entry.isDirectory()) visit(path);
      else if (entry.isFile()) result.push(relative(root, path));
    }
  }
  visit(root);
  return result.sort();
}
function directoryHash(root: string): string {
  const digest = createHash("sha256");
  for (const path of files(root)) {
    digest.update(path).update("\0").update(readFileSync(join(root, path))).update("\0");
  }
  return `sha256:${digest.digest("hex")}`;
}
function userFiles(root: string): string[] {
  const result: string[] = [];
  function visit(directory: string): void {
    for (const entry of readdirSync(directory, { withFileTypes: true })) {
      if (entry.name === ".venv" || entry.name === "node_modules" || entry.name === "__pycache__") continue;
      const path = join(directory, entry.name);
      if (entry.isDirectory()) visit(path);
      else if (entry.isFile()) result.push(relative(root, path));
    }
  }
  visit(root);
  return result;
}
function checkPrerequisites(): void {
  recordStage("Check prerequisites");
  if (process.platform !== "darwin") fail("첫 배포는 macOS만 지원합니다.", "UNSUPPORTED_PLATFORM");
  for (const command of ["git", "bun", "uv", "python3"]) {
    const result = spawnSync("which", [command], { encoding: "utf8" });
    recordCommand("which", [command], projectRoot, result);
    if (result.status !== 0) fail(`${command} 명령이 필요합니다.`, "MISSING_COMMAND", { command });
  }
  const pythonVersion = run("python3", ["-c", "import sys; print(sys.version_info.major, sys.version_info.minor)"])
    .split(" ").map(Number);
  if (pythonVersion[0] < 3 || (pythonVersion[0] === 3 && pythonVersion[1] < 10)) fail("Python 3.10 이상이 필요합니다.", "PYTHON_VERSION");
}
function gitCommonDirectory(): string {
  const root = run("git", ["rev-parse", "--show-toplevel"]);
  if (resolve(root) !== projectRoot) fail(`Run this command from the Git repository root: ${root}`, "GIT_ROOT", { path: root });
  return run("git", ["rev-parse", "--path-format=absolute", "--git-common-dir"]);
}
function parseRecord(): InstallRecord | null {
  if (!existsSync(recordPath)) return null;
  let record: InstallRecord;
  try { record = json(recordPath) as InstallRecord; }
  catch (error) { throw new InstallerError("INVALID_RECORD", { path: recordPath }, `Invalid installation record: ${recordPath}`, error); }
  if (record.format_version !== 1 || typeof record.harness_version !== "string" ||
      !record.managed_files || !record.installed_skills || !Array.isArray(record.integrations)) {
    fail(`Invalid installation record format: ${recordPath}`, "INVALID_RECORD", { path: recordPath });
  }
  return record;
}
function version(): string { return String(json(join(packageRoot, "package.json")).version); }
function isObject(value: unknown): value is Record<string, any> {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}
function mergeMarked(original: string, content: string, start: string, end: string, path: string): string {
  if (original.includes(start) || original.includes(end)) fail(`이미 하네스 표시 구획이 있습니다: ${path}`, "MARKER_COLLISION", { path });
  return `${start}\n${content.trimEnd()}\n${end}\n${original ? `\n${original}` : ""}`;
}
function sharedHashes(): InstallRecord["shared_hashes"] {
  const agents = read(join(projectRoot, "AGENTS.md"));
  const ignore = read(join(projectRoot, ".gitignore"));
  const hooks = json(join(projectRoot, ".codex/hooks.json"));
  const hookTemplate = json(join(packageRoot, "installer/templates/hooks.json"));
  const hookHashes: Record<string, string> = {};
  for (const [event, entries] of Object.entries(hookTemplate.hooks) as [string, any[]][]) {
    const command = entries[0].hooks[0].command;
    const matches = hooks.hooks[event].filter((entry: any) =>
      entry?.hooks?.some((hook: any) => hook?.command === command));
    if (matches.length !== 1) fail(`하네스 훅을 식별할 수 없습니다: ${event}`, "CONFIG_COLLISION", { path: ".codex/hooks.json", item: event });
    hookHashes[event] = contentHash(matches[0]);
  }
  const config = Bun.TOML.parse(read(join(projectRoot, ".codex/config.toml"))) as any;
  const configHashes: Record<string, string> = {};
  for (const server of ["harness-state", "harness-memory"]) {
    if (!isObject(config?.mcp_servers?.[server])) fail(`하네스 MCP 서버를 찾을 수 없습니다: ${server}`, "INVALID_CONFIG", { path: ".codex/config.toml" });
    configHashes[server] = contentHash(config.mcp_servers[server]);
  }
  const scripts = json(join(projectRoot, "package.json")).scripts;
  const scriptHashes: Record<string, string> = {};
  for (const name of Object.keys(projectScripts)) {
    if (typeof scripts?.[name] !== "string") fail(`하네스 스크립트를 찾을 수 없습니다: ${name}`, "INVALID_CONFIG", { path: "package.json" });
    scriptHashes[name] = contentHash(scripts[name]);
  }
  return {
    "AGENTS.md": contentHash(markedContent(agents, "AGENTS.md")),
    ".gitignore": contentHash(markedContent(ignore, ".gitignore")),
    ".codex/hooks.json": hookHashes,
    ".codex/config.toml": configHashes,
    "package.json": scriptHashes,
  };
}
function mergeHooks(original: string): string {
  let result: any;
  try { result = original.trim() ? JSON.parse(original) : {}; }
  catch (error) { fail(`.codex/hooks.json 형식이 잘못되었습니다: ${error}`, "INVALID_CONFIG", { path: ".codex/hooks.json" }); }
  if (!isObject(result)) fail(".codex/hooks.json 최상위 값은 객체여야 합니다.", "INVALID_CONFIG", { path: ".codex/hooks.json" });
  if (result.hooks === undefined) result.hooks = {};
  if (!isObject(result.hooks)) fail(".codex/hooks.json의 hooks는 객체여야 합니다.", "INVALID_CONFIG", { path: ".codex/hooks.json" });
  const source = json(join(packageRoot, "installer/templates/hooks.json"));
  for (const [event, entries] of Object.entries(source.hooks) as [string, any[]][]) {
    if (result.hooks[event] === undefined) result.hooks[event] = [];
    const existing = result.hooks[event];
    if (!Array.isArray(existing) || existing.some((item: unknown) => !isObject(item) || !Array.isArray(item.hooks))) {
      fail(`.codex/hooks.json의 ${event} 항목 형식이 잘못되었습니다.`, "INVALID_CONFIG", { path: ".codex/hooks.json" });
    }
    const command = entries[0].hooks[0].command;
    if (!existing.some((item: any) => item.hooks.some((hook: any) => hook?.command === command))) {
      existing.unshift(entries[0]);
    }
  }
  return `${JSON.stringify(result, null, 2)}\n`;
}
function mergeConfig(original: string): string {
  let parsed: any;
  try { parsed = original.trim() ? Bun.TOML.parse(original) : {}; }
  catch (error) { fail(`.codex/config.toml 형식이 잘못되었습니다: ${error}`, "INVALID_CONFIG", { path: ".codex/config.toml" }); }
  if (parsed?.mcp_servers?.["harness-state"] || parsed?.mcp_servers?.["harness-memory"]) {
    fail(".codex/config.toml에 harness-state 또는 harness-memory 서버가 이미 있습니다.", "CONFIG_COLLISION", { path: ".codex/config.toml", item: "harness-state or harness-memory" });
  }
  const cwd = JSON.stringify(harnessTarget);
  const template = read(join(packageRoot, "installer/templates/config.toml"))
    .replaceAll('"__LFW_CWD__"', cwd);
  const merged = `${original.trimEnd()}${original.trim() ? "\n\n" : ""}${template}`;
  Bun.TOML.parse(merged);
  return merged;
}
function mergePackage(original: string): string {
  let parsed: any;
  try { parsed = original.trim() ? JSON.parse(original) : {}; }
  catch (error) { fail(`package.json 형식이 잘못되었습니다: ${error}`, "INVALID_CONFIG", { path: "package.json" }); }
  if (!isObject(parsed)) fail("package.json 최상위 값은 객체여야 합니다.", "INVALID_CONFIG", { path: "package.json" });
  if (parsed.scripts === undefined) parsed.scripts = {};
  if (!isObject(parsed.scripts)) fail("package.json의 scripts는 객체여야 합니다.", "INVALID_CONFIG", { path: "package.json" });
  for (const [name, command] of Object.entries(projectScripts)) {
    if (parsed.scripts[name] !== undefined && parsed.scripts[name] !== command) {
      fail(`package.json에 이미 다른 ${name} 스크립트가 있습니다.`, "CONFIG_COLLISION", { path: "package.json", item: `scripts.${name}` });
    }
    parsed.scripts[name] = command;
  }
  return `${JSON.stringify(parsed, null, 2)}\n`;
}
function sharedFiles(): Map<string, string> {
  const result = new Map<string, string>();
  const agents = join(projectRoot, "AGENTS.md");
  const ignore = join(projectRoot, ".gitignore");
  const hooks = join(projectRoot, ".codex/hooks.json");
  const config = join(projectRoot, ".codex/config.toml");
  result.set(agents, mergeMarked(existsSync(agents) ? read(agents) : "", read(join(packageRoot, "AGENTS.md")),
    "<!-- lfw:start -->", "<!-- lfw:end -->", agents));
  const ignoreTemplate = read(join(packageRoot, "installer/templates/gitignore"));
  const [start, ...rest] = ignoreTemplate.trimEnd().split("\n");
  const end = rest.pop()!;
  result.set(ignore, mergeMarked(existsSync(ignore) ? read(ignore) : "", rest.join("\n"), start, end, ignore));
  result.set(hooks, mergeHooks(existsSync(hooks) ? read(hooks) : ""));
  result.set(config, mergeConfig(existsSync(config) ? read(config) : ""));
  const packageFile = join(projectRoot, "package.json");
  result.set(packageFile, mergePackage(existsSync(packageFile) ? read(packageFile) : ""));
  return result;
}
function desiredShared(): Record<string, any> {
  const ignore = read(join(packageRoot, "installer/templates/gitignore"));
  const hooks = json(join(packageRoot, "installer/templates/hooks.json")).hooks;
  const configText = read(join(packageRoot, "installer/templates/config.toml"))
    .replaceAll('"__LFW_CWD__"', JSON.stringify(harnessTarget));
  return {
    "AGENTS.md": read(join(packageRoot, "AGENTS.md")).trimEnd(),
    ".gitignore": markedContent(ignore, ".gitignore"),
    ".codex/hooks.json": Object.fromEntries(Object.entries(hooks).map(([event, entries]: [string, any]) => [event, entries[0]])),
    ".codex/config.toml": (Bun.TOML.parse(configText) as any).mcp_servers,
    "package.json": projectScripts,
  };
}
function copySource(destination: string): void {
  mkdirSync(destination, { recursive: true });
  for (const path of files(harnessSource)) {
    const target = join(destination, path);
    mkdirSync(dirname(target), { recursive: true });
    cpSync(join(harnessSource, path), target, { preserveTimestamps: true });
  }
}
function prepareDependencies(stagedHarness: string): void {
  run("uv", ["sync", "--locked", "--no-dev"], stagedHarness, "DEPENDENCY_FAILED", "Python dependency installation");
  run("bun", ["install", "--frozen-lockfile"], join(stagedHarness, "vendor/memory-graph/ts"), "DEPENDENCY_FAILED", "MemoryGraph dependency installation");
}
function initializeDatabases(common: string): void {
  const data = join(common, "harness-data");
  run("uv", ["run", "--no-sync", "python", "-c",
    "from src.harness import state_store; state_store.initialize_database(state_store.DEFAULT_DATABASE_PATH)"], harnessTarget, "DATABASE_FAILED", "State database initialization");
  run("bun", ["run", "src/harness/memory/cli.ts", "recall", "installation verification"], harnessTarget, "DATABASE_FAILED", "MemoryGraph database verification");
  for (const path of [join(data, "state.db"), join(data, "memorygraph.db")]) {
    if (!existsSync(path) || statSync(path).size === 0) fail(`공유 DB 검증 실패: ${path}`, "DATABASE_FAILED", { path });
  }
}
function recordForCurrent(versionValue: string, sharedHashOverride?: InstallRecord["shared_hashes"]): InstallRecord {
  const managed_files: Record<string, string> = {};
  for (const path of files(harnessSource)) managed_files[path] = hash(join(harnessTarget, path));
  const installed_skills: Record<string, string> = {};
  const installed_skill_files: Record<string, string[]> = {};
  for (const skill of requiredSkills) {
    installed_skills[skill] = directoryHash(join(projectRoot, ".agents/skills", skill));
    installed_skill_files[skill] = files(join(harnessSource, "skills", skill));
  }
  const dependency_directories = dependencyDirectories.filter(path => existsSync(join(projectRoot, path)));
  return { format_version: 1, harness_version: versionValue, integrations, managed_files, installed_skills,
    installed_skill_files, dependency_directories,
    shared_hashes: sharedHashOverride ?? sharedHashes() };
}
function install(): void {
  recordStage("Read installation record");
  if (existsSync(join(projectRoot, ".git"))) {
    const common = gitCommonDirectory();
    requireNoPendingUpdate(join(common, "harness-data"));
    requireNoPendingRemoval(common);
  }
  const current = parseRecord();
  const nextVersion = version();
  if (current) {
    if (current.harness_version === nextVersion) { console.log(`Harness ${nextVersion} is already installed.`); return; }
    console.log(`Installed version: ${current.harness_version}; package version: ${nextVersion}. Run bunx loomforwork@latest update to update.`);
    return;
  }
  checkPrerequisites();
  if (existsSync(harnessTarget)) fail(`설치 대상이 이미 있습니다: ${harnessTarget}`, "INSTALL_TARGET_EXISTS", { path: harnessTarget });
  for (const skill of requiredSkills) {
    if (existsSync(join(projectRoot, ".agents/skills", skill))) fail(`스킬 이름 충돌: ${skill}`, "SKILL_COLLISION", { item: skill });
  }
  recordStage("Plan shared project files");
  const shared = sharedFiles();
  const rootExists = existsSync(join(projectRoot, ".git"));
  if (!rootExists && spawnSync("git", ["rev-parse", "--show-toplevel"], { cwd: projectRoot, stdio: "ignore" }).status === 0) {
    fail("상위 Git 저장소 안에서는 설치할 수 없습니다. 대상 프로젝트 루트에 설치하세요.", "NESTED_REPOSITORY");
  }
  if (rootExists) gitCommonDirectory();
  const stage = mkdtempSync(join(tmpdir(), "lfw-install-"));
  const stagedHarness = join(stage, "lfw");
  const backups = new Map<string, string>();
  const createdPaths: string[] = [];
  let createdGit = false;
  let createdDatabases: string[] = [];
  let preserveStage = false;
  let publishedManifest: string | undefined;
  try {
    recordStage("Copy Harness source to staging directory");
    copySource(stagedHarness);
    prepareDependencies(stagedHarness);
    if (!rootExists) { run("git", ["init", "-q"]); createdGit = true; }
    const common = gitCommonDirectory();
    const data = join(common, "harness-data");
    requireNoPendingUpdate(data);
    const existingDatabases = ["state.db", "memorygraph.db"].some(name => existsSync(join(data, name)));
    if (existingDatabases || existsSync(join(data, "schema-manifest.json"))) checkSchemas(data);
    recordStage("Apply shared project files");
    for (const [path, content] of shared) {
      if (existsSync(path)) {
        const backup = join(stage, "backups", String(backups.size));
        mkdirSync(dirname(backup), { recursive: true });
        cpSync(path, backup);
        backups.set(path, backup);
      } else createdPaths.push(path);
      mkdirSync(dirname(path), { recursive: true });
      writeFileSync(path, content);
    }
    recordStage("Install Harness files and skills");
    renameSync(stagedHarness, harnessTarget);
    createdPaths.push(harnessTarget);
    for (const skill of requiredSkills) {
      const destination = join(projectRoot, ".agents/skills", skill);
      mkdirSync(dirname(destination), { recursive: true });
      cpSync(join(harnessTarget, "skills", skill), destination, { recursive: true });
      createdPaths.push(destination);
    }
    createdDatabases = [join(common, "harness-data/state.db"), join(common, "harness-data/memorygraph.db")]
      .filter((path) => !existsSync(path));
    if (!existingDatabases) initializeDatabases(common);
    verifyTargetDatabases(data);
    if (!existsSync(join(data, "schema-manifest.json"))) {
      publishManifest(data);
      publishedManifest = join(data, "schema-manifest.json");
    }
    recordStage("Write installation record");
    writeFileSync(recordPath, `${JSON.stringify(recordForCurrent(nextVersion), null, 2)}\n`, { flag: "wx" });
    console.log(`Harness ${nextVersion} installed in ${projectRoot}.`);
  } catch (error) {
    recordStage("Restore files after failed installation");
    const restoreErrors: string[] = [];
    for (const path of createdPaths.reverse()) {
      try { rmSync(path, { recursive: true, force: true }); } catch (e) { restoreErrors.push(`${path}: ${e}`); }
    }
    for (const [path, backup] of backups) {
      try { cpSync(backup, path); } catch (e) { restoreErrors.push(`${path}: ${e}`); }
    }
    if (publishedManifest) {
      try { unlinkSync(publishedManifest); } catch (e) { restoreErrors.push(String(e)); }
    }
    for (const path of createdDatabases) {
      try { rmSync(path, { force: true }); } catch (e) { restoreErrors.push(`${path}: ${e}`); }
    }
    if (createdGit) {
      try { rmSync(join(projectRoot, ".git"), { recursive: true, force: true }); }
      catch (e) { restoreErrors.push(`.git: ${e}`); }
    }
    if (restoreErrors.length) {
      preserveStage = true;
      throw new InstallerError("RESTORE_FAILED", { stage: "Installation rollback", path: stage },
        `${error}\nRestore failed: ${restoreErrors.join("; ")}\nBackup: ${stage}`, error);
    }
    throw error;
  } finally {
    if (!preserveStage) rmSync(stage, { recursive: true, force: true });
  }
}

function worktreePaths(): string[] {
  const listing = run("git", ["worktree", "list", "--porcelain", "-z"]);
  return listing.split("\0").filter(line => line.startsWith("worktree "))
    .map(line => line.slice("worktree ".length));
}

function otherInstalledWorktrees(paths: string[], nextVersion: string): string[] {
  return paths.filter(path => resolve(path) !== projectRoot && existsSync(join(path, "lfw", "install.json")))
    .filter(path => {
      try { return json(join(path, "lfw", "install.json")).harness_version !== nextVersion; }
      catch { return true; }
    });
}

function update(): void {
  recordStage("Read installation record and compatibility policy");
  const common = gitCommonDirectory();
  requireNoPendingRemoval(common);
  const data = join(common, "harness-data");
  requireNoPendingUpdate(data);
  const previous = parseRecord();
  if (!previous) fail("설치 기록이 없습니다. 먼저 install을 실행하세요.", "MISSING_RECORD");
  const nextVersion = version();
  if (previous.harness_version === nextVersion) {
    console.log(`Harness ${nextVersion} is already installed.`);
    return;
  }
  const compatibility = json(join(packageRoot, "installer/update-compatibility.json"));
  if (compatibility.format_version !== 1 || !Array.isArray(compatibility.compatible_from) ||
      !compatibility.compatible_from.every((value: unknown) => typeof value === "string")) {
    fail("업데이트 호환성 파일 형식이 잘못되었습니다.", "INVALID_RECORD", { path: "installer/update-compatibility.json" });
  }
  if (!compatibility.compatible_from.includes(previous.harness_version)) {
    fail(`${previous.harness_version}에서 ${nextVersion}으로 직접 업데이트할 수 없습니다. 공유 설정 또는 DB 이전이 필요할 수 있습니다.`, "INCOMPATIBLE_VERSION");
  }
  checkPrerequisites();
  recordStage("Verify shared database schemas");
  checkSchemas(data, previous.harness_version);
  const worktrees = worktreePaths();
  requireDatabasesIdle(data, worktrees);
  recordStage("Verify installed Harness files and skills");
  for (const [path, expected] of Object.entries(previous.managed_files)) {
    const target = resolve(harnessTarget, path);
    if (!target.startsWith(`${harnessTarget}/`) || !existsSync(target) || hash(target) !== expected) {
      fail(`수정되었거나 없는 하네스 파일로 인해 업데이트를 중단합니다: lfw/${path}`, "MANAGED_FILE_CHANGED", { path: `lfw/${path}` });
    }
  }
  for (const [name, expected] of Object.entries(previous.installed_skills)) {
    const target = resolve(projectRoot, ".agents/skills", name);
    if (!target.startsWith(`${projectRoot}/.agents/skills/`) || !existsSync(target) || directoryHash(target) !== expected) {
      fail(`수정되었거나 없는 스킬로 인해 업데이트를 중단합니다: ${name}`, "MANAGED_SKILL_CHANGED", { path: `.agents/skills/${name}` });
    }
  }
  const desired = desiredShared();
  recordStage("Plan shared project file update");
  const legacyBaseline = previous.harness_version === "0.1.0" && previous.shared_hashes === undefined;
  const sharedPlan = planSharedUpdate(
    projectRoot,
    legacyBaseline ? LEGACY_0_1_0_SHARED_HASHES : previous.shared_hashes,
    desired,
    legacyBaseline ? { legacyHarnessRoot: harnessTarget } : undefined,
  );
  const otherWorktrees = otherInstalledWorktrees(worktrees, nextVersion);
  const stage = mkdtempSync(join(projectRoot, ".lfw-update-"));
  const stagedHarness = join(stage, "lfw");
  const oldHarness = join(stage, "previous-lfw");
  const oldSkills = join(stage, "previous-skills");
  const skillRoot = join(projectRoot, ".agents/skills");
  let applied = false;
  let sharedApplied = false;
  let preserveStage = false;
  let marked = false;
  let published = false;
  const appliedDatabases: DatabaseName[] = [];
  let oldManifest: string | undefined;
  const marker = join(data, "schema-update-pending.json");
  const manifest = join(data, "schema-manifest.json");
  try {
    recordStage("Stage replacement Harness files and backups");
    copySource(stagedHarness);
    for (const path of Object.keys(sharedPlan.originals)) {
      const backup = join(stage, "shared-backups", path);
      mkdirSync(dirname(backup), { recursive: true });
      cpSync(join(projectRoot, path), backup);
    }
    // Existing runtime data and user-added files are not owned by the installer.
    for (const rel of userFiles(harnessTarget)) {
      if (rel === "install.json" || previous.managed_files[rel]) continue;
      const source = join(harnessTarget, rel);
      const destination = join(stagedHarness, rel);
      if (!existsSync(destination)) {
        mkdirSync(dirname(destination), { recursive: true });
        cpSync(source, destination);
      }
    }
    prepareDependencies(stagedHarness);
    for (const skill of requiredSkills) {
      const target = join(skillRoot, skill);
      if (existsSync(target) && !previous.installed_skills[skill]) fail(`새 스킬 이름 충돌: ${skill}`, "SKILL_COLLISION", { item: skill });
    }
    mkdirSync(oldSkills, { recursive: true });
    for (const skill of Object.keys(previous.installed_skills)) {
      cpSync(join(skillRoot, skill), join(oldSkills, skill), { recursive: true });
    }
    const hasManifest = existsSync(manifest);
    if (hasManifest) {
      oldManifest = read(manifest);
      writeFileSync(join(stage, "previous-schema-manifest.json"), oldManifest, { mode: 0o600 });
    }
    const updateRecord = {
      format_version: 1, project_root: projectRoot, backup_directory: stage,
      previous_version: previous.harness_version, target_version: nextVersion,
      previous_manifest_exists: hasManifest,
    };
    const recordPhase = (phase: string) => writeAtomic(marker,
      JSON.stringify({ ...updateRecord, phase, applied_databases: appliedDatabases }) + "\n");
    recordPhase("preparing");

    marked = true;
    requireDatabasesIdle(data, worktrees);
    const migration = checkSchemas(data, previous.harness_version);
    backupDatabases(data, stage);
    if (migration) {
      const migrated = join(stage, "migrated");
      mkdirSync(migrated, { mode: 0o700 });
      stageMigration(stage, migrated, migration);
      recordStage("Publish migrated shared databases");
      for (const name of names) {
        if (!migration.scripts[name]) continue;
        appliedDatabases.push(name);
        recordPhase("publishing_databases");
        copyDatabase(migrated, data, name);
      }
      verifyTargetDatabases(data);
    } else {
      verifyTargetDatabases(stage);
    }
    recordPhase("publishing_harness");
    recordStage("Replace Harness files and skills");
    renameSync(harnessTarget, oldHarness);
    applied = true;
    renameSync(stagedHarness, harnessTarget);
    for (const skill of Object.keys(previous.installed_skills)) {
      rmSync(join(skillRoot, skill), { recursive: true, force: true });
    }
    for (const skill of requiredSkills) {
      cpSync(join(harnessTarget, "skills", skill), join(skillRoot, skill), { recursive: true });
    }
    recordStage("Apply shared project file update");
    for (const [path, content] of Object.entries(sharedPlan.results)) {
      if (content === sharedPlan.originals[path]) continue;
      sharedApplied = true;
      writeFileSync(join(projectRoot, path), content);
    }
    recordPhase("publishing_records");
    recordStage("Write updated installation record");
    publishManifest(data, Boolean(migration));
    published = !hasManifest || Boolean(migration);
    writeAtomic(recordPath, `${JSON.stringify(recordForCurrent(nextVersion, hashesFor(desired)), null, 2)}\n`);
    unlinkSync(marker);
    marked = false;
    console.log(`Harness updated from ${previous.harness_version} to ${nextVersion}.`);
    for (const path of otherWorktrees) {
      console.log(`Before using Harness in ${path}, run bunx loomforwork@${nextVersion} update from that worktree.`);
    }
  } catch (error) {
    recordStage("Restore files after failed update");
    const restoreErrors: string[] = [];
    if (published) {
      try {
        if (oldManifest === undefined) unlinkSync(manifest);
        else writeAtomic(manifest, oldManifest);
      } catch (restoreError) { restoreErrors.push(String(restoreError)); }
    }
    for (const name of appliedDatabases.reverse()) {
      try { copyDatabase(stage, data, name); }
      catch (restoreError) { restoreErrors.push(`${name}: ${restoreError}`); }
    }
    if (sharedApplied) {
      for (const path of Object.keys(sharedPlan.originals)) {
        try { cpSync(join(stage, "shared-backups", path), join(projectRoot, path)); }
        catch (restoreError) { restoreErrors.push(`${path}: ${restoreError}`); }
      }
    }
    if (applied) {
      try {
        rmSync(harnessTarget, { recursive: true, force: true });
        renameSync(oldHarness, harnessTarget);
        for (const skill of new Set([...Object.keys(previous.installed_skills), ...requiredSkills])) {
          rmSync(join(skillRoot, skill), { recursive: true, force: true });
        }
        for (const skill of Object.keys(previous.installed_skills)) {
          cpSync(join(oldSkills, skill), join(skillRoot, skill), { recursive: true });
        }
      } catch (restoreError) {
        restoreErrors.push(`하네스/스킬: ${restoreError}`);
      }
    }
    if (marked && restoreErrors.length === 0) {
      try { unlinkSync(marker); } catch (restoreError) { restoreErrors.push(String(restoreError)); }
    }
    if (restoreErrors.length) {
      preserveStage = true;
      throw new InstallerError("RESTORE_FAILED", { stage: "Update rollback", path: stage },
        `${error}\nRestore failed: ${restoreErrors.join("; ")}\nBackup: ${stage}`, error);
    }
    throw error;
  } finally {
    if (!preserveStage) rmSync(stage, { recursive: true, force: true });
  }
}

function requireNoPendingRemoval(common: string) {
  if (pendingUninstall(common)) {
    throw new Error("An uninstall is in progress or was interrupted. Run uninstall from the worktree where it started.");
  }
}

function collectUninstallPlan(common: string, mode: RemovalMode) {
  for (const path of [harnessTarget, recordPath]) {
    if (lstatSync(path, { throwIfNoEntry: false })?.isSymbolicLink()) {
      throw new Error(`Cannot read an installation record through a symbolic link: ${path}`);
    }
  }
  const record = parseRecord();
  if (!record) fail("No LoomForWork installation record was found.", "MISSING_RECORD");
  const plan = planUninstall({
    root: projectRoot, common, worktrees: worktreePaths(), mode, record, desired: desiredShared(),
    legacyBaseline: !record.shared_hashes && record.harness_version === "0.1.0"
      ? LEGACY_0_1_0_SHARED_HASHES : undefined,
    hash, directoryHash, files,
  });
  let edits: ReturnType<typeof planSettingsEdits> = [];
  if (plan.blocked.length === 0) {
    try { edits = planSettingsEdits(projectRoot, plan); }
    catch (error) { plan.blocked.push({ message: error instanceof Error ? error.message : String(error) }); }
  }
  return { plan, edits };
}

async function uninstall(dryRun: boolean): Promise<void> {
  if (!process.stdin.isTTY || !process.stdout.isTTY) {
    throw new Error("Run this command in an interactive terminal to select an uninstall mode.");
  }
  const common = gitCommonDirectory();
  if (pendingUninstall(common)) {
    if (dryRun) requireNoPendingRemoval(common);
    const journal = readUninstallJournal(projectRoot, common);
    const purging = journal.phase === "purging";
    const action = purging ? "Finish permanent deletion?" : "Restore the interrupted uninstall?";
    const token = purging ? "DELETE" : "y";
    if (await confirmRemoval(`${action} [${token}] `, token)) {
      const confirmed = readUninstallJournal(projectRoot, common);
      if (JSON.stringify(confirmed) !== JSON.stringify(journal)) {
        throw new Error("The recovery journal changed while you were confirming. Run uninstall again.");
      }
      recoverUninstall(common, confirmed);
      console.log(purging ? "Permanent deletion completed." : "The interrupted uninstall was restored.");
    } else console.log("Recovery cancelled.");
    return;
  }
  const mode = await chooseRemovalMode();
  if (mode === undefined) { console.log("Uninstall cancelled. No changes were made."); return; }
  const { plan, edits } = collectUninstallPlan(common, mode);
  const color = process.env.NO_COLOR === undefined;
  console.log(renderUninstallPreview(plan, mode, projectRoot, process.stdout.columns, dryRun, color));
  if (plan.blocked.length) {
    process.exitCode = 1;
    return;
  }
  if (dryRun) return;
  const token = mode === 2 ? "DELETE" : "y";
  const choices = mode === 2 ? "DELETE" : "y/n";
  if (!await confirmRemoval(`Apply this uninstall plan? [${choices}] `, token)) {
    console.log("Uninstall cancelled. No changes were made.");
    return;
  }
  const confirmed = collectUninstallPlan(common, mode);
  if (JSON.stringify(confirmed) !== JSON.stringify({ plan, edits })) {
    throw new Error("The uninstall plan changed while you were confirming. Run uninstall again to review the new plan.");
  }
  applyUninstall(projectRoot, common, confirmed.plan, confirmed.edits);
  console.log(plan.skipped.length
    ? "Uninstall completed. See the skipped items above."
    : "Uninstall completed.");
}

export async function runInstaller(command: string | undefined, options: string[] = []): Promise<void> {
  if (command === "uninstall") {
    if (options.length === 0) return uninstall(false);
    if (options.length === 1 && options[0] === "--dry-run") return uninstall(true);
    throw new Error("Usage: loomforwork uninstall [--dry-run]");
  }
  if (options.length) fail("Usage: loomforwork install | update | uninstall --dry-run", "INVALID_COMMAND");
  if (command === "install") install();
  else if (command === "update") update();
  else fail("Usage: loomforwork install | update | uninstall --dry-run", "INVALID_COMMAND");
}
