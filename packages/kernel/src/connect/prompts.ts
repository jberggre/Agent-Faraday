// Builds a handoff prompt the owner pastes into another tool. Protected paths are never listed as files.

export interface HandoffInput {
  title: string;
  task: string;
  files: string[];
  constraints: string[];
}

export interface HandoffPrompt {
  markdown: string;
  plain: string;
}

const PROTECTED_PATTERNS = [/\.env/, /\.ssh/];

function isProtected(path: string): boolean {
  return PROTECTED_PATTERNS.some((re) => re.test(path));
}

function longestBacktickRun(text: string): number {
  let max = 0;
  for (const match of text.matchAll(/`+/g)) {
    max = Math.max(max, match[0].length);
  }
  return max;
}

export function buildHandoffPrompt(input: HandoffInput): HandoffPrompt {
  const { title, task, files, constraints } = input;

  const kept = files.filter((f) => !isProtected(f));
  const omitted = files.filter((f) => isProtected(f));

  // --- markdown ---
  const backtickRun = Math.max(3, longestBacktickRun(task) + 1);
  const fence = "`".repeat(backtickRun);

  const mdLines: string[] = [];
  mdLines.push(`# ${title}`);
  mdLines.push("");
  mdLines.push(fence + "ts");
  mdLines.push(task);
  mdLines.push(fence);
  if (kept.length > 0) {
    mdLines.push("");
    mdLines.push("## Files");
    for (const f of kept) mdLines.push(`- ${f}`);
  }
  if (omitted.length > 0) {
    mdLines.push("");
    mdLines.push("## Omitted (protected)");
    for (const f of omitted) mdLines.push(`  ${f}`);
  }
  if (constraints.length > 0) {
    mdLines.push("");
    mdLines.push("## Constraints");
    for (const c of constraints) mdLines.push(`- ${c}`);
  }
  const markdown = mdLines.join("\n");

  // --- plain ---
  const plainLines: string[] = [];
  plainLines.push(title);
  plainLines.push("");
  plainLines.push(task);
  if (kept.length > 0) {
    plainLines.push("");
    plainLines.push("Files:");
    for (const f of kept) plainLines.push(`- ${f}`);
  }
  if (omitted.length > 0) {
    plainLines.push("");
    plainLines.push("Omitted (protected):");
    for (const f of omitted) plainLines.push(`  ${f}`);
  }
  if (constraints.length > 0) {
    plainLines.push("");
    plainLines.push("Constraints:");
    for (const c of constraints) plainLines.push(`- ${c}`);
  }
  const plain = plainLines.join("\n");

  return { markdown, plain };
}