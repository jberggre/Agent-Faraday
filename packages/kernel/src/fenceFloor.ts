// Cloud Fence floor. This is what still applies when privacy checks are off:
// secret files are never copied or sent by name, and high-confidence key values are replaced
// with [REDACTED] instead of blocking the request. Private keywords, private folders and the
// broader pattern filter only run when privacy checks are on (see fence.ts).
import { lstatSync, readdirSync, readFileSync, writeFileSync } from "node:fs";
import { join, relative } from "node:path";
import type { FenceFinding } from "@faraday/protocol";
import { FENCE_CANARIES, classifyForLeaving } from "./fence.ts";

export interface FencePolicy {
  checks: boolean;
  keywords: string[];
}

export function policyOf(privacy: { checks: boolean; keywords: string[] }): FencePolicy {
  return { checks: privacy.checks === true, keywords: privacy.keywords };
}

export const REDACTED = "[REDACTED]";

// File names that hold secrets. Matched against the base name only.
const SECRET_NAME_PATTERNS: RegExp[] = [
  /^\.env(\..+)?$/,
  /^secrets?\.env$/i,
  /\.(pem|key|p12|pfx)$/i,
  /^id_(?!.*\.pub$)/,
  /^credentials(\.[a-z0-9]+)?$/i,
  /token[^/]*\.json$/i,
  /^\.(netrc|npmrc|pypirc)$/,
];

export function isFloorSecretName(path: string): boolean {
  const base = path.replaceAll("\\", "/").split("/").pop() ?? path;
  return SECRET_NAME_PATTERNS.some((re) => re.test(base));
}

// High-confidence key shapes only. Each one needs its full length, so ordinary words and
// source files that merely describe these shapes do not match.
const KEY_VALUE_PATTERNS: RegExp[] = [
  /\bsk-[A-Za-z0-9_-]{32,}/g,
  /\b(?:ghp|gho)_[A-Za-z0-9]{36,}/g,
  /\bgithub_pat_[A-Za-z0-9_]{36,}/g,
  /\bAKIA[0-9A-Z]{16}\b/g,
  /\bxox[bp]-[A-Za-z0-9-]{10,}/g,
  /\bAIza[0-9A-Za-z_-]{35}/g,
  /-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----/g,
];

export function redactSecretValues(text: string): { text: string; count: number } {
  let count = 0;
  let out = text;
  for (const re of KEY_VALUE_PATTERNS) {
    out = out.replace(re, () => {
      count++;
      return REDACTED;
    });
  }
  return { text: out, count };
}

export interface OutboundCheck {
  blocked: boolean;
  reason: string;
  findings: FenceFinding[];
  // The text to send or save. Only differs from the input when checks are off and a key was found.
  text: string;
}

// The one place outbound text is screened. With checks on it is exactly the classic fence:
// blocked or allowed, text unchanged. With checks off it never blocks; key values are redacted.
export function checkOutbound(policy: FencePolicy, input: { text: string; privateProject?: boolean }): OutboundCheck {
  if (policy.checks) {
    const result = classifyForLeaving({ text: input.text, keywords: policy.keywords, privateProject: input.privateProject });
    return { blocked: result.blocked, reason: result.reason, findings: result.findings, text: input.text };
  }
  const { text, count } = redactSecretValues(input.text);
  if (count === 0) return { blocked: false, reason: "No secret key values found.", findings: [], text };
  return {
    blocked: false,
    reason: "Secret key values were replaced with [REDACTED] before sending.",
    findings: [{ rule: "secret-value", kind: "secret", sample: `${count} key value(s) replaced` }],
    text,
  };
}

// Replaces key values in every text file under root, in place. Returns the paths that changed.
// Binary files (containing a NUL byte) and symbolic links are left alone.
export function redactTree(root: string, dir: string = root, out: string[] = []): string[] {
  for (const name of readdirSync(dir)) {
    const full = join(dir, name);
    const stat = lstatSync(full);
    if (stat.isSymbolicLink()) continue;
    if (stat.isDirectory()) {
      redactTree(root, full, out);
      continue;
    }
    if (!stat.isFile()) continue;
    const bytes = readFileSync(full);
    if (bytes.includes(0)) continue;
    const { text, count } = redactSecretValues(bytes.toString("utf8"));
    if (count === 0) continue;
    writeFileSync(full, text);
    out.push(relative(root, full).replaceAll("\\", "/"));
  }
  return out;
}

// Saved local text (memory facts, skills). Secret patterns still refuse the save, because stored text
// is not redacted; private keywords only count when checks are on.
export function screenStoredText(policy: FencePolicy, text: string): ReturnType<typeof classifyForLeaving> {
  return classifyForLeaving({ text, keywords: policy.checks ? policy.keywords : [] });
}

export interface CanaryResult {
  name: string;
  blocked: boolean;
  redacted: boolean;
  ok: boolean;
  reasons: string[];
}

// Self-test rows. With checks on: the classic canaries, each must be blocked.
// With checks off: only the floor canaries, each must be redacted (keyword canaries do not apply).
const FLOOR_CANARIES: Array<{ name: string; text: string }> = [
  { name: "Secret key value", text: `please use sk-${"c".repeat(40)} for the build` },
  { name: "Private key block", text: ["-----BEGIN " + "EC PRIVATE KEY-----", "MHcCAQEFAKEFAKE", "-----END " + "EC PRIVATE KEY-----"].join("\n") },
];

export function fenceCanaryResults(policy: FencePolicy): CanaryResult[] {
  if (policy.checks) {
    return FENCE_CANARIES.map((canary) => {
      const result = classifyForLeaving({ text: canary.text, keywords: policy.keywords });
      return { name: canary.name, blocked: result.blocked, redacted: false, ok: result.blocked, reasons: result.findings.map((f) => f.rule) };
    });
  }
  return FLOOR_CANARIES.map((canary) => {
    const result = checkOutbound(policy, { text: canary.text });
    const redacted = result.text !== canary.text;
    return { name: canary.name, blocked: false, redacted, ok: redacted, reasons: result.findings.map((f) => f.rule) };
  });
}

// Copies of model messages with key values replaced. Used for hosted requests when checks are off.
export function redactModelMessages<T extends { content: string; toolCalls?: unknown }>(messages: T[]): T[] {
  return messages.map((message) => {
    const content = redactSecretValues(message.content).text;
    if (message.toolCalls === undefined) return { ...message, content };
    const toolCalls: unknown = JSON.parse(redactSecretValues(JSON.stringify(message.toolCalls)).text);
    return { ...message, content, toolCalls };
  });
}
