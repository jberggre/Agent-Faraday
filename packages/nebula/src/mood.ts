// Shared mood vocabulary for every nebula renderer. This is a leaf module so
// the living frames and the older God's Eye renderer can both use it without a
// circular import.

export const NEBULA_MOODS = [
  "idle",
  "listening",
  "thinking",
  "coding",
  "speaking",
  "verifying",
  "sleeping",
  "alert",
] as const;

export type NebulaMood = (typeof NEBULA_MOODS)[number];

const MOOD_ALIASES: Record<string, NebulaMood> = {
  idle: "idle",
  listening: "listening",
  thinking: "thinking",
  coding: "coding",
  speaking: "speaking",
  verifying: "verifying",
  verifying_code: "verifying",
  sleeping: "sleeping",
  alert: "alert",
  thermal_alert: "alert",
  waiting: "listening",
  working: "thinking",
  done: "idle",
};

export function normalizeNebulaMood(value: string | undefined): NebulaMood {
  return MOOD_ALIASES[(value ?? "").trim().toLowerCase()] ?? "idle";
}
