// Notices when a run goes back and forth: the same tests keep failing although files change in between, or a change is
// made, undone and made again. A model that acts without a word can do that until its steps run out. Asked to write down
// what the task says and which side is wrong, it mostly sees the mistake at once. So it is asked to, once for each problem,
// and when the same problem still comes back after that, the run ends with a report instead of using up its steps.

import type { ModelResponse } from "./models.ts";

/** This many checks in a row, with changes to files between them, may show the same test failing. */
export const SAME_FAILURE = 3;
/** Decisions in one run. After the last one the run may go on, but it gets no further ones. */
export const DECISIONS_MAX = 3;
export const DECISION_MAX_TOKENS = 1200;
/** A shorter reply does not hold a decision. */
const DECISION_MIN_CHARS = 40;
/** Changes without a line of at least this many characters, such as a lone bracket, are too common to compare. */
const TELLING_CHARS = 8;
const NAMES_SHOWN = 6;
/** With more failing tests than this, a few shared causes are likely, and a line for each test costs more than it brings. */
export const MANY_FAILURES = 5;
/** Looks at the same failures, by searching the log or running the tests again, with no change to a file in between. */
export const LOOKS_MAX = 6;
const GROUPS_SHOWN = 4;
const EXAMPLE_CHARS = 260;
/** Lines below a failure that may hold its reason. */
const REASON_LINES = 24;

export interface Progress {
  /** Changes to files so far. */
  edits: number;
  /** How many changes there were when each problem was last seen, and how often it was seen since the last decision. */
  problems: Map<string, { count: number; seenAt: number }>;
  /** Problems a decision was already written for. */
  decided: Set<string>;
  /** Problems the model decided to leave: they are not part of the task, or the task doesn't settle them. */
  left: Set<string>;
  /** The lowest number of failures any check gave. */
  lowest: number;
  decisions: number;
  /** The failures of the latest check that named any, and the number it gave. */
  latest: { names: string[]; failed: number | null };
  /** Each change by what it took out and put in, with the number of the change that made it last. */
  changes: Map<string, number>;
  /** Test files this run wrote or changed. */
  ownTests: Set<string>;
  advised: boolean;
  /** Looks at the latest failures since the last change to a file or the last decision. */
  looks: number;
  /** How many changes there were at the latest check that failed. */
  checkedAt: number;
  /** What the failing tests said, put together, from the latest check that showed it. */
  reasons: string;
  /** The latest command that showed test results, to run again when the last change is still unchecked. */
  check: { name: string; arguments: Record<string, unknown>; counted: boolean } | null;
}

export const createProgress = (): Progress => ({
  edits: 0, problems: new Map(), decided: new Set(), left: new Set(), lowest: Infinity, decisions: 0, latest: { names: [], failed: null }, changes: new Map(), ownTests: new Set(), advised: false, looks: 0, checkedAt: -1, reasons: "", check: null,
});

export interface TestResults {
  /** Names of failing tests, as far as they are shown. */
  names: string[];
  /** How many failed, when the output says so. */
  failed: number | null;
}

