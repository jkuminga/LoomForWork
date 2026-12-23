import { isAbsolute, relative, sep } from "node:path";
import { removalModes, type RemovalMode } from "./uninstall-menu.ts";
import { dependencyDirectories, type Plan } from "./uninstall-plan.ts";

const ansiStyles = {
  bold: [1, 22],
  dim: [2, 22],
  red: [31, 39],
  green: [32, 39],
  gray: [90, 39],
  yellow: [33, 39],
} as const;
type Style = (name: keyof typeof ansiStyles, text: string) => string;

type Node = { children: Map<string, Node>; directory?: boolean; targetCount: number };
const node = (): Node => ({ children: new Map(), targetCount: 0 });

function insert(root: Node, parts: string[], directory = false) {
  let current = root;
  current.targetCount++;
  for (const part of parts) {
    let child = current.children.get(part);
    if (!child) {
      child = node();
      current.children.set(part, child);
    }
    current = child;
    current.targetCount++;
  }
  current.directory ||= directory;
}

function branches(labels: string[], style: Style, prefix = "  "): string[] {
  return labels.map((label, index) => {
    const connector = prefix + (index === labels.length - 1 ? "└──" : "├──");
    return `${style("dim", connector)} ${label}`;
  });
}

function renderTree(root: Node, style: Style, prefix: string, depth: number, maxSiblings: number, markBranches = true): string[] {
  const entries = [...root.children];
  const visible = entries.slice(0, maxSiblings);
  const omitted = entries.slice(visible.length).reduce((sum, [, item]) => sum + item.targetCount, 0);
  const labels = visible.map(([label, item]) =>
    item.directory || (markBranches && item.children.size) ? `${label}/` : label);
  if (omitted) labels.push(`… ${omitted} more`);
  const rows = branches(labels, style, prefix);
  return rows.flatMap((row, index) => {
    const item = visible[index]?.[1];
    if (!item?.children.size || depth === 1) return [row];
    const indent = prefix + (index === rows.length - 1 ? "    " : "│   ");
    return [row, ...renderTree(item, style, indent, depth - 1, 4, markBranches)];
  });
}

function formatPath(root: string, path: string): string {
  if (!isAbsolute(path)) return path;
  const local = relative(root, path);
  return local && local !== ".." && !local.startsWith(`..${sep}`) && !isAbsolute(local) ? local : path;
}

function plannedRemovals(plan: Plan, root: string, style: Style): string[] {
  const harness = node();
  const skills = node();
  const settings = node();
  const empty = node();
  const shared: string[] = [];

  for (const item of plan.remove) {
    const path = formatPath(root, item.path);
    if (item.selection || item.range) {
      insert(settings, [path, item.selection ? item.selection.join(".") : "Harness section"]);
    } else if (item.onlyIfEmpty) {
      insert(empty, path.split(sep), true);
    } else if (path.startsWith("lfw/")) {
      insert(harness, path.split(sep).slice(1), dependencyDirectories.some(directory => directory === path));
    } else if (path.startsWith(".agents/skills/")) {
      insert(skills, path.split(sep).slice(2));
    } else {
      shared.push(`${path}/`);
    }
  }

  const groups: string[][] = [];
  if (harness.targetCount) groups.push(["  lfw/", ...renderTree(harness, style, "  ", 3, 15)]);
  if (skills.targetCount) groups.push(["  .agents/skills/", ...renderTree(skills, style, "  ", 1, 4)]);
  if (settings.targetCount) groups.push(["  Configuration entries", ...renderTree(settings, style, "  ", 2, 5, false)]);
  if (empty.targetCount) groups.push([`  Directory cleanup ${style("dim", "(only if empty)")}`, ...renderTree(empty, style, "  ", 2, 5)]);
  if (shared.length) groups.push(["  Shared data", ...branches(shared, style)]);
  return groups.length ? groups.flatMap((group, index) => index ? ["", ...group] : group) : ["  None"];
}

function reasonLines(reasons: string[], style: Style, labelStyle?: keyof typeof ansiStyles): string[] {
  if (!reasons.length) return ["  None"];
  return reasons.flatMap((message, index) => {
    const split = message.indexOf(": ");
    const rows = split < 0 ? [`  ${message}`] : [
      `  ${labelStyle ? style(labelStyle, message.slice(0, split)) : message.slice(0, split)}`,
      ...message.slice(split + 2).split("\n").map((part, row) => `${row ? "      " : style("dim", "  └──") + " "}${part}`),
    ];
    return index ? ["", ...rows] : rows;
  });
}

export function renderUninstallPreview(
  plan: Plan, mode: RemovalMode, root: string, columns: number, dryRun: boolean, color = false,
): string {
  const style: Style = (name, text) => {
    if (!color) return text;
    const [start, end] = ansiStyles[name];
    return `\x1b[${start}m${text}\x1b[${end}m`;
  };
  const divider = "─".repeat(Math.min(columns || 80, 56));
  const blockedPaths = new Set(plan.blocked.flatMap(blocker => blocker.path ? [formatPath(root, blocker.path)] : []));
  const preservedPaths = plan.preserve.map(path => formatPath(root, path)).filter(path => !blockedPaths.has(path));
  const counts = [
    { label: "To remove", value: plan.remove.length, color: "red" },
    { label: "Preserved", value: preservedPaths.length, color: "green" },
    { label: "Skipped", value: plan.skipped.length, color: "gray" },
  ] as const;
  const overviewRow = (cell: (item: typeof counts[number]) => string) =>
    "  " + counts.map((item, index) => {
      const text = cell(item);
      const padding = index === counts.length - 1 ? "" : " ".repeat(Math.max(0, 14 - text.length));
      return style(item.color, text) + padding;
    }).join("");
  const overview = columns > 0 && columns < 44
    ? counts.map(({ label, value, color }) => `  ${style(color, label)}${" ".repeat(11 - label.length)}${style(color, String(value))}`)
    : [
        overviewRow(item => item.label),
        overviewRow(item => String(item.value).padStart(5)),
      ];

  const lines = [
    "", "", divider, "",
    `${style("bold", "loomforwork")} ${style("dim", "/ Uninstall")}`, divider, "",
    style("bold", `${removalModes[mode].label} preview`), "",
    "Review the planned changes to this repository.", "No changes have been made.", "", ...overview,
    "", divider, "",
  ];

  if (plan.blocked.length) {
    lines.push(
      style("yellow", "! LoomForWork cannot be uninstalled"),
      "These issues prevent the entire uninstall. No files will be removed.", "",
      ...reasonLines(plan.blocked.map(blocker => blocker.message), style, "gray"),
    );
    if (mode === 0) {
      lines.push("", "→ Try Force uninstall to proceed.", "  Shared data will be preserved.");
    }
  } else {
    const preserved = preservedPaths.slice(0, 8).map(path => path === ".git/harness-data" && mode !== 2
      ? `${path}/` : path);
    if (preservedPaths.length > preserved.length) preserved.push(`… ${preservedPaths.length - preserved.length} more`);
    preserved.push("Other project files and unrelated settings");
    lines.push(
      style("red", "− Planned removals"), "", ...plannedRemovals(plan, root, style),
      "", divider, "", style("green", "✓ Preserved"), "", ...branches(preserved, style),
      "", style("gray", "○ Skipped"), "", ...reasonLines(plan.skipped, style),
    );
    if (mode === 2) lines.push("", "! Shared data cannot be recovered after permanent deletion.");
  }

  lines.push("", divider, "");
  if (dryRun) lines.push(style("dim", "ⓘ Preview complete. No changes were made."));
  return lines.join("\n").trimEnd();
}
