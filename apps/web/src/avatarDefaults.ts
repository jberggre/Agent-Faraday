import type { LivingCharset, NebulaPersona } from "@faraday/nebula";

// Default glyph engine for each persona, in both the stage and the companion view.
// Explicit per-instance `charset` props still win over this rule.
export function defaultAvatarCharset(persona: NebulaPersona): LivingCharset {
  return persona === "nebula" ? "dense" : "braille";
}
