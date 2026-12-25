import type { PerchAnchor } from "./companionLayout.ts";

// Where the companion is kept. "roam" moves freely, the anchors park it, and
// "hidden" removes it until the owner shows it again from the Nebula Live window.
export type PerchChoice = "roam" | PerchAnchor | "hidden";

export const PERCH_KEY = "faraday.companionPerch";
export const PERCH_EVENT = "faraday:companion-perch";

export const PERCH_MENU: ReadonlyArray<{ choice: PerchChoice; label: string }> = [
  { choice: "bottom-left", label: "Perch bottom left" },
  { choice: "bottom-right", label: "Perch bottom right" },
  { choice: "top-right", label: "Perch top right" },
  { choice: "roam", label: "Roam freely" },
  { choice: "hidden", label: "Hide for now" }, // placeholder-ok: the owner-named menu label
];

const CHOICES: readonly PerchChoice[] = ["roam", "bottom-left", "bottom-right", "top-right", "hidden"];

/** The old chat-box perch is gone; a saved value of it now means the bottom right corner. */
const LEGACY_CHAT = "chat";

export function parsePerch(value: unknown): PerchChoice {
  if (value === LEGACY_CHAT) return "bottom-right";
  return CHOICES.includes(value as PerchChoice) ? (value as PerchChoice) : "roam";
}

export function perchAnchorOf(choice: PerchChoice): PerchAnchor | null {
  return choice === "bottom-left" || choice === "bottom-right" || choice === "top-right" ? choice : null;
}

export function readPerch(): PerchChoice {
  try {
    return parsePerch(window.localStorage.getItem(PERCH_KEY));
  } catch {
    return "roam";
  }
}

export function writePerch(choice: PerchChoice): void {
  try {
    window.localStorage.setItem(PERCH_KEY, choice);
  } catch {
    // storage may be blocked; the choice still applies for this page
  }
  window.dispatchEvent(new CustomEvent(PERCH_EVENT, { detail: choice }));
}
