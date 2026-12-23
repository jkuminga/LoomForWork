import { createHash } from "node:crypto";
import {
  chmodSync, lstatSync, mkdirSync, mkdtempSync, readFileSync, readdirSync, renameSync,
  rmSync, rmdirSync, unlinkSync, writeFileSync,
} from "node:fs";
import { basename, dirname, isAbsolute, join, relative, sep } from "node:path";
import { writeAtomic } from "./database-update.ts";
import { inspect, type Plan } from "./uninstall-plan.ts";
import type { SettingsEdit } from "./uninstall-settings.ts";

type Change = { path: string; originalHash?: string; replacementHash?: string; onlyIfEmpty?: true };
type Journal = { ownerPid: number; root: string; stage: string; phase: "applying" | "purging"; changes: Change[] };

const localPrefix = ".lfw-uninstall-backup-";
const digest = (content: string | Buffer) => createHash("sha256").update(content).digest("hex");
const journalDir = (common: string) => join(common, "lfw-uninstall-pending");
const journalFile = (common: string) => join(journalDir(common), "journal.json");
const sharedBackup = (common: string) => join(journalDir(common), "shared-data");

export function pendingUninstall(common: string): boolean {
  return Boolean(lstatSync(journalDir(common), { throwIfNoEntry: false }));
}

function record(common: string, journal: Journal) {
  writeAtomic(journalFile(common), JSON.stringify(journal, null, 2) + "\n");
}

function isSafeLocalTarget(path: string): boolean {
  return !isAbsolute(path) && !path.split(sep).some(part => !part || part === ".." || part === ".") &&
    (path === "lfw" || path.startsWith("lfw/") || path.startsWith(".agents/skills/") ||
      ["AGENTS.md", ".gitignore", ".codex/hooks.json", ".codex/config.toml", "package.json"].includes(path));
}

function location(journal: Journal, common: string, index: number) {
  const { path } = journal.changes[index];
  if (path === join(common, "harness-data")) return { target: path, backup: sharedBackup(common) };
  if (!isSafeLocalTarget(path)) throw new Error(`Unsafe uninstall path: ${path}`);
  return { target: join(journal.root, path), backup: join(journal.stage, String(index)) };
}

function finish(common: string, journal: Journal) {
  // The only recursive deletions are the private staging areas of the confirmed operation.
  rmSync(journal.stage, { recursive: true, force: true });
  rmSync(sharedBackup(common), { recursive: true, force: true });
  const directory = journalDir(common);
  for (const entry of readdirSync(directory)) {
    if (/^journal\.json\.\d+\.tmp$/.test(entry)) unlinkSync(join(directory, entry));
    else if (entry !== "journal.json") throw new Error(`Unexpected entry in the uninstall journal directory: ${entry}`);
  }
  unlinkSync(journalFile(common));
  rmdirSync(directory);
}

function restore(common: string, journal: Journal) {
  for (let index = journal.changes.length - 1; index >= 0; index--) {
    const change = journal.changes[index];
    const { target, backup } = location(journal, common, index);
    const saved = lstatSync(backup, { throwIfNoEntry: false });
    const current = isAbsolute(change.path)
      ? inspect(common, "harness-data") : inspect(journal.root, change.path);
    if (!saved) {
      if (!current) throw new Error(`The original file and its recovery copy are both missing: ${target}`);
      continue;
    }
    if (current && (!current.isFile() || !change.replacementHash ||
        digest(readFileSync(target)) !== change.replacementHash)) {
      throw new Error(`A different file already exists at the recovery path: ${target}`);
    }
    renameSync(backup, target);
  }
  finish(common, journal);
}

export function readUninstallJournal(root: string, common: string): Journal {
  if (!inspect(common, "lfw-uninstall-pending/journal.json")?.isFile()) {
    throw new Error(`Cannot read the uninstall journal: ${journalDir(common)}`);
  }
  const journal = JSON.parse(readFileSync(journalFile(common), "utf8")) as Journal;
  if (journal.root !== root) throw new Error(`Run recovery from the worktree where the uninstall started: ${journal.root}`);
  if (typeof journal.stage !== "string" || dirname(journal.stage) !== root ||
      !/^\.lfw-uninstall-backup-[a-zA-Z0-9]{6}$/.test(basename(journal.stage)) ||
      !Number.isSafeInteger(journal.ownerPid) || journal.ownerPid < 1 ||
      !["applying", "purging"].includes(journal.phase) || !Array.isArray(journal.changes)) {
    throw new Error(`Invalid uninstall journal: ${journalFile(common)}`);
  }
  inspect(root, relative(root, journal.stage));
  try {
    process.kill(journal.ownerPid, 0);
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code !== "ESRCH") throw error;
    return validateChanges(common, journal);
  }
  throw new Error(`The uninstall process is still running. PID ${journal.ownerPid}`);
}

