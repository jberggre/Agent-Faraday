export interface Finding {
  path: string;
  line: number;
  rule: "placeholder-phrase" | "not-implemented-throw" | "todo-implement" | "test-cannot-fail";
  text: string;
}

export function scanPlaceholders(source: string, path: string): Finding[] {
  const lines = source.split("\n");
  const findings: Finding[] = [];
  const isTestFile = /\.(test\.ts|test\.mjs|test\.js)$/.test(path);

  for (let i = 0; i < lines.length; i++) {
    const raw = lines[i];
    const trimmed = raw.trim();
    if (trimmed.includes("placeholder-ok")) continue;

    const lower = trimmed.toLowerCase();

    // Rule 1: placeholder-phrase
    if (
      lower.includes("for now") ||
      lower.includes("placeholder") ||
      lower.includes("not implemented yet") ||
      /\bstub\b/.test(lower)
    ) {
      findings.push({ path, line: i + 1, rule: "placeholder-phrase", text: trimmed });
      continue;
    }

    // Rule 2: not-implemented-throw
    if (/throw\s+new\s+Error\s*\(\s*['"`].*not implemented.*['"`]\s*\)/i.test(trimmed)) {
      findings.push({ path, line: i + 1, rule: "not-implemented-throw", text: trimmed });
      continue;
    }

    // Rule 3: todo-implement
    if (/TODO.*\bimplement\b/i.test(trimmed)) {
      findings.push({ path, line: i + 1, rule: "todo-implement", text: trimmed });
      continue;
    }

    // Rule 4: test-cannot-fail (only in test files)
    if (isTestFile) {
      if (
        trimmed.includes("assert.ok(true)") ||
        trimmed.includes("assert(true)") ||
        trimmed.includes("assert.equal(1, 1)") ||
        trimmed.includes("assert.strictEqual(1, 1)") ||
        trimmed.includes("assert.strictEqual(true, true)") ||
        trimmed.includes("expect(true).toBe(true)")
      ) {
        findings.push({ path, line: i + 1, rule: "test-cannot-fail", text: trimmed });
        continue;
      }
    }
  }

  return findings;
}