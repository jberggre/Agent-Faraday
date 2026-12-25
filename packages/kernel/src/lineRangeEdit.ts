import { createHash } from "node:crypto";

export type LineRangeEdit = {
  startLine: number;
  endLine: number;
  replacement: string;
  expectedHash?: string;
};

export type LineRangeResult =
  | { ok: true; text: string; removedLines: number; addedLines: number }
  | { ok: false; code: "bad_range" | "hash_mismatch"; message: string };

export function hashLines(source: string, startLine: number, endLine: number): string {
  const lines = source.split(/\r?\n/);
  // Remove one trailing empty piece caused by a trailing newline
  if (lines.length > 0 && lines[lines.length - 1] === "") {
    lines.pop();
  }
  const rangeLines = lines.slice(startLine - 1, endLine);
  const text = rangeLines.join("\n");
  return createHash("sha256").update(text).digest("hex").slice(0, 12);
}

export function applyLineRangeEdit(source: string, edit: LineRangeEdit): LineRangeResult {
  const lines = source.split(/\r?\n/);
  // Remove one trailing empty piece caused by a trailing newline
  if (lines.length > 0 && lines[lines.length - 1] === "") {
    lines.pop();
  }
  const lineCount = lines.length;

  // Validate that startLine and endLine are integers
  if (!Number.isInteger(edit.startLine) || !Number.isInteger(edit.endLine)) {
    return {
      ok: false,
      code: "bad_range",
      message: "startLine and endLine must be integers"
    };
  }

  // Validate the range
  const isValidRange =
    edit.startLine >= 1 &&
    edit.startLine - 1 <= edit.endLine &&
    edit.endLine <= lineCount;

  if (!isValidRange) {
    return {
      ok: false,
      code: "bad_range",
      message: `Invalid range: startLine=${edit.startLine}, endLine=${edit.endLine}, lineCount=${lineCount}`
    };
  }

  // Check hash if provided
  if (edit.expectedHash !== undefined) {
    const rangeLines = lines.slice(edit.startLine - 1, edit.endLine);
    const rangeText = rangeLines.join("\n");
    const currentHash = createHash("sha256").update(rangeText).digest("hex").slice(0, 12);
    if (currentHash !== edit.expectedHash) {
      return {
        ok: false,
        code: "hash_mismatch",
        message: "The lines changed since you read them. Read the file again before editing."
      };
    }
  }

  // A byte order mark belongs to the file, not to line 1, so it stays at the front whatever is edited.
  const bom = source.startsWith("\uFEFF") ? "\uFEFF" : "";
  if (bom) lines[0] = lines[0].slice(bom.length);

  // Split replacement into lines, ignoring one trailing empty piece
  const replacementLines = edit.replacement.slice(bom && edit.replacement.startsWith(bom) ? bom.length : 0).split(/\r?\n/);
  if (replacementLines.length > 0 && replacementLines[replacementLines.length - 1] === "") {
    replacementLines.pop();
  }

  // Calculate removed and added lines
  const removedLines = edit.endLine - edit.startLine + 1;
  const addedLines = replacementLines.length;

  // Build the new source
  const before = lines.slice(0, edit.startLine - 1);
  const after = lines.slice(edit.endLine);
  const resultLines = [...before, ...replacementLines, ...after];

  // Detect line ending: CRLF if source contains \r\n, else LF
  const hasCRLF = source.includes("\r\n");
  const lineEnding = hasCRLF ? "\r\n" : "\n";

  // Join with the detected line ending
  let text = resultLines.join(lineEnding);

  // Preserve trailing newline behavior: if original had trailing newline, keep it
  // An empty source gets a trailing newline after an insert
  const hadTrailingNewline = source.length === 0 || source.endsWith("\n") || source.endsWith("\r\n");
  if (hadTrailingNewline && text.length > 0) {
    text += lineEnding;
  }

  return {
    ok: true,
    text: bom + text,
    removedLines,
    addedLines
  };
}