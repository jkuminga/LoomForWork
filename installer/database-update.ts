import { createHash } from "node:crypto";
import { spawnSync } from "node:child_process";
import { existsSync, readFileSync, renameSync, unlinkSync, writeFileSync } from "node:fs";
import { join, resolve } from "node:path";
import targetManifest from "../lfw/schema-fingerprints.json";
import stateHistory from "../lfw/schema/manifest.json";
import { fileURLToPath } from "node:url";
import { InstallerError } from "./diagnostics.mjs";

export const names = ["state.db", "memorygraph.db"] as const;
export type DatabaseName = typeof names[number];
type Fingerprint = { user_version: number; sha256: string };
type Schemas = Record<DatabaseName, Fingerprint>;

// Fresh databases produced by both published releases 0.1.0 and 0.2.0.
const baseline: Schemas = {
  "state.db": { user_version: stateHistory.baseline.version, sha256: stateHistory.baseline.sha256 },
  "memorygraph.db": { user_version: 1, sha256: "9afd9c8046a94eb81e4d9cfe1ec826f6d92f925ea767d82c64214b47383f4390" },
};

const targetSchemas: Schemas = targetManifest.databases;

type Migration = {
  from: Schemas;
  scripts: Partial<Record<DatabaseName, string | string[]>>;
};

const stateVersions = [
  { version: stateHistory.baseline.version, sha256: stateHistory.baseline.sha256 },
  ...stateHistory.migrations.map(step => ({ version: step.to, sha256: step.sha256 })),
];
const migrations: Record<string, Migration> = {
  ...Object.fromEntries(stateVersions.slice(0, -1).map(version => [String(version.version), {
    from: { ...baseline, "state.db": { user_version: version.version, sha256: version.sha256 } },
    scripts: { "state.db": stateHistory.migrations.filter(step => step.from >= version.version)
      .map(step => `../lfw/schema/${step.file}`) },
  }])),
};

const schemaQuery = `
  SELECT type,name,tbl_name,sql FROM sqlite_schema
  WHERE substr(name,1,7) <> 'sqlite_' AND type IN ('table','index','view','trigger')
  ORDER BY type COLLATE BINARY,name COLLATE BINARY,tbl_name COLLATE BINARY
`;

function failure(path: string, reason: string): never {
  throw new InstallerError("DATABASE_UPDATE_FAILED", { path, reason }, `${path}: ${reason}`);
}

function sqlite(operation: string, path: string, argument = ""): string {
  const result = spawnSync("python3", ["-c", `
import json, pathlib, sqlite3, sys
from contextlib import closing

operation, path, argument, query = sys.argv[1:]
uri = pathlib.Path(path).resolve().as_uri() + "?mode=ro"
with closing(sqlite3.connect(uri, uri=True, timeout=2)) as source:
    if operation == "read":
        print(json.dumps([source.execute("PRAGMA user_version").fetchone()[0],
                          source.execute(query).fetchall()], ensure_ascii=False, separators=(",", ":")))
    elif operation == "check":
        if source.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise ValueError("integrity_check failed")
        if source.execute("PRAGMA foreign_key_check").fetchone() is not None:
            raise ValueError("foreign_key_check failed")
    elif operation == "backup":
        with closing(sqlite3.connect(argument, timeout=2)) as destination:
            source.backup(destination)

`, operation, path, argument, schemaQuery], { encoding: "utf8", timeout: 30000, maxBuffer: 16 * 1024 * 1024 });
  if (result.status !== 0) failure(path, result.error?.message ?? result.stderr.trim());
  return result.stdout;
}

function fingerprint(path: string): Fingerprint {
  const [user_version, rows] = JSON.parse(sqlite("read", path));
  const sha256 = createHash("sha256").update(JSON.stringify([1, rows])).digest("hex");
  return { user_version, sha256 };
}

function same(actual: Fingerprint, expected: Fingerprint): boolean {
  return actual.user_version === expected.user_version && actual.sha256 === expected.sha256;
}

function requireMatch(path: string, actual: Fingerprint, expected: Fingerprint): void {
  if (actual.user_version !== expected.user_version) {
    failure(path, `user_version ${actual.user_version}, expected ${expected.user_version}`);
  }
  if (actual.sha256 !== expected.sha256) failure(path, "schema definitions differ from the expected fingerprint");
}

export function requireNoPendingUpdate(data: string): void {
  const marker = join(data, "schema-update-pending.json");
  if (existsSync(marker)) failure(marker, "unfinished update. Recover using the backup location recorded in this file");
}