const FAILURES = [
  /^(\s*)not ok \d+ -? ?(.+)$/, // TAP
  /^(\s*)[✖✕×✗] (.+)$/, // node, jest, vitest, mocha
  /^(\s*)FAILED (\S+::.+?)(?: - .*)?$/, // pytest
  /^(\s*)--- FAIL: (\S+)/, // go
  /^(\s*)test (\S+) \.\.\. FAILED$/, // cargo
  /^(\s*)(?:FAIL|ERROR): (\w+ \(.+\))$/, // unittest
];
const COUNTS = [/^\s*(?:#|ℹ) fail (\d+)\s*$/, /^\s*Tests:?\s.*?\b(\d+) failed\b/, /^=+ .*?\b(\d+) failed\b/, /^test result: .*?\b(\d+) failed\b/];
const ALL_PASSED = [/^\s*Tests:?\s+(?!.*failed).*\bpassed\b/, /^=+ (?!.*(?:failed|error)).*\bpassed\b/];

export function readTestResults(output: string): TestResults {
  const found: Array<{ indent: number; name: string }> = [];
  let failed: number | null = null;
  for (const line of output.split("\n")) {
    // node's own summary, above failures it lists a second time.
    if (/^✖ failing tests:/.test(line)) break;
    for (const pattern of COUNTS) {
      const count = pattern.exec(line);
      if (count) failed = Number(count[1]);
    }
    if (failed === null && ALL_PASSED.some((pattern) => pattern.test(line))) failed = 0;
    const match = FAILURES.map((pattern) => pattern.exec(line)).find(Boolean);
    if (!match || /# (?:TODO|SKIP)\b/i.test(line)) continue;
    const indent = match[1].length;
    const name = match[2].replace(/\s*\(\d+(?:\.\d+)?\s?m?s\)\s*$/, "").trim();
    // A group fails because a test in it fails, and is listed below its tests, further to the left.
    const inside = (found.at(-1)?.indent ?? 0) > indent;
    if (inside) found.forEach((item) => { item.indent = Math.min(item.indent, indent); });
    else found.push({ indent, name });
  }
  return { names: [...new Set(found.map((item) => item.name))], failed };
}

export interface FailureGroup {
  names: string[];
  /** What the first of them said. */
  example: string;
}

/** Why the test on this line failed, as far as the lines below it say so. */
function reasonBelow(lines: string[], at: number): string {
  const block: string[] = [];
  for (const line of lines.slice(at + 1, at + 1 + REASON_LINES)) {
    if (/^\s*(?:ok \d|# |\.\.\.$|[✔✓] |test at )/.test(line) || FAILURES.some((pattern) => pattern.test(line))) break;
    block.push(line.trim());
  }
  const error = block.findIndex((line) => line.startsWith("error: "));
  // Only TAP has a "---" line, with the reason further down, under "error:".
  if (error < 0 && block[0] === "---") return "";
  const text = error < 0 ? block : [block[error].slice(7).replace(/^[|>]-?$/, ""), ...block.slice(error + 1)];
  const end = text.findIndex((line, i) => i > 0 && /^(?:code|name|stack|expected|actual|operator): |^at .*[:(]/.test(line));
  return text.slice(0, end < 0 ? undefined : end).filter((line) => line && line !== "+ actual - expected" && !/^\^+$/.test(line)).join(" ");
}

/** Failing tests that say the same, apart from numbers and the pattern they were compared with. The largest group comes first. */
export function failureGroups(output: string): FailureGroup[] {
  const lines = output.split("\n");
  const groups = new Map<string, FailureGroup>();
  const seen = new Set<string>();
  lines.forEach((line, i) => {
    const match = FAILURES.map((pattern) => pattern.exec(line)).find(Boolean);
    if (!match) return;
    const name = match[2].replace(/\s*\(\d+(?:\.\d+)?\s?m?s\)\s*$/, "").trim();
    const reason = (/^\s*FAILED \S+::.+? - (.+)$/.exec(line)?.[1] ?? reasonBelow(lines, i)).trim();
    if (!reason || /^'?\d+ subtests? failed/.test(reason) || seen.has(name)) return;
    seen.add(name);
    const key = reason.replace(/regular expression \/.*?\/[a-z]*\. /, "").replace(/\d+/g, "0");
    const group = groups.get(key) ?? { names: [], example: reason.length > EXAMPLE_CHARS ? `${reason.slice(0, EXAMPLE_CHARS)} ...` : reason };
    group.names.push(name);
    groups.set(key, group);
  });
  return [...groups.values()].sort((a, b) => b.names.length - a.names.length);
}

function describeGroups(groups: FailureGroup[]): string {
  const rest = groups.slice(GROUPS_SHOWN).reduce((sum, group) => sum + group.names.length, 0);
  return [
    ...groups.slice(0, GROUPS_SHOWN).map((group) => `- ${group.names.length} test${group.names.length === 1 ? "" : "s"}, for example "${group.names[0]}": ${group.example}`),
    ...(rest > 0 ? [`- and ${rest} more that say something else`] : []),
  ].join("\n");
}

const TEST_FILE = /(^|[/._-])(tests?|specs?)([/._-]|$)/i;

/** The lines that are in one text and not in the other, each as often as it is missing there. */
function only(from: string, other: string): string[] {
  const left = new Map<string, number>();
  for (const line of other.split("\n")) left.set(line.trim(), (left.get(line.trim()) ?? 0) + 1);
  return from.split("\n").map((line) => line.trim()).filter((line) => {
    const count = left.get(line) ?? 0;
    if (count > 0) left.set(line, count - 1);
    return count === 0 && line !== "";
  });
}

/** Counts a problem at most once for each round of changes. */
function saw(progress: Progress, problem: string, weight = 1): void {
  if (progress.left.has(problem)) return;
  const known = progress.problems.get(problem);
  if (known && known.seenAt === progress.edits) return;
  progress.problems.set(problem, { count: (known?.count ?? 0) + weight, seenAt: progress.edits });
}

const swapped = (path: string): string => `changes to ${path} that were made, undone and made again`;

export function observeEdit(progress: Progress, path: string, before: string, after: string): void {
  const out = only(before, after);
  const put = only(after, before);
  if (out.length === 0 && put.length === 0) return;
  progress.edits++;
  progress.looks = 0;
  progress.decided.delete(LOOKING);
  if (TEST_FILE.test(path)) progress.ownTests.add(path);
  if (![...out, ...put].some((line) => line.length >= TELLING_CHARS)) return;
  const key = (a: string[], b: string[]): string => [path, a.join("\n"), b.join("\n")].join("\0");
  const same = progress.changes.get(key(out, put));
  const undone = progress.changes.get(key(put, out));
  if (same !== undefined && undone !== undefined && undone > same) saw(progress, swapped(path), progress.decided.has(swapped(path)) ? 1 : SAME_FAILURE);
  progress.changes.set(key(out, put), progress.edits);
}

/** Records what a command showed. Returns advice to put below its output, the first time tests of the run's own fail. */
export function observeCheck(progress: Progress, call: { name: string; arguments: Record<string, unknown> }, output: string): string | null {
  const results = readTestResults(output);
  if (results.names.length === 0 && results.failed === null) return null;
  const counted = results.failed !== null;
  if (call.name !== "fs_edit_lines" && (counted || !progress.check?.counted)) progress.check = { name: call.name, arguments: call.arguments, counted };
  if (results.failed === 0 && results.names.length === 0) {
    progress.problems.clear();
    progress.latest = { names: [], failed: 0 };
    progress.looks = 0;
    progress.reasons = "";
    return null;
  }
  // Fewer failures than ever before: the decision is working, so its problems get their full number of tries again.
  if (results.failed !== null && results.failed < progress.lowest) {
    progress.lowest = results.failed;
    for (const problem of progress.decided) progress.problems.delete(problem);
  }
  if (progress.checkedAt === progress.edits) progress.looks++;
  progress.checkedAt = progress.edits;
  const groups = failureGroups(output);
  // The reasons of a few of many failures would point the wrong way.
  const explained = groups.reduce((sum, group) => sum + group.names.length, 0);
  if (explained > 0 && explained >= (results.failed ?? 0) / 2) progress.reasons = describeGroups(groups);
  // Only the count is shown, for example by "| tail". The same number as before means the same tests.
  const names = results.names.length > 0 ? results.names : results.failed === progress.latest.failed ? progress.latest.names : [];
  for (const name of names.length > 0 ? names : [`${results.failed} failing test${results.failed === 1 ? "" : "s"}, whose names were not shown`]) saw(progress, name);
  progress.latest = { names, failed: results.failed ?? progress.latest.failed };
  if (progress.advised || progress.ownTests.size === 0) return null;
  progress.advised = true;
  const failing = results.failed ?? names.length;
  return failing > MANY_FAILURES ? manyAdvice(failing, progress.reasons) : ADVICE;
}

const LOOKING = "the same failing tests, looked up again and again without a change";

/** Counts a search in the output of an earlier command, while tests fail. */
export function observeLook(progress: Progress, call: { name: string; arguments: Record<string, unknown> }): void {
  const failing = progress.latest.names.length > 0 || (progress.latest.failed ?? 0) > 0;
  if (failing && call.name === "process" && call.arguments.action === "logs") progress.looks++;
}

const ADVICE = "[Tests that you wrote fail. Before you change anything, write one short line for each failing test: what the task's own text says the result must be, and whether the test or the code is wrong. Then fix all of them, each on the side that is wrong.]";

const SHARED = "So many failures at once mostly have one or two shared causes, such as a helper function in the test file or one wrong step in the code.";
const manyAdvice = (failing: number, reasons: string): string => `[${failing} tests fail, tests that you wrote among them. ${SHARED}${reasons ? ` This is what they say:\n${reasons}\n` : " "}Before you change anything, write in a few lines the one or two causes that explain most of them, and for each whether the tests or the code are wrong by the task's own text. Do not look the tests up one by one. Fix the largest cause first, then run the tests again.]`;

export interface Stuck {
  problems: string[];
  /** A decision was already written for all of these. */
  again: boolean;
}

/** What the run keeps coming back to, or null while it gets somewhere. */
export function stuckOn(progress: Progress): Stuck | null {
  const counted = progress.looks >= LOOKS_MAX ? [LOOKING] : [];
  const stuck = [...counted, ...[...progress.problems].filter(([, seen]) => seen.count >= SAME_FAILURE).map(([problem]) => problem)];
  if (stuck.length === 0) return null;
  const again = stuck.filter((problem) => progress.decided.has(problem));
  // Tests that were there before and keep failing need not be this run's business, so only a run with tests of its own ends here.
  if (again.length > 0 && progress.ownTests.size > 0) return { problems: again, again: true };
  const open = stuck.filter((problem) => !progress.decided.has(problem));
  return open.length > 0 && progress.decisions < DECISIONS_MAX ? { problems: open, again: false } : null;
}

const listed = (problems: string[]): string => problems.slice(0, NAMES_SHOWN).map((problem) => `- ${problem}`).join("\n") + (problems.length > NAMES_SHOWN ? `\n- and ${problems.length - NAMES_SHOWN} more` : "");

/** A decision covers every test that fails now, so that one written answer is enough for all of them. */
export function beginDecision(progress: Progress, stuck: Stuck): { problems: string[]; request: string; looking: boolean } {
  progress.looks = 0;
  if (stuck.problems.every((problem) => problem === LOOKING)) {
    progress.decided.add(LOOKING);
    progress.decisions++;
    return { problems: [LOOKING], looking: true, request: [
      "Stop: you keep looking the same failing tests up, and nothing has changed since they failed. Looking further will not tell you more.",
      ...(progress.reasons ? ["This is what the failing tests say:", progress.reasons] : ["These fail:", listed(progress.latest.names)]),
      "Decide now, in writing. Reply with text only: a tool call in this reply is not run. In a few short lines:",
      "1. Name the one or two causes that explain most of these failures. Look at what the failing tests have in common, such as a helper function in the test file.",
      "2. For each cause, quote the words of the task that settle what is right, and write WRONG: TEST or WRONG: CODE.",
      "3. Write the exact change that fixes each cause.",
      "Never change a test only to make it pass.",
    ].join("\n") };
  }
  const all = [...new Set([...stuck.problems, ...progress.latest.names])].filter((problem) => problem !== LOOKING && !progress.left.has(problem));
  for (const problem of all) progress.decided.add(problem);
  progress.problems.clear();
  progress.decisions++;
  return { problems: all, looking: false, request: [
    "Stop: you are going back and forth. These keep coming back although you changed files in between:",
    listed(all),
    ...(all.length > MANY_FAILURES ? [`${SHARED}${progress.reasons ? ` This is what they say:\n${progress.reasons}` : ""}\nTake each cause below instead of each test.`] : []),
    "Decide now, in writing. Reply with text only: a tool call in this reply is not run. For each one, in a few short lines:",
    "1. Quote the words of the task, or of the file that describes it, that say what the result must be. Do not go by what the code returns now, or by what the test expects now.",
    "2. Work out the result from those words, step by step.",
    "3. Write WRONG: TEST or WRONG: CODE, and the exact change that fixes it. Write LEAVE instead if it is not part of the task, for example because it failed before you started, or if the task's words don't settle it. Then don't change it, and mention it in your report.",
    "Decide each one once. Never change a test only to make it pass, and don't make a test easier to get rid of a failure.",
  ].join("\n") };
}
export const DECISION_AGAIN = "That call was not run. Reply with your decision only, as plain text, and no tool call.";
export const AFTER_DECISION = "Now make exactly those changes, all of them, and run the tests once. Do not go back on this decision. If a test still fails after that, find out why before you change anything else.";

/** The decision in a reply, or null when it holds none. Problems it leaves alone are not counted any more. */
export function readDecision(progress: Progress, problems: string[], response: ModelResponse): string | null {
  const text = response.text.trim();
  if (text.length < DECISION_MIN_CHARS) return null;
  const places = problems.map((problem) => ({ problem, at: text.toLowerCase().indexOf(problem.toLowerCase()) }));
  for (const { problem, at } of places) {
    if (at < 0 && problems.length > 1) continue;
    const next = Math.min(text.length, ...places.map((place) => place.at).filter((other) => other > at));
    if (/\bLEAVE\b/.test(text.slice(Math.max(0, at), next)) && !/WRONG: *(?:TEST|CODE)/.test(text.slice(Math.max(0, at), next))) progress.left.add(problem);
  }
  return text;
}

const ERROR_START = "Stopped going back and forth: ";
export const stuckError = (stuck: Stuck): string => `${ERROR_START}${stuck.problems.slice(0, 3).join("; ")}. The work is not finished; see the report. Send the same request again, or say continue, and Faraday picks up from there.`;
export const isStuckError = (error: string | undefined): boolean => Boolean(error?.startsWith(ERROR_START));
export const stuckReason = (stuck: Stuck): string => `it kept coming back to the same problem (${stuck.problems.slice(0, 3).join("; ")}).`;

export const repeatError = (count: number, tool: string): string => `Stopped after ${count} identical ${tool} calls in a row. The model was repeating itself.`;
export const isRepeatError = (error: string | undefined): boolean => /^Stopped after \d+ identical /.test(error ?? "");
export const REPEAT_REASON = "it made the same call again and again.";
