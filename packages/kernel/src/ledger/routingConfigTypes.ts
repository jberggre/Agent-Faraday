// Routing config shape. The database-backed loader (plan task 6) implements this;
// tests pass plain objects. Pure types only: no reads, no clock.
import type { StepKind } from "@faraday/protocol";
import type { ScoreConfig } from "./score.ts";

export type PoolKind = "free" | "subscription" | "metered";

export interface RoutingConfig {
  /** Fit in 0..1 for a step kind on a provider. */
  fit(kind: StepKind, providerId: string): number;
  /** Minimum fit a provider needs for a step kind to be considered. */
  floor(kind: StepKind): number;
  score: ScoreConfig;
}
