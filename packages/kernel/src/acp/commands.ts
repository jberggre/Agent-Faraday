// ACP start commands per helper id. Source: the official docs of each agent.
// Every entry is unverified: no agent was run to check its flags. The owner confirms each one
// with a one-line --help check before it is used for real. Claude and Codex are absent on purpose:
// they need adapter packages the owner has not approved.

export interface AcpCommand {
  command: string;
  args: string[];
  note: string;
  verified: boolean;
}

export const ACP_COMMANDS: Record<string, AcpCommand> = {
  gemini: {
    command: "gemini",
    args: ["--acp"],
    note: "Gemini CLI, official ACP mode page. Older docs used --experimental-acp.",
    verified: false,
  },
  opencode: {
    command: "opencode",
    args: ["acp"],
    note: "OpenCode, official CLI docs for acp.",
    verified: false,
  },
  copilot: {
    command: "copilot",
    args: ["--acp", "--stdio"],
    note: "GitHub Copilot CLI, public preview ACP server docs.",
    verified: false,
  },
  qwen: {
    command: "qwen",
    args: ["--acp"],
    note: "Qwen Code, official integration guide.",
    verified: false,
  },
  agy: {
    command: "agy",
    args: ["acp"],
    note: "Antigravity, official CLI docs. The registry names the binary antigravity; which name is current is unknown.",
    verified: false,
  },
  hermes: {
    command: "hermes",
    args: ["acp"],
    note: "Hermes Agent, project docs. Needs the ACP extra installed.",
    verified: false,
  },
};

/** Returns the ACP start command for a helper only when the entry is verified. */
export function getVerifiedAcpCommand(
  provider: string,
  commands: Record<string, AcpCommand> = ACP_COMMANDS,
): AcpCommand | undefined {
  if (!Object.prototype.hasOwnProperty.call(commands, provider)) return undefined;
  const entry = commands[provider];
  return entry?.verified === true ? entry : undefined;
}
