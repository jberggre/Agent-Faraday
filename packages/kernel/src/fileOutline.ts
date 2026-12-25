// Line-based outline for source files: one entry per top-level declaration or class member.
// No parser. Each rule reads one line at a time, so an outline is a cheap map of a big file.

export interface OutlineLine {
  line: number;
  text: string;
}

export interface OutlineResult {
  lines: OutlineLine[];
  truncated: boolean;
  fallback: boolean;
}

export const OUTLINE_CAP = 200;
export const FALLBACK_LINES = 40;
const TEXT_CLIP = 160;

type Language = "js" | "python";

function languageFor(path: string): Language | null {
  const ext = path.slice(path.lastIndexOf(".") + 1).toLowerCase();
  if (["ts", "tsx", "js", "mjs", "cjs", "jsx"].includes(ext)) return "js";
  if (ext === "py") return "python";
  return null;
}

function clip(text: string): string {
  return text.length > TEXT_CLIP ? `${text.slice(0, TEXT_CLIP - 1)}…` : text;
}

function indentOf(line: string): number {
  return line.length - line.trimStart().length;
}

const JS_TOP = [
  /^(export\s+)?(default\s+)?(declare\s+)?(async\s+)?function\s*\*?\s*[\w$]+/,
  /^(export\s+)?(default\s+)?(declare\s+)?(abstract\s+)?class\s+[\w$]+/,
  /^(export\s+)?(declare\s+)?(interface|type|enum)\s+[\w$]+/,
  /^(export\s+)?(const|let|var)\s+[\w$]+[^=]*=\s*(async\s+)?(\([^)]*\)|[\w$]+)[^=]*=>/,
];
const JS_CLASS = /^(export\s+)?(default\s+)?(declare\s+)?(abstract\s+)?class\s+[\w$]+/;
const JS_MEMBER = /^(?:(?:public|private|protected|static|async|override|readonly|abstract|get|set)\s+)*\*?\s*[\w$#]+\s*(<[^>]*>)?\s*\(/;
const JS_NOT_MEMBER = /^(if|for|while|switch|catch|return|with|function)\b/;

const PY_TOP = [/^(async\s+)?def\s+\w+/, /^class\s+\w+/];
const PY_MEMBER = /^(async\s+)?(def|class)\s+\w+/;

function isComment(trimmed: string): boolean {
  return trimmed.startsWith("//") || trimmed.startsWith("/*") || trimmed.startsWith("*") || trimmed.startsWith("#");
}

function scanJs(lines: string[]): OutlineLine[] {
  const found: OutlineLine[] = [];
  let memberIndent = -1;
  let inClass = false;
  lines.forEach((raw, i) => {
    const line = raw.trimEnd();
    const trimmed = line.trim();
    if (trimmed === "" || isComment(trimmed)) return;
    const indent = indentOf(line);
    if (indent === 0) {
      inClass = false;
      memberIndent = -1;
      if (JS_TOP.some((re) => re.test(trimmed))) {
        found.push({ line: i + 1, text: clip(line) });
        inClass = JS_CLASS.test(trimmed);
      }
      return;
    }
    if (!inClass) return;
    if (memberIndent < 0) memberIndent = indent;
    if (indent !== memberIndent || JS_NOT_MEMBER.test(trimmed)) return;
    if (JS_MEMBER.test(trimmed) && !trimmed.endsWith(";")) found.push({ line: i + 1, text: clip(line) });
  });
  return found;
}

function scanPython(lines: string[]): OutlineLine[] {
  const found: OutlineLine[] = [];
  let memberIndent = -1;
  let inClass = false;
  lines.forEach((raw, i) => {
    const line = raw.trimEnd();
    const trimmed = line.trim();
    if (trimmed === "" || isComment(trimmed)) return;
    const indent = indentOf(line);
    if (indent === 0) {
      inClass = false;
      memberIndent = -1;
      if (PY_TOP.some((re) => re.test(trimmed))) {
        found.push({ line: i + 1, text: clip(line) });
        inClass = trimmed.startsWith("class ");
      }
      return;
    }
    if (!inClass) return;
    if (memberIndent < 0) memberIndent = indent;
    if (indent === memberIndent && PY_MEMBER.test(trimmed)) found.push({ line: i + 1, text: clip(line) });
  });
  return found;
}

function fallbackLines(lines: string[]): OutlineResult {
  const nonEmpty: OutlineLine[] = [];
  lines.forEach((raw, i) => {
    if (raw.trim() !== "") nonEmpty.push({ line: i + 1, text: clip(raw.trimEnd()) });
  });
  return {
    lines: nonEmpty.slice(0, FALLBACK_LINES),
    truncated: nonEmpty.length > FALLBACK_LINES,
    fallback: true,
  };
}

// Full result, including whether the fallback was used (no rules for the type, or no matches).
export function buildOutline(source: string, path: string): OutlineResult {
  const lines = source.split("\n");
  const language = languageFor(path);
  if (language === null) return fallbackLines(lines);
  const found = language === "js" ? scanJs(lines) : scanPython(lines);
  if (found.length === 0) return fallbackLines(lines);
  return {
    lines: found.slice(0, OUTLINE_CAP),
    truncated: found.length > OUTLINE_CAP,
    fallback: false,
  };
}

export function outlineFile(source: string, path: string): { lines: OutlineLine[]; truncated: boolean } {
  const { lines, truncated } = buildOutline(source, path);
  return { lines, truncated };
}
