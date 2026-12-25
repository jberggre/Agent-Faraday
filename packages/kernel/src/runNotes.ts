// Notes for long runs. When a local model's window is nearly full, it first writes down what it learned from the output
// that is about to go. The notes stay for the rest of the run, so a job over many files goes on where it was instead of
// reading the same files again. The request for notes is added to the end of what the model already holds, so it costs
// little, and what the model has not seen yet is left out of it and stays whole.

import { basename } from "node:path";
import { NOTES_PREFIX, estimateTokens, isRunNotes as isNotes, messagesTokens } from "./context.ts";
import { buildOutline } from "./fileOutline.ts";
import type { ModelMessage, ModelResponse, ModelToolCall } from "./models.ts";
import { PERSONAL_MARK } from "./reach.ts";

/** Long enough for the findings and a line on every file, and an end to a model that keeps on writing. */
export const NOTES_MAX_TOKENS = 900;
/** Taking away less than this part of the window is not worth a request for notes. */
const WORTHWHILE = 0.1;
/** Together the notes take at most this part of the window. */
const NOTES_SHARE = 0.2;
const OUTLINE_CHARS = 240;
/** Findings in one round of notes, and how much of the file is quoted with each. */
const FINDINGS = 4;
const QUOTE_LINES = 6;
const QUOTE_CHARS = 400;
/** Before each quoted line, so that shortening leaves it alone. */
const QUOTED = "    | ";
const FILE_CHANGES = new Set(["fs_write", "fs_patch", "fs_edit_lines"]);
const COMMANDS = new Set(["run_check", "run_command"]);

/** One round of notes, with and without the outlines of the files. */
interface Block { text: string; bare: string }
export interface RunNotes {
  blocks: Block[];
  /** This model calls a tool when it is asked for notes, so it is asked without tools. That costs reading everything again. */
  withoutTools: boolean;
}
export const createRunNotes = (): RunNotes => ({ blocks: [], withoutTools: false });

/** Asks for the notes: twice in the running chat, which costs almost nothing, and then without tools to call. */
export async function askNotes(state: RunNotes, messages: ModelMessage[], plan: NotesPlan, ask: (messages: ModelMessage[], withTools: boolean) => Promise<ModelResponse>): Promise<string | null> {
  const request: ModelMessage[] = [...messages.slice(0, plan.unseen), { role: "user", content: notesRequest(plan) }];
  if (!state.withoutTools) {
    const first = await ask(request, true);
    const second = readNotes(plan, first) ? first : await ask([...request, { role: "assistant", content: first.text || "(a tool call)" }, { role: "user", content: NOTES_AGAIN }], true);
    const written = readNotes(plan, second);
    if (written) return written;
    state.withoutTools = true;
  }
  return readNotes(plan, await ask(request, false));
}

export interface NotesPlan {
  /** Positions of the messages that go. */
  drop: Set<number>;
  /** Files whose text goes, with the lines that were shown. */
  files: Map<string, string[]>;
  /** The first message the model has not seen yet. */
  unseen: number;
}

