// Strips characters that exist only to control how text is laid out, not what it says, from text that is shown
// to the owner as the reason to approve or deny something. A command, a file path or a chat message can be
// chosen by the model, which can in turn be steered by text in a file or a web page, so the owner cannot assume
// any of it is honestly laid out. A bidi-override character (U+202E and kin) can make the characters after it
// render in reverse order, so a destructive command can be spelled out in full and still look, on the card, like
// something harmless. packages/kernel/src/webBrowser/pageScript.ts strips the same characters from page text for
// the same reason; this covers the approval card, which is the more consequential surface, because it is what
// the owner's yes is actually about.

/** Left-to-right/right-to-left marks and the bidi embedding/override/isolate controls. */
const BIDI_CONTROLS = /[\u200e\u200f\u202a-\u202e\u2066-\u2069]/g;

/** Text as the owner approves it, never as the model or a page chose to lay it out. */
export function sanitizeForDisplay(text: string): string {
  return text.replace(BIDI_CONTROLS, "");
}
