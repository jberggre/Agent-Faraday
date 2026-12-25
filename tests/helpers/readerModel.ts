// A stand-in for the model of a long reading job. It copies what qwen4-atomic did in a real run: it reads two files a step
// in the order it was given, goes on where a read was cut, and knows a file only while the file's text, or a note about
// it, is in front of it. A file it has forgotten is read again from the start, before any new one.
import { mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { asksForNotes } from "./scriptedRun.ts";
import type { Call, Mind, Reply, Sent } from "./scriptedRun.ts";

const NEXT_LINE = /\[Cut here: line (\d+) is next/;
const MORE = /lines \d+-(\d+) of (\d+), file is larger/;

export interface Habits {
  /** Does not go by its notes: asks for a file's text again, up to three times, before it moves on. */
  distrustful?: boolean;
  /** Answers the first ask for notes, or every one, with one more read, as long as it has tools. */
  ignoresAsk?: "once" | "always";
  /** Files read in one step. */
  together?: number;
  /** Like the job that finished in a real run with 40 steps: longer files, notes several times as long as asked for, and
   *  before the report it goes back for the exact line of every finding that is not in front of it. */
  exact?: boolean;
}
/** Tokens the real model wrote for each word it was allowed: 11 requests for notes took about 375 seconds. */
const TOKENS_PER_WORD = 5.9;
const NUMBER = /module(\d+)\.ts$/;
/** The one line in a file that a finding is about. */
const flawOf = (file: string): string => `const flaw = input.slice(0, limit * ${Number(NUMBER.exec(file)?.[1])}); // never checked`;

export function sourceFiles(dir: string, count = 26, size = 1): string[] {
  mkdirSync(join(dir, "src"), { recursive: true });
  return Array.from({ length: count }, (_, i) => {
    const path = `src/module${String(i).padStart(2, "0")}.ts`;
    const functions = Math.round((6 + ((i * 7) % 22)) * size);
    writeFileSync(join(dir, path), Array.from({ length: functions }, (_, n) => [
      `export function step${i}x${n}(input: string, limit: number): string {`,
      ...Array.from({ length: 12 }, (_, k) => `  const part${k} = input.slice(${k}, limit + ${n}) + " module ${i}";`),
      ...(size > 1 && n === Math.floor(functions / 2) ? [`  ${flawOf(path)}`] : []),
      "  return [part0, part1, part2].join(\",\");",
      "}",
    ].join("\n")).join("\n"));
    return path;
  });
}

/** What of the job is in view: text by file with where to go on, and the files that notes speak about. */
function inView(request: Sent, files: string[]) {
  const text = new Map<string, { next?: number }>();
  const noted = new Set<string>();
  let calls: Call[] = [];
  let at = 0;
  for (const message of request.messages.slice(1)) {
    if (message.tool_calls) {
      calls = message.tool_calls.map((call) => call.function);
      at = 0;
    }
    const content = message.content ?? "";
    if (message.role === "tool") {
      const path = String(calls[at++]?.arguments.path ?? "");
      if (/^\d+\t/.test(content)) {
        const more = MORE.exec(content);
        const next = Number(NEXT_LINE.exec(content)?.[1] ?? (more ? Number(more[1]) + 1 : 0));
        text.set(path, next ? { next } : {});
      } else if (/still above|your notes/i.test(content)) noted.add(path);
    } else {
      for (const file of files) if (content.includes(`${file}: uses`)) noted.add(file);
    }
  }
  return { text, noted };
}

export function readerModel(files: string[], habits: Habits = {}) {
  const seen = { reads: [] as string[], notes: 0, back: 0, written: [] as number[] };
  const again = new Map<string, number>();
  let ignored = 0;
  const flaws = new Map<string, number>();
  const wentBack = new Set<string>();
  const mind: Mind = (request): Reply => {
    const { text, noted } = inView(request, files);
    const last = request.messages.at(-1)?.content ?? "";
    if (habits.exact) {
      for (const message of request.messages) {
        if (message.role !== "tool") continue;
        for (const found of (message.content ?? "").matchAll(/^(\d+)\t  const flaw = input\.slice\(0, limit \* (\d+)\)/gm)) flaws.set(files[Number(found[2])], Number(found[1]));
      }
    }
    const known = (file: string) => (text.has(file) && !text.get(file)?.next) || (noted.has(file) && !text.get(file)?.next && (!habits.distrustful || (again.get(file) ?? 0) >= 3));
    if (/^This is your last step/.test(last)) return { text: files.every(known) ? "FINISHED\nAll files read." : "NOT FINISHED\nSome files are left." };
    const read = (call: Call) => {
      const file = String(call.arguments.path);
      if (noted.has(file)) again.set(file, (again.get(file) ?? 0) + 1);
      seen.reads.push(`${file}#${String(call.arguments.offset ?? 1)}`);
      return call;
    };
    const calls: Call[] = [];
    for (const file of files) {
      if (calls.length === (habits.together ?? 2)) break;
      if (known(file)) continue;
      const next = text.get(file)?.next;
      calls.push({ name: "fs_read", arguments: { path: file, ...(next ? { offset: next } : {}) } });
    }
    if (asksForNotes(request) || last.startsWith("That call was not run")) {
      if ((habits.ignoresAsk === "always" && request.tools?.length) || (habits.ignoresAsk === "once" && ignored++ === 0)) return { calls };
      seen.notes++;
      if (habits.exact) {
        const written = longNotes(request, files, flaws);
        seen.written.push(written.length);
        return { text: written };
      }
      return { text: [...text.keys()].map((file) => `${file}: uses slice in every step function, which reads past the end of the text; the limit is never checked. The joined parts are not escaped (line 14).`).join("\n") };
    }
    if (calls.length === 0 && habits.exact) {
      const inFront = request.messages.map((m) => m.content ?? "").join("\n");
      const missing = [...flaws].filter(([file]) => !wentBack.has(file) && !inFront.includes(flawOf(file))).slice(0, habits.together ?? 2);
      for (const [file] of missing) wentBack.add(file);
      seen.back += missing.length;
      if (missing.length > 0) return { calls: missing.map(([file, line]) => ({ name: "fs_read_range", arguments: { path: file, startLine: line - 10, endLine: line + 10 } })) };
    }
    if (calls.length === 0) return { text: "Ten fixes, one for each of ten files." };
    return { calls: calls.map(read) };
  };
  return { mind, seen };
}

/** Notes as long as the real model made them for the words it was allowed, cut where Faraday's limit cuts them. */
function longNotes(request: Sent, files: string[], flaws: Map<string, number>): string {
  const ask = request.messages.at(-1)?.content ?? "";
  const going = files.filter((file) => ask.includes(file));
  const [perFile = 60, rest = 60] = [...ask.matchAll(/at most (\d+) words/g)].map((found) => Number(found[1]));
  const prose = (words: number) => "each step function cuts its input and joins the parts again; ".repeat(100).slice(0, Math.round(words * TOKENS_PER_WORD * 3.6));
  const findings = /FINDING/.test(ask) ? going.filter((file) => flaws.has(file)).map((file) => `FINDING ${file}:${flaws.get(file)} the limit is multiplied and never checked`) : [];
  const text = [...findings, ...going.map((file) => `${file}: uses slice. ${prose(perFile)}${flaws.has(file) ? ` Likely flaw at line ${flaws.get(file)}.` : ""}`), prose(rest)].join("\n");
  return text.slice(0, Math.round((request.options?.num_predict ?? 1500) * 3.6));
}