const FINDING = /^[\s*#`-]*FINDING[*`:]*\s+[*`]*([^\s:`*]+)[*`]*\s*:?\s*(?:lines?\s*)?(L?\d+(?:\s*[-–,]\s*L?\d+)*)/i;
const isFinding = (line: string): boolean => line.startsWith(QUOTED) || FINDING.test(line);

/** What would go, or null when there is not enough that the model has already seen. */
export function planNotes(messages: ModelMessage[], anchor: number, about: { window: number; target: number; reserved: number; keep: ReadonlySet<string> }): NotesPlan | null {
  const unseen = messages.findLastIndex((message) => message.role === "assistant");
  if (unseen <= anchor) return null;
  const units: Array<{ from: number; to: number }> = [];
  for (let i = anchor + 1; i < unseen; ) {
    let to = i + 1;
    if (messages[i].toolCalls?.length) while (to < unseen && messages[to].role === "tool") to++;
    const stays = messages.slice(i, to).some((message) => isNotes(message) || message.keep || (message.toolCallId && about.keep.has(message.toolCallId)));
    if (!stays) units.push({ from: i, to });
    i = to;
  }
  // The newest steps stay as long as they fit under the target, since the model may be about to use them.
  let size = about.reserved + messagesTokens(messages) - units.reduce((sum, unit) => sum + messagesTokens(messages.slice(unit.from, unit.to)), 0);
  while (units.length > 0) {
    const unit = units[units.length - 1];
    const more = messagesTokens(messages.slice(unit.from, unit.to));
    if (size + more > about.target) break;
    size += more;
    units.pop();
  }
  const drop = new Set(units.flatMap((unit) => Array.from({ length: unit.to - unit.from }, (_, n) => unit.from + n)));
  const gone = messages.filter((_, i) => drop.has(i));
  if (messagesTokens(gone) < about.window * WORTHWHILE) return null;
  return { drop, files: shownFiles(gone), unseen };
}

const numbered = (text: string): string[] => text.split("\n").filter((line) => /^\d+\t/.test(line));

const notesRequest = (plan: NotesPlan): string => [
  `Pause: there is no room left, so the output above is about to be removed${plan.files.size > 0 ? `, with the text of ${[...plan.files.keys()].join(", ")}` : ""}. Write notes for yourself now, as plain text. Do not call a tool: a call in this reply is not run.`,
  "Be brief: writing is slow.",
  ...(plan.files.size > 0 ? [
    `First the places you are likely to need for your answer or for a change, ${FINDINGS} at most and only good ones, each on its own line like this: FINDING path:line and then what is wrong or needed there, in a few words. For several lines write path:12-15, ${QUOTE_LINES} lines at most. Do not copy the code: Faraday adds those exact lines to your notes.`,
    "Then one line for each of these files: its path, a colon, and in at most 20 words what else in it matters for the request. Cover the whole file. If nothing matters, write \"nothing\".",
  ] : []),
  "Last, in at most 20 words: what you decided and what is left to do. Afterwards you go on with the job from these notes.",
].join("\n");
const NOTES_AGAIN = "That call was not run. Reply with the notes only, as plain text, and no tool call.";

/** The notes in a reply, or null when it only says what it wants to do next. */
function readNotes(plan: NotesPlan, response: ModelResponse): string | null {
  const text = response.text.trim();
  if (!text) return null;
  const about = [...plan.files.keys()].some((path) => text.includes(basename(path)));
  return about || (plan.files.size === 0 && response.toolCalls.length === 0) ? text : null;
}

/** "1-212, 300-340" from numbered lines. */
function ranges(lines: string[]): string {
  const numbers = [...new Set(lines.map((line) => Number.parseInt(line, 10)))].sort((a, b) => a - b);
  const parts: string[] = [];
  for (let i = 0; i < numbers.length; i++) {
    const from = numbers[i];
    while (numbers[i + 1] === numbers[i] + 1) i++;
    parts.push(from === numbers[i] ? `${from}` : `${from}-${numbers[i]}`);
  }
  return parts.join(", ");
}

function outlineOf(path: string, lines: string[]): string {
  const outline = buildOutline(lines.map((line) => line.slice(line.indexOf("\t") + 1)).join("\n"), path);
  if (outline.fallback) return "";
  let text = "";
  for (const entry of outline.lines) {
    const next = `${Number.parseInt(lines[entry.line - 1], 10)} ${entry.text.trim().replace(/^export /, "").replace(/\s*\{$/, "").slice(0, 50)}`;
    if (text.length + next.length > OUTLINE_CHARS) return `${text}; ...`;
    text += `${text ? "; " : ""}${next}`;
  }
  return text;
}

/** Text of files in these messages, by path. */
function shownFiles(messages: ModelMessage[]): Map<string, string[]> {
  const calls = new Map(messages.flatMap((message) => message.toolCalls ?? []).map((call) => [call.id, call]));
  const files = new Map<string, string[]>();
  for (const message of messages) {
    const path = message.role === "tool" && message.toolCallId ? calls.get(message.toolCallId)?.arguments.path : undefined;
    const lines = typeof path === "string" ? numbered(message.content) : [];
    if (typeof path === "string" && lines.length > 0) files.set(path, [...(files.get(path) ?? []), ...lines]);
  }
  return files;
}

/** The notes with the exact lines of each finding below it, taken from the file as it was shown. */
function quoteFindings(written: string, files: Map<string, string[]>): string {
  // Some models put the place on one line and the reason on the next.
  const joined = written.replace(/^(.*FINDING.*\d)[ \t]*\n(?!\s*$|.*FINDING|\S+\.\w+:)/gim, "$1 ");
  return joined.split("\n").flatMap((line) => {
    const found = FINDING.exec(line);
    const path = found && [...files.keys()].find((file) => file === found[1] || file.endsWith(`/${found[1]}`) || basename(file) === found[1]);
    if (!found || !path) return [line];
    const wanted = found[2].split(",").flatMap((part) => {
      const [from, to = from] = part.split(/[-–]/).map((text) => Number(text.replace(/\D/g, "")));
      return Array.from({ length: Math.max(1, Math.min(QUOTE_LINES, to - from + 1)) }, (_, n) => from + n);
    }).slice(0, QUOTE_LINES);
    const quote = [...new Set(files.get(path))].filter((text) => wanted.includes(Number.parseInt(text, 10)));
    return [line, ...quote.join("\n").slice(0, QUOTE_CHARS).split("\n").filter(Boolean).map((text) => QUOTED + text)];
  }).join("\n");
}

/** The messages with the planned part replaced by notes. Notes from before stay where they are, so the model need not read them again. */
export function applyNotes(state: RunNotes, messages: ModelMessage[], plan: NotesPlan, written: string | null, about: { window: number; lastCheck?: string }): ModelMessage[] {
  const gone = messages.filter((_, i) => plan.drop.has(i));
  const changed = new Set<string>();
  const ran: string[] = [];
  for (const call of gone.flatMap((message) => message.toolCalls ?? [])) {
    if (FILE_CHANGES.has(call.name) && typeof call.arguments.path === "string") changed.add(call.arguments.path);
    if (COMMANDS.has(call.name)) ran.push(String(call.arguments.command ?? call.name).replace(/\s+/g, " ").slice(0, 120));
  }
  const list = [...plan.files].map(([path, lines]) => ({ path, lines: ranges(lines), outline: outlineOf(path, lines) }));
  const findings = written ? quoteFindings(written, shownFiles(messages.slice(0, plan.unseen))) : "";
  const render = (outlines: boolean): string => [
    ...(gone.some((message) => message.content.includes(PERSONAL_MARK)) ? [PERSONAL_MARK] : []),
    `${NOTES_PREFIX} The output they are about was removed to make room.`,
    ...(findings ? [findings] : []),
    ...(list.length > 0 ? ["Already read:", ...list.map((file) => `- ${file.path}, lines ${file.lines}${outlines && file.outline ? `. In it: ${file.outline}` : ""}`)] : []),
    ...(changed.size > 0 ? [`Files changed: ${[...changed].join(", ")}`] : []),
    ...(ran.length > 0 ? [`Commands run: ${ran.slice(-8).join("; ")}`] : []),
    ...(about.lastCheck && ran.length > 0 ? [`Last check result: ${about.lastCheck}`] : []),
    `Go on from here with what is still left.${findings.includes(QUOTED) ? " The lines under each FINDING are exact: quote them as they are." : ""}${list.length > 0 ? " Do not read these files again, except lines you are about to change that are not here." : ""}`,
  ].join("\n");
  const block: Block = { text: render(true), bare: render(false) };
  const first = Math.min(...plan.drop);
  const out: ModelMessage[] = [];
  messages.forEach((message, i) => {
    if (i === first) out.push({ role: "user", content: block.text });
    if (!plan.drop.has(i)) out.push(message);
  });
  state.blocks.push(block);
  return fitNotes(state, out, Math.floor(about.window * NOTES_SHARE));
}

/** Findings and the lines quoted with them stay whole. */
const cutLines = (text: string, width: number): string => text.split("\n").map((line) => (line.length > width && !isFinding(line) ? `${line.slice(0, width)}...` : line)).join("\n");

/** When the notes themselves take too much room, the outlines go first, and then every line is cut to the same length. */
function fitNotes(state: RunNotes, messages: ModelMessage[], room: number): ModelMessage[] {
  const size = () => state.blocks.reduce((sum, block) => sum + estimateTokens(block.text) + 4, 0);
  if (size() <= room) return messages;
  for (const block of state.blocks) block.text = block.bare;
  // Down to well under the limit, so that this stays rare: it makes the model read all notes again.
  for (let width = 400; size() > room * 0.7 && width >= 60; width -= 40) {
    for (const block of state.blocks) block.text = cutLines(block.bare, width);
  }
  // Findings are kept whole. Only when they alone fill the room, the oldest keep just the first line quoted.
  for (const block of state.blocks) {
    if (size() <= room) break;
    block.text = block.text.split("\n").filter((line, i, all) => !line.startsWith(QUOTED) || !all[i - 1]?.startsWith(QUOTED)).join("\n");
  }
  let at = 0;
  return messages.map((message) => (isNotes(message) && state.blocks[at] ? { ...message, content: state.blocks[at++].text } : message));
}

// A file asked for again.

const READS = new Set(["fs_read", "fs_read_range"]);
/** Reading a part this small again is always fine: that is what an edit needs. */
const SMALL_AGAIN_LINES = 150;
const SMALL_AGAIN_CHARS = 1500;

export interface GivenLog {
  files: Map<string, { lines: Set<string>; ids: string[]; asked: number }>;
}
export const createGivenLog = (): GivenLog => ({ files: new Map() });

/** What to answer when the model reads the same unchanged text again, or null to give it the text. Records what is given. */
export function answerRepeat(log: GivenLog, notes: RunNotes, messages: ModelMessage[], call: ModelToolCall, shown: string): string | null {
  const path = call.arguments.path;
  if (!READS.has(call.name) || typeof path !== "string") return null;
  const lines = numbered(shown);
  if (lines.length === 0) return null;
  const known = log.files.get(path);
  const give = (): null => {
    const entry = known ?? { lines: new Set<string>(), ids: [], asked: 0 };
    for (const line of lines) entry.lines.add(line);
    entry.ids.push(call.id);
    log.files.set(path, entry);
    return null;
  };
  if (!known) return give();
  if (!lines.every((line) => known.lines.has(line))) {
    // New lines are a further part of the file; different ones mean that it changed.
    const numbers = new Map([...known.lines].map((line) => [Number.parseInt(line, 10), line]));
    if (lines.some((line) => (numbers.get(Number.parseInt(line, 10)) ?? line) !== line)) log.files.delete(path);
    const entry = log.files.get(path);
    if (entry) return give();
    log.files.set(path, { lines: new Set(lines), ids: [call.id], asked: 0 });
    return null;
  }
  if (shown.length < SMALL_AGAIN_CHARS || (call.name === "fs_read_range" && lines.length <= SMALL_AGAIN_LINES)) return give();
  const inView = new Set(messages.filter((m) => m.role === "tool" && m.toolCallId && known.ids.includes(m.toolCallId)).flatMap((m) => numbered(m.content)));
  if (lines.every((line) => inView.has(line))) return `[${path} has not changed, and these lines are still above in this chat. Look there.]`;
  const noted = notes.blocks.flatMap((block) => block.text.split("\n")).filter((line, i, all) => {
    let above = i;
    while (above > 0 && all[above].startsWith(QUOTED)) above--;
    return all[above].includes(path) || all[above].startsWith(`${basename(path)}:`);
  });
  if (noted.length === 0) return give();
  // The second time it asks, it gets the text once more. After that only the parts it needs.
  known.asked++;
  if (known.asked === 2) return give();
  return [
    `[You have already read this, and ${path} has not changed. Your notes on it:]`,
    noted.join("\n").slice(0, 1200),
    `[Go on with what is still left. If you need the exact text, to change or quote it, use fs_read_range for those lines, ${SMALL_AGAIN_LINES} at most.${known.asked === 1 ? " If the notes are not enough, make the same call again." : ""}]`,
  ].join("\n");
}

const RESUME_CHARS = 12_000;

/** The notes of an earlier attempt, for the one that carries on. With too many, every line is cut to the same length. */
export function notesFor(blocks: string[]): string {
  const own = /^(\[Your notes from earlier in this job\]|Go on from here with what is still left)/;
  const text = blocks.map((block) => block.split("\n").filter((line) => !own.test(line)).join("\n").trim()).filter(Boolean).join("\n");
  let cut = text;
  for (let width = 400; cut.length > RESUME_CHARS && width >= 60; width -= 20) cut = cutLines(text, width);
  return cut.slice(0, RESUME_CHARS);
}
