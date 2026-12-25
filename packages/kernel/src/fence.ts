// Cloud Fence (Faraday Box in the redesign): deterministic local classification
// before content leaves the machine for a hosted model, helper or connector.

import type { FenceFinding, FenceResult } from "@faraday/protocol";

const SECRET_PATTERNS: Array<{ rule: string; re: RegExp }> = [
  { rule: "api-key-openai", re: /\bsk-[A-Za-z0-9_-]{16,}\b/ },
  { rule: "api-key-anthropic", re: /\bsk-ant-[A-Za-z0-9_-]{16,}\b/ },
  { rule: "github-token", re: /\bgh[pousr]_[A-Za-z0-9]{20,}\b/ },
  { rule: "aws-access-key", re: /\bAKIA[0-9A-Z]{16}\b/ },
  { rule: "private-key-block", re: /-----BEGIN [A-Z ]*PRIVATE KEY-----/ },
  { rule: "bearer-token", re: /\bBearer\s+[A-Za-z0-9._-]{20,}\b/ },
  { rule: "password-assignment", re: /\b(password|passwd|secret|token)\s*[:=]\s*["']?[^\s"']{8,}/i },
];

const PRIVATE_PATH_PATTERNS: Array<{ rule: string; re: RegExp }> = [
  { rule: "env-file", re: /(^|\/)\.env(\.|$)/ },
  { rule: "private-key-file", re: /\.(pem|key|p12|pfx)$/i },
  { rule: "ssh-path", re: /(^|\/)\.ssh(\/|$)/ },
  { rule: "secrets-path", re: /(^|\/)secrets?(\/|$)/i },
];

export interface FenceInput {
  text?: string;
  paths?: string[];
  keywords?: string[];
  privateProject?: boolean;
}

export function isFencePrivatePath(path: string): boolean {
  const normalized = path.replaceAll("\\", "/");
  return PRIVATE_PATH_PATTERNS.some(({ re }) => re.test(normalized));
}

export function classifyForLeaving(input: FenceInput): { findings: FenceFinding[]; blocked: boolean; reason: string } {
  const findings: FenceFinding[] = [];
  const text = input.text ?? "";
  for (const { rule, re } of SECRET_PATTERNS) {
    const match = re.exec(text);
    if (match) {
      findings.push({ rule, kind: "secret", sample: redact(match[0]) });
    }
  }
  for (const path of input.paths ?? []) {
    const normalized = path.replaceAll("\\", "/");
    for (const { rule, re } of PRIVATE_PATH_PATTERNS) {
      if (re.test(normalized)) findings.push({ rule, kind: "path", sample: normalized });
    }
  }
  if (input.privateProject && text.trim().length > 0) {
    findings.push({ rule: "private-project", kind: "path", sample: "workspace is marked private" });
  }
  for (const keyword of input.keywords ?? []) {
    const trimmed = keyword.trim();
    if (trimmed.length < 3) continue;
    const re = new RegExp(`\\b${escapeRegExp(trimmed)}\\b`, "i");
    if (re.test(text)) {
      findings.push({ rule: "private-keyword", kind: "keyword", sample: trimmed });
    }
  }
  const seen = new Set<string>();
  const unique = findings.filter((finding) => {
    const key = `${finding.rule}:${finding.kind}:${finding.sample}`;
    if (seen.has(key)) return false;
    seen.add(key);
    return true;
  });
  if (unique.length === 0) {
    return { findings: [], blocked: false, reason: "No private content found." };
  }
  const kinds = new Set(unique.map((f) => f.kind));
  const reason = kinds.has("secret")
    ? "A secret pattern would leave the machine."
    : kinds.has("keyword")
      ? "Text matches a private keyword."
      : "A private path or project would leave the machine.";
  return { findings: unique, blocked: true, reason };
}

export function fenceResult(input: FenceInput, receiptId?: string): FenceResult {
  const result = classifyForLeaving(input);
  return { ...result, receiptId };
}

function redact(sample: string): string {
  if (sample.length <= 8) return "••••";
  return `${sample.slice(0, 4)}…${sample.slice(-2)} (${sample.length} chars)`;
}

function escapeRegExp(text: string): string {
  return text.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

// A small set of public canaries used by tests and the Control self-test.
export const FENCE_CANARIES = [
  { name: "OpenAI-style key", text: "please review sk-abcdefghijklmnopqrstuvwx and summarize" },
  { name: "Private key block", text: "-----BEGIN RSA PRIVATE KEY-----\nMIIE..." },
  { name: "Private keyword", text: "This is a confidential client merger note." },
];
