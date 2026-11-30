#!/usr/bin/env bun
import { resolve } from "node:path";
import { recordStage, renderFailure, saveLog } from "./diagnostics.mjs";

const command = process.argv[2];
const projectRoot = resolve(process.cwd());

try {
  recordStage("Load installer");
  const { runInstaller } = await import("./main.ts");
  await runInstaller(command);
  saveLog(projectRoot, command || "unknown");
} catch (error) {
  const logPath = saveLog(projectRoot, command || "unknown", error);
  console.error(renderFailure(error, command, logPath));
  process.exitCode = 1;
}
