import type { ReplyVerdict } from "./refusalDetector.ts";

export type LocalOffer = { title: string; body: string; actions: string[] };

const ACTIONS = ["Run locally", "Wait", "Cancel"];
const LOCAL_CHOICE = "You can run it on this computer instead, wait, or cancel.";

function plural(count: number, unit: string): string {
  return count === 1 ? unit : `${unit}s`;
}

function limitBody(resetAt: number | null, nowMs: number): string {
  if (resetAt === null) return `The reply did not say when usage comes back. ${LOCAL_CHOICE}`;
  const diffMs = resetAt - nowMs;
  if (diffMs <= 0) return `Usage should be back now. ${LOCAL_CHOICE}`;
  const minutes = Math.max(1, Math.round(diffMs / 60_000));
  if (minutes < 60) return `Usage resets in about ${minutes} ${plural(minutes, "minute")}. ${LOCAL_CHOICE}`;
  const hours = Math.round(minutes / 60);
  return `Usage resets in about ${hours} ${plural(hours, "hour")}. ${LOCAL_CHOICE}`;
}

// Plain-words card for the Faraday UI. Returns null when the reply needs no offer.
export function buildLocalOffer(verdict: ReplyVerdict, helperName: string, nowMs: number = Date.now()): LocalOffer | null {
  if (verdict.kind === "ok") return null;
  if (verdict.kind === "refusal") {
    return {
      title: "Cloud declined. Run locally?",
      body: `The cloud helper would not take this request. ${LOCAL_CHOICE}`,
      actions: [...ACTIONS],
    };
  }
  return {
    title: `${helperName} is out of usage. Run locally?`,
    body: limitBody(verdict.resetAt, nowMs),
    actions: [...ACTIONS],
  };
}