function validateChanges(common: string, journal: Journal) {
  for (const change of journal.changes) {
    if (change.path !== join(common, "harness-data") && !isSafeLocalTarget(change.path)) {
      throw new Error(`Unsafe recovery path: ${change.path}`);
    }
  }
  return journal;
}

export function recoverUninstall(common: string, journal: Journal) {
  if (journal.phase === "purging") finish(common, journal);
  else restore(common, journal);
}

export function applyUninstall(root: string, common: string, plan: Plan, edits: SettingsEdit[]) {
  if (plan.blocked.length) throw new Error("Cannot apply an uninstall plan with unresolved blockers.");
  const changes: Change[] = edits.map(edit => ({
    path: edit.path, originalHash: digest(edit.original), replacementHash: digest(edit.replacement),
  }));
  const files = plan.remove.filter(item => !item.selection && !item.range);
  // Shared databases are moved only after local hooks and launchers have been removed.
  const sharedPath = join(common, "harness-data");
  changes.push(...files.filter(item => item.path !== sharedPath)
    .map(item => ({ path: item.path, onlyIfEmpty: item.onlyIfEmpty })));
  if (files.some(item => item.path === sharedPath)) changes.push({ path: sharedPath });

  mkdirSync(journalDir(common), { mode: 0o700 });
  let stage: string | undefined;
  let journal: Journal;
  try {
    stage = mkdtempSync(join(root, localPrefix));
    journal = { ownerPid: process.pid, root, stage, phase: "applying", changes };
    record(common, journal);
  } catch (error) {
    if (stage) rmdirSync(stage);
    rmdirSync(journalDir(common));
    throw new Error(`Could not prepare the uninstall journal. ${String(error)}`);
  }

  let committed = false;
  try {
    for (const [index, change] of changes.entries()) {
      const { target, backup } = location(journal, common, index);
      const entry = target === sharedPath ? inspect(common, "harness-data") : inspect(root, change.path);
      if (!entry) throw new Error(`The removal target has changed: ${target}`);
      if (change.onlyIfEmpty && (!entry.isDirectory() || readdirSync(target).length > 0)) {
        throw new Error(`The directory must be empty before removal: ${target}`);
      }
      const edit = change.originalHash ? edits[index] : undefined;
      const replacement = join(journal.stage, `replacement-${index}`);
      if (edit) {
        if (!entry.isFile() || digest(readFileSync(target)) !== change.originalHash) {
          throw new Error(`Shared settings changed after confirmation: ${target}`);
        }
        writeFileSync(replacement, edit.replacement, { flag: "wx", mode: 0o600 });
        chmodSync(replacement, entry.mode & 0o777);
      }
      renameSync(target, backup);
      if (edit) renameSync(replacement, target);
    }
    for (const [index, change] of changes.entries()) {
      const { target } = location(journal, common, index);
      const entry = lstatSync(target, { throwIfNoEntry: false });
      if (change.replacementHash ? !entry?.isFile() ||
          digest(readFileSync(target)) !== change.replacementHash : Boolean(entry)) {
        throw new Error(`Could not verify removal: ${target}`);
      }
    }
    journal.phase = "purging";
    record(common, journal);
    committed = true;
    finish(common, journal);
  } catch (error) {
    if (!committed) {
      try { restore(common, journal); }
      catch (recovery) {
        throw new Error(`Uninstall recovery is incomplete. ${journalDir(common)} · ${String(recovery)}`);
      }
      throw new Error(`Uninstall failed. The original files and settings were restored. ${String(error)}`);
    }
    throw new Error(`Permanent deletion is incomplete. Remaining paths: ${journal.stage}, ${sharedBackup(common)} · ${String(error)}`);
  }
}
