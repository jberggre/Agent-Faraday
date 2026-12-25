// Line editing for the terminal view: the typed line, cursor, history and how output is written.
// Pure functions so the editing rules are tested without xterm or a browser.

export interface LineState {
  buffer: string;
  cursor: number;
}

export const EMPTY_LINE: LineState = { buffer: "", cursor: 0 };
export const HISTORY_LIMIT = 100;
export const LOG_LIMIT = 200_000;

// Pasted text keeps printable characters and tabs; line breaks are dropped so a paste never runs a command.
export function sanitizeInput(text: string): string {
  return text.replace(/[\x00-\x08\x0a-\x1f\x7f]/g, "").replace(/\t/g, "  ");
}

export function insertText(line: LineState, text: string): LineState {
  const clean = sanitizeInput(text);
  if (!clean) return line;
  const buffer = line.buffer.slice(0, line.cursor) + clean + line.buffer.slice(line.cursor);
  return { buffer, cursor: line.cursor + clean.length };
}

export function deleteBefore(line: LineState): LineState {
  if (line.cursor === 0) return line;
  return { buffer: line.buffer.slice(0, line.cursor - 1) + line.buffer.slice(line.cursor), cursor: line.cursor - 1 };
}

export function deleteAfter(line: LineState): LineState {
  if (line.cursor >= line.buffer.length) return line;
  return { buffer: line.buffer.slice(0, line.cursor) + line.buffer.slice(line.cursor + 1), cursor: line.cursor };
}

export function moveCursor(line: LineState, delta: number): LineState {
  const cursor = Math.min(line.buffer.length, Math.max(0, line.cursor + delta));
  return cursor === line.cursor ? line : { buffer: line.buffer, cursor };
}

export function cursorHome(line: LineState): LineState {
  return { buffer: line.buffer, cursor: 0 };
}

export function cursorEnd(line: LineState): LineState {
  return { buffer: line.buffer, cursor: line.buffer.length };
}

// Ctrl+U: removes everything before the cursor.
export function killBefore(line: LineState): LineState {
  return { buffer: line.buffer.slice(line.cursor), cursor: 0 };
}

// The prompt: workspace name in green, then "$". Its visible width is name.length + 3.
export function promptFor(name: string): string {
  return `\x1b[1;32m${name}\x1b[0m $ `;
}

// Moves the cursor back from the end of the line to its position.
export function cursorBackSequence(line: LineState): string {
  const back = line.buffer.length - line.cursor;
  return back > 0 ? `\x1b[${back}D` : "";
}

// Redraws the prompt and the typed line in place, with the cursor where it belongs.
export function redrawLine(prompt: string, line: LineState): string {
  return `\r\x1b[2K${prompt}${line.buffer}${cursorBackSequence(line)}`;
}

// Up goes back through earlier commands; the newest is at the end of the history.
export function historyUp(history: string[], index: number | null): number | null {
  if (history.length === 0) return null;
  return index === null ? history.length - 1 : Math.max(0, index - 1);
}

// Down goes forward; past the newest command the typed draft comes back and the index clears.
export function historyDown(history: string[], index: number | null): number | null {
  if (index === null) return null;
  return index + 1 >= history.length ? null : index + 1;
}

export function pushHistory(history: string[], command: string): string[] {
  const next = [...history.filter((entry) => entry !== command), command];
  return next.slice(-HISTORY_LIMIT);
}

// Output from the daemon uses plain newlines; the terminal needs carriage returns too.
export function normalizeOutput(text: string): string {
  if (!text) return "";
  const lines = text.replace(/\r?\n/g, "\r\n");
  return lines.endsWith("\r\n") ? lines : `${lines}\r\n`;
}

// Non-zero exits show dim red in the scrollback. A zero exit shows nothing extra.
export function exitNote(exitCode: number | null, timedOut: boolean): string | null {
  if (timedOut) return "\x1b[2;31m[timed out]\x1b[0m\r\n";
  if (exitCode === 0) return null;
  return `\x1b[2;31m[exit ${exitCode ?? "null"}]\x1b[0m\r\n`;
}

export type NamedKey = "enter" | "backspace" | "delete" | "left" | "right" | "up" | "down" | "home" | "end" | "ctrl-c" | "ctrl-l" | "ctrl-u" | "ignore";

export type TerminalKey = { kind: "text"; text: string } | { kind: NamedKey };

const KEY_SEQUENCES: Record<string, NamedKey> = {
  "\r": "enter",
  "\n": "enter",
  "\x7f": "backspace",
  "\b": "backspace",
  "\x1b[3~": "delete",
  "\x1b[D": "left",
  "\x1bOD": "left",
  "\x1b[C": "right",
  "\x1bOC": "right",
  "\x1b[A": "up",
  "\x1bOA": "up",
  "\x1b[B": "down",
  "\x1bOB": "down",
  "\x1b[H": "home",
  "\x1bOH": "home",
  "\x01": "home",
  "\x1b[F": "end",
  "\x1bOF": "end",
  "\x05": "end",
  "\x03": "ctrl-c",
  "\x0c": "ctrl-l",
  "\x15": "ctrl-u",
};

// Maps raw terminal input to an editing action. Unknown escape sequences are ignored, not typed.
export function parseKey(data: string): TerminalKey {
  const named = KEY_SEQUENCES[data];
  if (named) return { kind: named };
  if (data.startsWith("\x1b")) return { kind: "ignore" };
  const text = sanitizeInput(data);
  return text ? { kind: "text", text } : { kind: "ignore" };
}
