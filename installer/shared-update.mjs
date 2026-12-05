import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { applyEdits, modify } from "jsonc-parser";
import { edit as editToml, initSync, parse as parseToml } from "@rainbowatcher/toml-edit-js";
import { InstallerError } from "./diagnostics.mjs";

initSync();
const read = (path) => readFileSync(path, "utf8");
const fail = (path, reason, code = "SHARED_CONFLICT", item = path) => {
  throw new InstallerError(code, { path, item }, `${path}: ${reason}`);
};
const own = (object, key) => Object.prototype.hasOwnProperty.call(object, key);
const equal = (a, b) => JSON.stringify(a) === JSON.stringify(b);
const markers = {
  "AGENTS.md": ["<!-- lfw:start -->", "<!-- lfw:end -->"],
  ".gitignore": ["# lfw:start", "# lfw:end"],
};
const hookPaths = {
  UserPromptSubmit: "lfw/bin/harness-user-prompt-submit",
  PostToolUse: "lfw/bin/harness-post-tool-use",
  Stop: "lfw/bin/harness-stop",
};
function stable(value) {
  if (Array.isArray(value)) return value.map(stable);
  if (value && typeof value === "object") return Object.fromEntries(
    Object.keys(value).sort().map((key) => [key, stable(value[key])]));
  return value;
}
export function contentHash(value) {
  const content = typeof value === "string" ? value : JSON.stringify(stable(value));
  return `sha256:${createHash("sha256").update(content).digest("hex")}`;
}
export function hashesFor(desired) {
  return {
    "AGENTS.md": contentHash(desired["AGENTS.md"]),
    ".gitignore": contentHash(desired[".gitignore"]),
    ".codex/hooks.json": Object.fromEntries(Object.entries(desired[".codex/hooks.json"])
      .map(([key, value]) => [key, contentHash(value)])),
    ".codex/config.toml": Object.fromEntries(Object.entries(desired[".codex/config.toml"])
      .map(([key, value]) => [key, contentHash(value)])),
    "package.json": Object.fromEntries(Object.entries(desired["package.json"])
      .map(([key, value]) => [key, contentHash(value)])),
  };
}
function markedParts(text, path) {
  const [start, end] = markers[path];
  const first = text.indexOf(start);
  const last = text.indexOf(end, first + start.length);
  if (first < 0 || last < first || text.indexOf(start, first + start.length) >= 0 ||
      text.indexOf(end, last + end.length) >= 0 || text[first + start.length] !== "\n" || text[last - 1] !== "\n") {
    fail(path, "하네스 구획 표시가 없거나 중복됨");
  }
  return { from: first + start.length + 1, to: last - 1,
    content: text.slice(first + start.length + 1, last - 1) };
}
export function markedContent(text, path) { return markedParts(text, path).content; }
function replaceMarked(text, path, oldHash, newBody, verifyUnchanged) {
  const unchanged = oldHash === contentHash(newBody);
  if (unchanged && !verifyUnchanged) return text;
  const part = markedParts(text, path);
  if (contentHash(part.content) !== oldHash) fail(path, "사용자가 하네스 구획 안을 수정함");
  if (unchanged) return text;
  return text.slice(0, part.from) + newBody + text.slice(part.to);
}
function jsonEdit(text, path, value, filename) {
  const edits = modify(text, path, value, { formattingOptions: { insertSpaces: true, tabSize: 2, eol: "\n" } });
  const output = applyEdits(text, edits);
  try { JSON.parse(output); } catch { fail(filename, "편집 결과 JSON 형식이 잘못됨", "INVALID_CONFIG"); }
  return output;
}
function patchJsonValue(text, path, previous, next, filename) {
  if (equal(previous, next)) return text;
  if (previous && next && typeof previous === "object" && typeof next === "object" &&
      !Array.isArray(previous) && !Array.isArray(next)) {
    for (const key of new Set([...Object.keys(previous), ...Object.keys(next)])) {
      text = patchJsonValue(text, [...path, key], previous[key], next[key], filename);
    }
    return text;
  }
  return jsonEdit(text, path, next, filename);
}
function updateHooks(text, baseline, desired, verifyUnchanged) {
  let parsed;
  try { parsed = JSON.parse(text); } catch { fail(".codex/hooks.json", "현재 JSON 형식이 잘못됨", "INVALID_CONFIG"); }
  if (!parsed?.hooks || typeof parsed.hooks !== "object") fail(".codex/hooks.json", "hooks 객체가 없음", "INVALID_CONFIG");
  for (const [event, oldHash] of Object.entries(baseline)) {
    const newEntry = desired[event];
    if (!newEntry) fail(".codex/hooks.json", `${event} 삭제는 지원하지 않음`, "UNSUPPORTED_CHANGE", event);
    if (contentHash(newEntry) === oldHash && !verifyUnchanged) continue;
    const commandPath = hookPaths[event];
    if (!commandPath) fail(".codex/hooks.json", `${event} 하네스 훅 식별 규칙이 없음`, "UNSUPPORTED_CHANGE", event);
    const entries = parsed.hooks[event];
    if (!Array.isArray(entries)) fail(".codex/hooks.json", `${event} 목록이 없음`, "SHARED_CONFLICT", event);
    const indices = entries.flatMap((entry, index) =>
      entry?.hooks?.some((hook) => typeof hook.command === "string" && hook.command.includes(commandPath)) ? [index] : []);
    if (indices.length !== 1) fail(".codex/hooks.json", `${event}의 기존 하네스 훅을 한 개로 식별할 수 없음`, "SHARED_CONFLICT", event);
    const currentEntry = entries[indices[0]];
    if (contentHash(currentEntry) !== oldHash) fail(".codex/hooks.json", `${event} 하네스 훅을 사용자가 수정함`, "SHARED_CONFLICT", event);
    text = patchJsonValue(text, ["hooks", event, indices[0]], currentEntry, newEntry, ".codex/hooks.json");
    parsed = JSON.parse(text);
  }
  for (const [event, entry] of Object.entries(desired)) {
    if (own(baseline, event)) continue;
    if (parsed.hooks[event] !== undefined) fail(".codex/hooks.json", `${event} 새 이벤트와 사용자 설정 충돌`, "CONFIG_COLLISION", event);
    text = jsonEdit(text, ["hooks", event], [entry], ".codex/hooks.json");
    parsed = JSON.parse(text);
  }
  return text;
}
function tomlArrayHasComment(text, server, key) {
  const header = `[mcp_servers.${server}]`;
  const start = text.indexOf(header);
  if (start < 0) return true;
  const nextHeader = text.indexOf("\n[", start + header.length);
  const section = text.slice(start, nextHeader < 0 ? undefined : nextHeader);
  const match = section.match(new RegExp(`(?:^|\\n)\\s*${key}\\s*=\\s*\\[`));
  if (!match) return true;
  const arrayStart = match.index + match[0].length;
  let quote = null;
  let escaped = false;
  for (let index = arrayStart; index < section.length; index++) {
    const char = section[index];
    if (quote) {
      if (quote === '"' && char === "\\" && !escaped) { escaped = true; continue; }
      if (char === quote && !escaped) quote = null;
      escaped = false;
    } else if (char === '"' || char === "'") quote = char;
    else if (char === "#") return true;
    else if (char === "]") return false;
  }
  return true;
}
function updateConfig(text, baseline, desired, legacyHarnessRoot) {
  let parsed;
  try { parsed = parseToml(text); } catch { fail(".codex/config.toml", "현재 TOML 형식이 잘못됨", "INVALID_CONFIG"); }
  for (const [server, oldHash] of Object.entries(baseline)) {
    const nextTable = desired[server];
    if (!nextTable) fail(".codex/config.toml", `${server} 삭제는 지원하지 않음`, "UNSUPPORTED_CHANGE", server);
    if (!legacyHarnessRoot && contentHash(nextTable) === oldHash) continue;
    const currentTable = parsed.mcp_servers?.[server];
    if (!currentTable) fail(".codex/config.toml", `${server} 서버가 없음`, "SHARED_CONFLICT", server);
    if (legacyHarnessRoot && currentTable.cwd !== legacyHarnessRoot) {
      fail(".codex/config.toml", `${server}.cwd가 설치 경로와 다름`, "SHARED_CONFLICT", `${server}.cwd`);
    }
    const baselineTable = legacyHarnessRoot ? { ...currentTable, cwd: "__LFW_CWD__" } : currentTable;
    if (contentHash(baselineTable) !== oldHash) {
      fail(".codex/config.toml", `${server} 하네스 서버 설정을 사용자가 수정함`, "SHARED_CONFLICT", server);
    }
    for (const key of new Set([...Object.keys(currentTable), ...Object.keys(nextTable)])) {
      const oldValue = currentTable[key];
      const nextValue = nextTable[key];
      if (equal(oldValue, nextValue)) continue;
      if (!own(nextTable, key)) fail(".codex/config.toml", `${server}.${key} 삭제는 지원하지 않음`, "UNSUPPORTED_CHANGE", `${server}.${key}`);
      const path = `mcp_servers.${server}.${key}`;
      if (Array.isArray(nextValue)) {
        if (tomlArrayHasComment(text, server, key)) fail(".codex/config.toml", `${server}.${key} 배열 안에 주석이 있음`, "TOML_ARRAY_COMMENT", `${server}.${key}`);
        if (!Array.isArray(oldValue) || !equal(nextValue.slice(0, oldValue.length), oldValue)) {
          fail(".codex/config.toml", `${server}.${key} 배열의 추가 외 변경은 지원하지 않음`, "UNSUPPORTED_CHANGE", `${server}.${key}`);
        }
        for (let index = oldValue.length; index < nextValue.length; index++) {
          text = editToml(text, `${path}.[${index}]`, nextValue[index]);
        }
      } else {
        text = editToml(text, path, nextValue);
      }
      try { parsed = parseToml(text); } catch { fail(".codex/config.toml", "편집 결과 TOML 형식이 잘못됨", "INVALID_CONFIG"); }
    }
  }
  for (const server of Object.keys(desired)) {
    if (!own(baseline, server)) fail(".codex/config.toml", `${server} 새 서버 추가는 지원하지 않음`, "UNSUPPORTED_CHANGE", server);
  }
  return text;
}
function updatePackage(text, baseline, desired, verifyUnchanged) {
  let parsed;
  try { parsed = JSON.parse(text); } catch { fail("package.json", "현재 JSON 형식이 잘못됨", "INVALID_CONFIG"); }
  if (!parsed.scripts || typeof parsed.scripts !== "object") fail("package.json", "scripts 객체가 없음", "INVALID_CONFIG");
  for (const key of new Set([...Object.keys(baseline), ...Object.keys(desired)])) {
    const oldHash = baseline[key];
    const newValue = desired[key];
    const unchanged = own(desired, key) && contentHash(newValue) === oldHash;
    if (unchanged && !verifyUnchanged) continue;
    if (oldHash === undefined && own(parsed.scripts, key)) fail("package.json", `scripts.${key}를 사용자가 수정함`, "CONFIG_COLLISION", `scripts.${key}`);
    if (oldHash !== undefined && (!own(parsed.scripts, key) || contentHash(parsed.scripts[key]) !== oldHash)) {
      fail("package.json", `scripts.${key}를 사용자가 수정함`, "SHARED_CONFLICT", `scripts.${key}`);
    }
    if (unchanged) continue;
    text = jsonEdit(text, ["scripts", key], newValue, "package.json");
    parsed = JSON.parse(text);
  }
  return text;
}
export function planSharedUpdate(projectRoot, baseline, desired, { legacyHarnessRoot } = {}) {
  if (!baseline || typeof baseline["AGENTS.md"] !== "string" || typeof baseline[".gitignore"] !== "string" ||
      !baseline[".codex/hooks.json"] || !baseline[".codex/config.toml"] || !baseline["package.json"]) {
    fail("lfw/install.json", "설치 당시 공유 파일 해시가 없음", "MISSING_BASELINE");
  }
  const originals = Object.fromEntries(Object.keys(desired).map((path) => [path, read(join(projectRoot, path))]));
  const verifyUnchanged = Boolean(legacyHarnessRoot);
  const results = {
    "AGENTS.md": replaceMarked(originals["AGENTS.md"], "AGENTS.md", baseline["AGENTS.md"], desired["AGENTS.md"], verifyUnchanged),
    ".gitignore": replaceMarked(originals[".gitignore"], ".gitignore", baseline[".gitignore"], desired[".gitignore"], verifyUnchanged),
    ".codex/hooks.json": updateHooks(originals[".codex/hooks.json"], baseline[".codex/hooks.json"], desired[".codex/hooks.json"], verifyUnchanged),
    ".codex/config.toml": updateConfig(originals[".codex/config.toml"], baseline[".codex/config.toml"], desired[".codex/config.toml"], legacyHarnessRoot),
    "package.json": updatePackage(originals["package.json"], baseline["package.json"], desired["package.json"], verifyUnchanged),
  };
  JSON.parse(results[".codex/hooks.json"]);
  parseToml(results[".codex/config.toml"]);
  JSON.parse(results["package.json"]);
  return { originals, results };
}
