// Keeps the full output of a run's commands. The model gets a shortened copy, and can look further into the full one
// instead of running a slow command, such as a test suite, a second time.

import { clampText } from "@faraday/protocol";
import { TOOL_RESULT_CAP } from "./context.ts";

const KEEP = 12;

/** Saves the output and returns what the tool replies. The note comes first, because the middle and end may be cut. */
export function keepOutput(outputs: Map<string, string> | undefined, output: string, hint: string | null): string {
  const notes: string[] = [];
  if (outputs && output.length > TOOL_RESULT_CAP - 600) {
    const id = `cmd_${1 + Math.max(0, ...[...outputs.keys()].map((key) => Number(key.slice(4))))}`;
    outputs.set(id, output);
    for (const old of [...outputs.keys()].slice(0, -KEEP)) outputs.delete(old);
    notes.push(`[Long output, ${output.split("\n").length} lines, kept as ${id}. To see more of it use process with action=logs id=${id} and find or lines. Do not run the command again just to read it.]`);
  }
  if (hint) notes.push(`[${hint}]`);
  return [...notes, clampText(output, 40_000)].join("\n");
}

/** Few hits get enough lines below them to hold the reason why a test failed. */
const FEW_HITS = 3;
const LINES_BELOW = { few: 16, many: 2 };

/** Part of a kept output: the lines with some text in them and some lines after each, or the last lines. */
export function readOutput(id: string, output: string, options: { lines?: number; find?: string }): string {
  const all = output.split("\n");
  const wanted = Math.max(1, options.lines ?? 80);
  let shown: number[];
  if (options.find) {
    const needle = options.find.toLowerCase();
    const hits = all.flatMap((line, i) => (line.toLowerCase().includes(needle) ? [i] : []));
    const below = hits.length <= FEW_HITS ? LINES_BELOW.few : LINES_BELOW.many;
    const near = new Set(hits.flatMap((hit) => Array.from({ length: below + 1 }, (_, i) => hit + i)));
    shown = [...near].filter((i) => i < all.length).sort((a, b) => a - b).slice(0, wanted);
    if (shown.length === 0) return `${id}: no line contains "${options.find}" (${all.length} lines).`;
  } else shown = all.map((_, i) => i).slice(-wanted);
  return [`${id}: ${shown.length} of ${all.length} lines`, ...shown.map((i) => `${i + 1}\t${all[i]}`)].join("\n");
}
