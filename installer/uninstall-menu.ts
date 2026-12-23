import { emitKeypressEvents } from "node:readline";
import { createInterface } from "node:readline/promises";

export const removalModes = [
  {
    label: "Standard uninstall",
    description: ["Remove files and settings matching the installation record.", "Preserve shared data."],
  },
  {
    label: "Force uninstall",
    description: ["Remove identifiable files and settings, even if modified.", "Preserve shared data."],
  },
  {
    label: "Complete uninstall",
    description: ["Perform a force uninstall.", "Permanently delete this repository’s shared data."],
  },
] as const;
export type RemovalMode = 0 | 1 | 2;

export async function chooseRemovalMode(): Promise<RemovalMode | undefined> {
  const { stdin, stdout } = process;
  if (!stdin.isTTY || !stdout.isTTY) {
    throw new Error("Run this command in an interactive terminal to select an uninstall mode.");
  }
  emitKeypressEvents(stdin);
  const wasRaw = stdin.isRaw;
  return new Promise((resolve) => {
    let selection = 0;
    let frameHeight = 0;
    let frameWidth = 0;
    let frameColumns = 0;
    const dim = process.env.NO_COLOR === undefined
      ? (line: string) => `\x1b[2m${line}\x1b[22m`
      : (line: string) => line;

    function draw() {
      const columns = stdout.columns || 80;
      const divider = "─".repeat(Math.min(columns, 46));
      const options = removalModes.flatMap(({ label, description }, index) => [
        { text: `${index === selection ? "❯" : " "} ${label}` },
        ...description.map(line => ({ text: `  ${line}`, dimmed: true })),
        { text: "" },
      ]);
      const lines: { text: string; dimmed?: boolean }[] = [
        { text: "loomforwork / Uninstall" },
        { text: divider },
        { text: "" },
        { text: "Select an uninstall mode." },
        { text: "" },
        ...options,
        { text: "↑↓ Navigate · Enter Select · Esc Cancel" },
        { text: "" },
        { text: divider },
        { text: "ⓘ Preview what will be removed before proceeding:" },
        { text: "  loomforwork uninstall --dry-run" },
      ];

      // A narrow or resized terminal may have wrapped the previous frame.
      if (frameHeight && columns === frameColumns && columns >= frameWidth) {
        stdout.write(`\x1b[${frameHeight}F\x1b[J`);
      }
      stdout.write(lines.map(line => line.dimmed ? dim(line.text) : line.text).join("\n") + "\n");
      frameHeight = lines.length;
      frameColumns = columns;
      frameWidth = Math.max(...lines.map(line => line.text.length));
    }
    function finish(value?: RemovalMode) {
      stdin.off("keypress", onKey);
      stdin.off("end", onEnd);
      stdin.setRawMode(wasRaw);
      stdin.pause();
      resolve(value);
    }
    const onEnd = () => finish();
    function onKey(_input: string, key: { name?: string; ctrl?: boolean }) {
      if (key.name === "return" || key.name === "enter") return finish(selection as RemovalMode);
      if (key.name === "escape" || (key.ctrl && ["c", "d"].includes(key.name ?? ""))) return finish();
      if (key.name !== "up" && key.name !== "down") return;
      selection = (selection + (key.name === "up" ? 2 : 1)) % removalModes.length;
      draw();
    }
    stdin.setRawMode(true);
    stdin.on("keypress", onKey);
    stdin.once("end", onEnd);
    draw();
    stdin.resume();
  });
}

export async function confirmRemoval(prompt: string, expected: string): Promise<boolean> {
  if (!process.stdin.isTTY || !process.stdout.isTTY) {
    throw new Error("Run this command in an interactive terminal to confirm the uninstall.");
  }
  const input = createInterface({ input: process.stdin, output: process.stdout });
  try {
    return (await input.question(prompt)) === expected;
  } finally {
    input.close();
  }
}
