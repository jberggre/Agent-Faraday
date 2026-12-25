// External coding-agent adapters. Each adapter is a headless command shape
// plus the guard that keeps a helper from touching the real workspace.
// A helper is never launched until its review-state proof passes.

export type HelperTaskMode = "review" | "build" | "plan" | "research";

export function isHelperTaskMode(value: unknown): value is HelperTaskMode {
  return value === "review" || value === "build" || value === "plan" || value === "research";
}

export function normalizeHelperTaskMode(value: unknown): HelperTaskMode {
  return isHelperTaskMode(value) ? value : "review";
}

export interface HelperAdapter {
  id: string;
  name: string;
  command: string;
  kind: "cli" | "web" | "local";
  family: string;
  jobFit: string[];
  strengths: string[];
  readOnly: boolean;
  blockedReason?: string;
  note: string;
  timeoutMs: number;
  envAllow?: string[];
  reviewGuard: "flags" | "copy";
  reviewArgs: (prompt: string) => string[];
  buildArgs: (prompt: string) => string[];
  installHint?: string;
}

const REVIEW_RULES =
  "You are reviewing a disposable copy of a workspace. Do not edit, create or delete files, and do not run commands that change files. Report concrete findings with file paths and line numbers.";

const BUILD_RULES =
  "You are working in a disposable copy of a workspace. Make the requested change. Do not commit, push, or use sudo.";

const PLAN_RULES =
  "You are drafting a plan for a disposable copy of a workspace. Do not edit, create or delete files, and do not run commands that change files. Return a short ordered plan with file paths.";

const RESEARCH_RULES =
  "You are researching a disposable copy of a workspace. Do not edit, create or delete files, and do not run commands that change files. Report findings with file paths and line numbers.";

export function wrapHelperPrompt(mode: HelperTaskMode, prompt: string): string {
  const rules =
    mode === "build" ? BUILD_RULES : mode === "plan" ? PLAN_RULES : mode === "research" ? RESEARCH_RULES : REVIEW_RULES;
  return `${rules}\n\nTask:\n${prompt.trim()}`;
}

