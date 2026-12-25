// Deterministic session titles. A session keeps DEFAULT_SESSION_TITLE until its first
// accepted user message; then a short title is derived from that message. Titles are
// screened with the same secret rules as Cloud Fence, so a secret never becomes a title.

import { classifyForLeaving } from "./fence.ts";

export const DEFAULT_SESSION_TITLE = "New session";
export const FALLBACK_SESSION_TITLE = "Untitled chat";
export const MAX_TITLE_WORDS = 6;
export const MAX_TITLE_CHARS = 48;

function stripMarkdown(text: string): string {
  return text
    .replace(/```[\s\S]*?```/g, " ") // fenced code blocks
    .replace(/~~~[\s\S]*?~~~/g, " ")
    .replace(/`{1,3}[^`]*`{1,3}/g, " ") // inline code
    .replace(/!?\[([^\]]*)\]\([^)]*\)/g, "$1") // links and images keep their label
    .replace(/https?:\/\/\S+/g, " ") // bare URLs
    .replace(/^\s{0,3}#{1,6}\s+/gm, "") // headings
    .replace(/^\s*>\s?/gm, "") // blockquotes
    .replace(/^\s*(?:[-*+]|\d+[.)])\s+/gm, "") // list markers
    .replace(/[*_~|]+/g, " ") // emphasis and table pipes
    .replace(/\s+/g, " ")
    .trim();
}

export function deriveSessionTitle(message: string): string {
  const plain = stripMarkdown(message ?? "");
  if (!plain) return FALLBACK_SESSION_TITLE;
  // First sentence: stop at the first terminator, if it leaves something usable.
  const firstSentence = plain.split(/(?<=[.!?])\s|[.!?]$/)[0]?.trim() || plain;
  const words = firstSentence.replace(/[.,;:!?]+$/g, "").split(" ").filter((word) => /[\p{L}\p{N}]/u.test(word));
  if (words.length === 0) return FALLBACK_SESSION_TITLE;
  let title = "";
  for (const word of words.slice(0, MAX_TITLE_WORDS)) {
    const next = title ? `${title} ${word}` : word;
    if (next.length > MAX_TITLE_CHARS) break;
    title = next;
  }
  if (!title) title = words[0].slice(0, MAX_TITLE_CHARS);
  if (classifyForLeaving({ text: title }).blocked) return FALLBACK_SESSION_TITLE;
  return title;
}

/** Validates a manual rename. Returns the cleaned title or throws a user-facing error. */
export function cleanManualTitle(raw: string): string {
  const title = (raw ?? "").replace(/\s+/g, " ").trim().slice(0, 120);
  if (!title) throw new Error("A session needs a title.");
  if (title === DEFAULT_SESSION_TITLE) throw new Error('Pick a title other than "New session".');
  if (classifyForLeaving({ text: title }).blocked) throw new Error("That title looks like a secret, so it was not saved.");
  return title;
}
