#!/usr/bin/env bun
import { resolve } from "node:path";
import { recordStage, renderFailure, saveLog } from "./diagnostics.mjs";

const [, , command, ...options] = process.argv;
const projectRoot = resolve(process.cwd());

try {
  recordStage("Load installer");
  const { runInstaller } = await import("./main.ts");
  await runInstaller(command, options);
  if (command !== "uninstall") saveLog(projectRoot, command || "unknown");
} catch (error) {
  if (command === "uninstall") {
    console.error(error instanceof Error ? error.message : String(error));
  } else {
    const logPath = saveLog(projectRoot, command || "unknown", error);
    console.error(renderFailure(error, command, logPath));
  }
  process.exitCode = 1;
}
