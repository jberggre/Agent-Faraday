// Connector catalog: every tool Faraday can connect, built from HELPER_ADAPTERS
// (minus web-only drivers) plus the wrapped windows that a person operates by hand.

import { HELPER_ADAPTERS } from "../helperRegistry.ts";

export type ConnectorKind = "agent-cli" | "wrapped-window" | "local-addon";

export interface InstallRecipe {
  platform: "darwin" | "linux" | "win32" | "any";
  command: string;
  note: string;
}

export interface ConnectorEntry {
  id: string;
  name: string;
  kind: ConnectorKind;
  summary: string;
  binary?: string;
  installRecipes: InstallRecipe[];
  loginSteps: string[];
  proofCommand?: string;
  bestFor?: string;
  route?: "best-results" | "standard";
  userOperatedOnly?: boolean;
  blockedReason?: string;
}

const WEB_ONLY = new Set(["gemini-web", "copilot-web"]);

const WINDOW_SUMMARY = "Opens a window you control. Faraday watches and helps with prompts. It never types for you.";

// npm package names checked against the registry (`npm view <pkg> bin`): each
// package's bin is the helper's command.
const VERIFIED_NPM_PACKAGES: Record<string, string> = {
  claude: "@anthropic-ai/claude-code",
  copilot: "@github/copilot",
  opencode: "opencode-ai",
  codex: "@openai/codex",
  qwen: "@qwen-code/qwen-code",
};

function buildCatalog(): ConnectorEntry[] {
  const entries: ConnectorEntry[] = [];

  for (const adapter of HELPER_ADAPTERS) {
    if (WEB_ONLY.has(adapter.id)) continue;

    const entry: ConnectorEntry = {
      id: adapter.id,
      name: adapter.name,
      kind: "agent-cli",
      summary: adapter.note,
      binary: adapter.command,
      installRecipes: [],
      loginSteps: [],
    };

    // Propagate blockedReason from the adapter
    if (adapter.blockedReason) {
      entry.blockedReason = adapter.blockedReason;
    }

    // Route for claude and agy
    if (adapter.id === "claude" || adapter.id === "agy") {
      entry.route = "best-results";
    }

    // freebuff and deepai-code are wrapped-window, userOperatedOnly, no proofCommand
    if (adapter.id === "freebuff" || adapter.id === "deepai-code") {
      entry.kind = "wrapped-window";
      entry.summary = WINDOW_SUMMARY;
      entry.userOperatedOnly = true;
      entry.proofCommand = undefined;
      // No install recipes or login steps that start with the binary
      entry.installRecipes = [];
      entry.loginSteps = [];
      entries.push(entry);
      continue;
    }

    // For agent-cli without blockedReason: need installRecipe and loginStep.
    // Only npm packages whose registry name and bin were checked are given a
    // command. Anything else gets an empty command and a manual note, so the
    // app never shows a guessed install command.
    if (!entry.blockedReason) {
      const npmPackage = VERIFIED_NPM_PACKAGES[adapter.id];
      entry.installRecipes = npmPackage
        ? [{ platform: "any", command: `npm install -g ${npmPackage}`, note: `Install ${adapter.name} from npm` }]
        : [{ platform: "any", command: "", note: `No install command is verified for ${adapter.name}. Install it from the tool's own install page, then come back and test.` }];
      entry.loginSteps = [`Run ${adapter.command} once to sign in`];
    }

    entries.push(entry);
  }

  // Add deepai-code if it's not already in HELPER_ADAPTERS
  if (!entries.find((e) => e.id === "deepai-code")) {
    entries.push({
      id: "deepai-code",
      name: "DeepAI Code",
      kind: "wrapped-window",
      summary: WINDOW_SUMMARY,
      binary: "deepai-code",
      installRecipes: [],
      loginSteps: [],
      userOperatedOnly: true,
    });
  }

  return entries;
}

let cached: ConnectorEntry[] | null = null;

/** Returns the full catalog. Ids are unique. Built once, then reused. */
export function connectorCatalog(): ConnectorEntry[] {
  if (!cached) {
    cached = buildCatalog();
  }
  return cached;
}

/** Returns the entry with this id, or undefined when no entry has it. */
export function getConnector(id: string): ConnectorEntry | undefined {
  return connectorCatalog().find((entry) => entry.id === id);
}