import { appendFileSync, chmodSync, lstatSync, mkdtempSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

const events = [];
const timestamp = () => new Date().toISOString();
const display = (value) => String(value ?? "").replace(/[\x00-\x1f\x7f-\x9f]/g, " ").trim();

export class InstallerError extends Error {
  constructor(code, details = {}, message = code, cause) {
    super(message, cause === undefined ? undefined : { cause });
    this.name = "InstallerError";
    this.code = code;
    this.details = details;
  }
}

export function recordStage(stage) {
  events.push(`[${timestamp()}] Stage: ${stage}`);
}

export function recordCommand(program, args, cwd, result) {
  events.push([
    `[${timestamp()}] Command: ${program} ${args.join(" ")}`,
    `Working directory: ${cwd}`,
    `Exit status: ${result.status ?? "none"}; signal: ${result.signal ?? "none"}`,
    `Spawn error: ${result.error?.stack ?? "none"}`,
    `stdout:\n${result.stdout ?? ""}`,
    `stderr:\n${result.stderr ?? ""}`,
  ].join("\n"));
}

function messageFor(error) {
  const details = error instanceof InstallerError ? error.details : {};
  const path = display(details.path || details.name || "the affected file");
  const item = display(details.item || "the affected setting");
  const command = display(details.command || "a required command");
  switch (error instanceof InstallerError ? error.code : "") {
    case "UNSUPPORTED_PLATFORM": return { cause: "This installer currently supports macOS only.", resolution: "Run it on macOS." };
    case "MISSING_COMMAND": return { cause: `The required ${command} command was not found.`, resolution: `Install ${command} and run the installer again.` };
    case "INVALID_COMMAND": return { cause: "The installer command was not recognized.", resolution: "Run loomforwork install or loomforwork update." };
    case "PYTHON_VERSION": return { cause: "Python 3.10 or newer is required.", resolution: "Upgrade Python and run the installer again." };
    case "GIT_ROOT": return { cause: "The current directory is not the root of the target Git repository.", resolution: "Run git rev-parse --show-toplevel, then run the installer from that directory." };
    case "NESTED_REPOSITORY": return { cause: "The target is inside another Git repository.", resolution: "Run the installer from the intended repository root." };
    case "INSTALL_TARGET_EXISTS": return { cause: "An lfw directory already exists in the target project.", resolution: "Check the existing directory and installation record before retrying." };
    case "SKILL_COLLISION": return { cause: `The installer cannot add ${item} because a skill with that name already exists.`, resolution: "Check who owns the existing skill before retrying." };
    case "MARKER_COLLISION": return { cause: `${path} already contains a Harness section marker.`, resolution: "Check the existing section and installation record before retrying." };
    case "INVALID_CONFIG": return { cause: `${path} could not be read as a valid configuration file.`, resolution: `Correct the format of ${path} and run the installer again.` };
    case "CONFIG_COLLISION": return { cause: `${item} in ${path} conflicts with an existing project setting.`, resolution: "Check the existing setting before retrying." };
    case "INVALID_RECORD": return { cause: "The Harness installation record is invalid.", resolution: "Inspect lfw/install.json before retrying. Do not delete it without checking the installed files." };
    case "MISSING_RECORD": return { cause: "No Harness installation record was found.", resolution: "Run install first if Harness is not installed in this project." };
    case "MISSING_BASELINE": return { cause: "The installation record has no baseline hashes for shared files.", resolution: null };
    case "INCOMPATIBLE_VERSION": return { cause: "This installed Harness version is not approved for a direct update.", resolution: null };
    case "MANAGED_FILE_CHANGED": return { cause: `${path} is missing or differs from the installed Harness file.`, resolution: "Review the changes and restore the installed version before retrying." };
    case "MANAGED_SKILL_CHANGED": return { cause: `${path} is missing or differs from the installed Harness skill.`, resolution: "Review the changes and restore the installed version before retrying." };
    case "SHARED_CONFLICT": return {
      cause: details.item && details.item !== details.path
        ? `The Harness setting ${item} in ${path} is missing or differs from the installed version.`
        : `The Harness managed part of ${path} was changed after installation.`,
      resolution: "Compare that part with the new Harness setting before retrying. The installer will not overwrite it.",
    };
    case "TOML_ARRAY_COMMENT": return { cause: `${item} in ${path} contains a comment that could be lost during editing.`, resolution: "Move the comment outside the array and run the update again." };
    case "UNSUPPORTED_CHANGE": return { cause: `The requested change to ${item} in ${path} is not supported by this updater.`, resolution: null };
    case "DEPENDENCY_FAILED": return { cause: `The ${display(details.stage || "dependency installation")} step failed.`, resolution: null };
    case "DATABASE_UPDATE_FAILED": return { cause: `${path}: ${display(details.reason)}`, resolution: null };
    case "DATABASE_FAILED": return { cause: "Harness database initialization or verification failed.", resolution: null };
    case "RESTORE_FAILED": return { cause: "The installer failed and could not fully restore the previous files.", resolution: "Keep the backup shown in the log and inspect the affected paths before retrying." };
    default: {
      const systemCode = error && typeof error === "object" ? error.cause?.code || error.code : undefined;
      if (systemCode === "EACCES" || systemCode === "EPERM") {
        const target = display(error.cause?.path || error.path || details.path || "the target directory");
        return { cause: `The installer could not access ${target} because permission was denied.`, resolution: "Check the permissions for that path and run the installer again." };
      }
      return { cause: "The installer encountered an unexpected error.", resolution: "See the log file for details." };
    }
  }
}

export function saveLog(projectRoot, command, error = null) {
  const body = [
    `\n=== LoomForWork ${command} ${timestamp()} ===`,
    ...events,
    error ? `Failure code: ${error.code ?? "UNEXPECTED_ERROR"}\nError: ${error.stack ?? String(error)}\nCause: ${error.cause?.stack ?? "none"}` : "Result: success",
    "",
  ].join("\n");
  let lastError;
  for (const file of [join(projectRoot, "loomforwork-install.log"), null]) {
    try {
      const target = file ?? join(mkdtempSync(join(tmpdir(), "loomforwork-log-")), "install.log");
      const existing = lstatSync(target, { throwIfNoEntry: false });
      if (existing && !existing.isFile()) throw new Error("Log target is not a regular file");
      appendFileSync(target, body, { encoding: "utf8", mode: 0o600 });
      chmodSync(target, 0o600);
      return target;
    } catch (saveError) { lastError = saveError; }
  }
  events.push(`[${timestamp()}] Could not save the diagnostic log: ${lastError}`);
  return null;
}

export function renderFailure(error, command, logPath, color = Boolean(process.stderr.isTTY && !process.env.NO_COLOR && process.env.TERM !== "dumb")) {
  const code = display(error instanceof InstallerError ? error.code : error?.code || "UNEXPECTED_ERROR");
  const { cause, resolution } = messageFor(error);
  const title = `${command === "update" ? "Update" : "Installation"} failed`;
  const sections = [
    ["Cause", cause],
    ["Resolution", logPath ? resolution : "The diagnostic log could not be saved. Check directory permissions and retry."],
    ["Log file", logPath ? display(logPath) : "Unavailable"],
  ].filter(([, value]) => value);
  if (!color) return [`✖ ${title}  ${code}`, ...sections.flatMap(([heading, value]) => ["", heading, value])].join("\n");
  const width = 74;
  const pad = (line) => `│ ${line.padEnd(width - 4)} │`;
  const lines = [{ text: `┌${"─".repeat(width - 2)}┐`, kind: "border" },
    { text: pad(`✖ ${title}${" ".repeat(Math.max(2, width - title.length - code.length - 6))}${code}`), kind: "title" },
    { text: pad(""), kind: "plain" }];
  for (const [heading, value] of sections) {
    lines.push({ text: pad(heading), kind: "heading" },
      ...wrap(value, width - 4).map((line) => ({ text: pad(line), kind: heading === "Log file" ? "path" : "plain" })),
      { text: pad(""), kind: "plain" });
  }
  lines.push({ text: `└${"─".repeat(width - 2)}┘`, kind: "border" });
  return lines.map(({ text, kind }) => {
    let styled = text;
    if (kind === "title") styled = styled.replace(`✖ ${title}`, `\x1b[31m✖ ${title}\x1b[37m`).replace(code, `\x1b[90m${code}\x1b[37m`);
    if (kind === "heading") styled = `\x1b[90m${styled}\x1b[37m`;
    if (kind === "path") styled = `\x1b[34m${styled}\x1b[37m`;
    return `\x1b[48;2;20;22;24m\x1b[37m${styled}\x1b[0m`;
  }).join("\n");
}

function wrap(value, width) {
  const words = display(value).split(/\s+/).flatMap((word) => {
    const parts = [];
    for (let index = 0; index < word.length; index += width) parts.push(word.slice(index, index + width));
    return parts;
  });
  const lines = [];
  let line = "";
  for (const word of words) {
    if (line && line.length + word.length + 1 > width) { lines.push(line); line = ""; }
    line += `${line ? " " : ""}${word}`;
  }
  if (line) lines.push(line);
  return lines;
}
