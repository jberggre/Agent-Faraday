// The owner names an outside helper in a chat that cannot use one. Left to guess, a small model tries to install the
// program, find a copy inside another app and read its sign-in file, so it is told at once what to do instead.

export const NO_OTHER_WAY = "Do not install, search for or run a helper or any other coding agent, and do not look for another way to reach one. Do the job yourself, and say that no helper was used.";

const NAMES = "claude(?: code| cli)?|antigravity|agy|open ?code|codex|qwen code|hermes(?: agent)?|gemini cli";
/** A request to use one, such as "Use Claude Code to ...". A question about one is not. */
const ASKED = new RegExp(String.raw`\b(?:use|using|ask|have|get|let|with|via|through|to|tell)\s+(?:the\s+)?(${NAMES})\b`, "i");

/** The line to put after the owner's message, or null. Only for a chat that cannot use helpers. */
export function helperUnavailableNote(prompt: string): string | null {
  const name = ASKED.exec(prompt)?.[1];
  return name ? `[Faraday: outside helpers, including ${name}, are not available in this chat. ${NO_OTHER_WAY}]` : null;
}