export const HELPER_ADAPTERS: HelperAdapter[] = [
  {
    id: "claude",
    name: "Claude Code",
    command: "claude",
    kind: "cli",
    family: "anthropic",
    jobFit: ["build", "review", "research"],
    strengths: ["review", "integration", "research"],
    readOnly: false,
    note: "Claude Code run without its window. Review uses plan mode with editing and shell commands turned off; build runs in a throwaway copy and applies text changes with checkpoints.",
    timeoutMs: 300_000,
    reviewGuard: "flags",
    reviewArgs: (prompt) => [
      "-p",
      prompt,
      "--output-format",
      "text",
      "--no-session-persistence",
      "--permission-mode",
      "plan",
      "--disallowedTools",
      "Edit",
      "Write",
      "MultiEdit",
      "NotebookEdit",
      "Bash",
    ],
    buildArgs: (prompt) => [
      "-p",
      prompt,
      "--output-format",
      "text",
      "--no-session-persistence",
      "--permission-mode",
      "acceptEdits",
      "--allowedTools",
      "Bash(python:*)",
      "Bash(python3:*)",
      "Bash(pytest:*)",
      "Bash(ruff:*)",
      "Bash(node:*)",
      "Bash(npm:*)",
      "--disallowedTools",
      "Bash(git push:*)",
      "Bash(git commit:*)",
      "Bash(sudo:*)",
    ],
    installHint: "Install Claude Code and sign in once in a terminal.",
  },
  {
    id: "agy",
    name: "Antigravity CLI",
    command: "agy",
    kind: "cli",
    family: "google",
    jobFit: ["build", "review", "research"],
    strengths: ["review", "visual", "research"],
    readOnly: false,
    note: "Antigravity CLI. Review runs in a disposable copy with plan mode and sandbox; build runs in a copy and applies text changes with checkpoints.",
    timeoutMs: 300_000,
    reviewGuard: "copy",
    reviewArgs: (prompt) => ["-p", prompt, "--mode", "plan", "--output-format", "text", "--sandbox"],
    buildArgs: (prompt) => ["-p", prompt, "--mode", "accept-edits", "--output-format", "text"],
    installHint: "Install Antigravity CLI and sign in once in a terminal.",
  },
  {
    id: "copilot",
    name: "GitHub Copilot CLI",
    command: "copilot",
    kind: "cli",
    family: "github",
    jobFit: ["build", "review"],
    strengths: ["implement", "review"],
    readOnly: false,
    note: "GitHub Copilot CLI. Review denies write and shell tools; build runs in a disposable copy with git commit, push and sudo denied.",
    timeoutMs: 300_000,
    reviewGuard: "flags",
    reviewArgs: (prompt) => [
      "-p",
      prompt,
      "-s",
      "--no-ask-user",
      "--trust-folder",
      "--deny-tool=write,shell",
    ],
    buildArgs: (prompt) => [
      "-p",
      prompt,
      "-s",
      "--no-ask-user",
      "--trust-folder",
      "--allow-tool=write,shell(python:*),shell(python3:*),shell(pytest:*),shell(ruff:*),shell(node:*),shell(npm:*)",
      "--deny-tool=shell(git commit),shell(git push),shell(sudo:*)",
    ],
    installHint: "Install GitHub Copilot CLI and sign in once in a terminal.",
  },
  {
    id: "opencode",
    name: "OpenCode",
    command: "opencode",
    kind: "cli",
    family: "opencode",
    jobFit: ["build", "review"],
    strengths: ["implement", "mechanical"],
    readOnly: false,
    note: "OpenCode headless run. It can edit files, so every run uses a disposable copy; review requires no file changes.",
    timeoutMs: 300_000,
    reviewGuard: "copy",
    reviewArgs: (prompt) => ["run", "--pure", "--agent", "plan", prompt],
    buildArgs: (prompt) => ["run", "--pure", "--agent", "build", prompt],
    installHint: "Install OpenCode and sign in once in a terminal.",
  },
  {
    id: "hermes",
    name: "Hermes Agent",
    command: "hermes",
    kind: "cli",
    family: "hermes",
    jobFit: ["chat", "automation", "build"],
    strengths: ["implement", "automation"],
    readOnly: false,
    note: "Hermes one-shot mode skips its own approval prompts. Faraday runs it only in a throwaway copy and applies text changes with checkpoints.",
    timeoutMs: 300_000,
    reviewGuard: "copy",
    reviewArgs: (prompt) => ["-z", prompt],
    buildArgs: (prompt) => ["-z", prompt],
    installHint: "Install Hermes Agent and configure a model once in a terminal.",
  },
  {
    id: "qwen",
    name: "Qwen Code",
    command: "qwen",
    kind: "cli",
    family: "openrouter",
    jobFit: ["build", "review"],
    strengths: ["implement", "review"],
    readOnly: false,
    note: "Qwen Code. Review uses plan mode in a disposable copy; build uses auto-edit in a copy and applies text changes with checkpoints.",
    timeoutMs: 300_000,
    envAllow: ["OPENAI_API_KEY", "OPENAI_BASE_URL"],
    reviewGuard: "copy",
    reviewArgs: (prompt) => ["-p", prompt, "--approval-mode", "plan"],
    buildArgs: (prompt) => ["-p", prompt, "--approval-mode", "auto-edit"],
    installHint: "Install Qwen Code and configure its provider once in a terminal.",
  },
  {
    id: "codex",
    name: "OpenAI Codex CLI",
    command: "codex",
    kind: "cli",
    family: "openai",
    jobFit: ["build", "review"],
    strengths: ["implement", "review"],
    readOnly: false,
    note: "OpenAI Codex CLI adapter. Its check must pass before use.",
    timeoutMs: 300_000,
    envAllow: ["OPENAI_API_KEY", "OPENAI_BASE_URL"],
    reviewGuard: "copy",
    reviewArgs: (prompt) => ["exec", "--sandbox", "read-only", "--skip-git-repo-check", prompt],
    buildArgs: (prompt) => ["exec", "--sandbox", "workspace-write", "--skip-git-repo-check", prompt],
    installHint: "Install the OpenAI Codex CLI and sign in once in a terminal.",
  },
  {
    id: "gemini",
    name: "Gemini CLI",
    command: "gemini",
    kind: "cli",
    family: "google",
    jobFit: ["research", "image"],
    strengths: ["research"],
    readOnly: true,
    blockedReason:
      "Gemini CLI consumer and individual tiers were discontinued. Use Antigravity (agy) or a direct Gemini API provider instead.",
    note: "Kept visible so old configs report the block clearly. Faraday will not launch it.",
    timeoutMs: 120_000,
    envAllow: ["GEMINI_API_KEY"],
    reviewGuard: "flags",
    reviewArgs: (prompt) => ["-p", prompt, "--skip-trust", "--approval-mode", "plan"],
    buildArgs: (prompt) => ["-p", prompt, "--skip-trust", "--approval-mode", "plan"],
    installHint: "Use Antigravity (agy) instead.",
  },
  {
    id: "freebuff",
    name: "Freebuff CLI",
    command: "freebuff",
    kind: "cli",
    family: "freebuff",
    jobFit: ["build"],
    strengths: ["implement"],
    readOnly: false,
    blockedReason:
      "Freebuff free mode is for a person typing in a terminal. Automated requests earn strikes against the account, so Faraday never launches it. Use it by hand.",
    note: "Detected for visibility only. Faraday will not launch Freebuff automatically.",
    timeoutMs: 300_000,
    reviewGuard: "copy",
    reviewArgs: (prompt) => ["--cwd", ".", "--trust-agents", prompt],
    buildArgs: (prompt) => ["--cwd", ".", "--trust-agents", prompt],
    installHint: "Use Freebuff by hand in a terminal.",
  },
  {
    id: "gemini-web",
    name: "Gemini web helper",
    command: "",
    kind: "web",
    family: "google",
    jobFit: ["image", "research"],
    strengths: ["image"],
    readOnly: true,
    blockedReason: "The web driver is not connected. It is experimental and cannot receive delegated data.",
    note: "Experimental web driver. Off until connected and proven.",
    timeoutMs: 60_000,
    reviewGuard: "copy",
    reviewArgs: () => [],
    buildArgs: () => [],
  },
  {
    id: "copilot-web",
    name: "Copilot web helper",
    command: "",
    kind: "web",
    family: "github",
    jobFit: ["image"],
    strengths: ["image"],
    readOnly: true,
    blockedReason: "The web driver is not connected. It is experimental and cannot receive delegated data.",
    note: "Experimental web driver. Off until connected and proven.",
    timeoutMs: 60_000,
    reviewGuard: "copy",
    reviewArgs: () => [],
    buildArgs: () => [],
  },
];

export function getHelperAdapter(id: string): HelperAdapter | undefined {
  return HELPER_ADAPTERS.find((adapter) => adapter.id === id);
}