export function checkSchemas(data: string, installedVersion?: string): Migration | undefined {
  const path = join(data, "schema-manifest.json");
  let expected = targetSchemas;
  if (existsSync(path)) {
    let manifest;
    try { manifest = JSON.parse(readFileSync(path, "utf8")); }
    catch { failure(path, "invalid schema manifest"); }
    if (!manifest || manifest.format_version !== 1 || Object.keys(manifest.databases ?? {}).length !== names.length) {
      failure(path, "invalid schema manifest format");
    }
    for (const name of names) {
      const field = manifest.databases?.[name];
      if (!Number.isSafeInteger(field?.user_version) || !/^[a-f0-9]{64}$/.test(field.sha256)) {
        failure(path, `invalid fingerprint for ${name}`);
      }
    }
    expected = manifest.databases;
  } else if (installedVersion !== "0.1.0" && installedVersion !== "0.2.0") {
    failure(path, "missing schema manifest");
  } else {
    expected = baseline;
  }
  for (const name of names) requireMatch(join(data, name), fingerprint(join(data, name)), expected[name]);
  if (names.every(name => same(expected[name], targetSchemas[name]))) return;
  const migration = (installedVersion ? migrations[installedVersion] : undefined)
    ?? migrations[String(expected["state.db"].user_version)];
  if (!migration) failure(path, "no official migration from the current database schemas");
  for (const name of names) {
    requireMatch(join(data, name), expected[name], migration.from[name]);
    if (!same(expected[name], targetSchemas[name]) && !migration.scripts[name]) {
      failure(join(data, name), "missing official migration script");
    }
  }
  return migration;
}

export function verifyTargetDatabases(data: string): void {
  for (const name of names) {
    const path = join(data, name);
    requireMatch(path, fingerprint(path), targetSchemas[name]);
    sqlite("check", path);
  }
}

export function writeAtomic(path: string, content: string): void {
  const temporary = `${path}.${process.pid}.tmp`;
  writeFileSync(temporary, content, { flag: "wx", mode: 0o600 });
  try { renameSync(temporary, path); }
  catch (error) { unlinkSync(temporary); throw error; }
}

export function publishManifest(data: string, replace = false): void {
  const path = join(data, "schema-manifest.json");
  if (replace || !existsSync(path)) {
    writeAtomic(path, `${JSON.stringify({ format_version: 1, databases: targetSchemas }, null, 2)}\n`);
  }
}

export function requireDatabasesIdle(data: string, worktrees: string[]): void {
  const harnessDirectories = new Set(worktrees.map(path => resolve(path, "lfw")));
  const processes = spawnSync("ps", ["-axo", "pid=,command="], { encoding: "utf8" });
  if (processes.status !== 0) failure(data, "could not inspect running Harness processes");
  for (const line of processes.stdout.split("\n")) {
    const process = line.match(/^\s*(\d+) (.*)$/);
    if (!process || !/ -m src\.harness\.(?:mcp_server|memory_mcp_server|control_center\.server)(?: |$)/.test(process[2])) continue;
    const cwd = spawnSync("lsof", ["-a", "-p", process[1], "-d", "cwd", "-Fn"], { encoding: "utf8" });
    if (cwd.stdout?.split("\n").some(field => field.startsWith("n") && harnessDirectories.has(resolve(field.slice(1))))) {
      failure(data, `close the running Harness process (PID ${process[1]}) before updating`);
    }
  }
  const paths = names.flatMap(name => ["", "-wal", "-shm", "-journal"].map(suffix => join(data, name + suffix))).filter(existsSync);
  if (paths.length === 0) return;
  const result = spawnSync("lsof", ["-nP", "--", ...paths], { encoding: "utf8" });
  if (result.stdout.trim()) failure(data, `close the processes using the shared databases before updating:\n${result.stdout.trim()}`);
  if (result.status !== 1 || result.stderr.trim()) failure(data, "could not confirm that the shared databases are idle");
}

export function backupDatabases(data: string, destination: string): void {
  for (const name of names) sqlite("backup", join(data, name), join(destination, name));
}

export function stageMigration(backup: string, destination: string, migration: Migration): void {
  backupDatabases(backup, destination);
  for (const name of names) {
    const scripts = migration.scripts[name];
    if (!scripts) continue;
    const path = join(destination, name);
    for (const script of Array.isArray(scripts) ? scripts : [scripts]) {
      const result = spawnSync("python3", ["-c", `
import pathlib, sqlite3, sys
from contextlib import closing

with closing(sqlite3.connect(sys.argv[1])) as database:
    database.execute("PRAGMA foreign_keys = ON")
    database.executescript(pathlib.Path(sys.argv[2]).read_text(encoding="utf-8"))
    database.commit()
`, path, fileURLToPath(new URL(script, import.meta.url))], { encoding: "utf8", timeout: 30000 });
      if (result.status !== 0) failure(path, result.error?.message ?? result.stderr.trim());
    }
  }
  verifyTargetDatabases(destination);
}

export function copyDatabase(source: string, destination: string, name: DatabaseName): void {
  sqlite("backup", join(source, name), join(destination, name));
}
