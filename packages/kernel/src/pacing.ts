export type Pool = {
  id: string;
  kind: "free" | "paid";
  used: number;
  limit: number;
  windowStart: string;
  resetAt: string;
};

const EPS = 1e-9;

export function pick(
  pools: Pool[],
  task: { private: boolean },
  now: string
): { choice: string; reason: "private" | "free" | "paid-behind-pace" | "paid-on-pace" | "local" } {
  if (task.private) {
    return { choice: "local", reason: "private" };
  }

  const nowMs = new Date(now).getTime();
  const dayMs = 24 * 60 * 60 * 1000;

  // Filter pools: skip if limit<=0, used>=limit, or now outside [windowStart, resetAt)
  const valid = pools.filter((p) => {
    if (p.limit <= 0) return false;
    if (p.used >= p.limit) return false;
    const startMs = new Date(p.windowStart).getTime();
    const endMs = new Date(p.resetAt).getTime();
    return nowMs >= startMs && nowMs < endMs;
  });

  // Rule 3: free pool with headroom wins, pick the one with most remaining
  const freePools = valid.filter((p) => p.kind === "free" && p.used < p.limit);
  if (freePools.length > 0) {
    let best = freePools[0];
    let bestRemaining = best.limit - best.used;
    for (let i = 1; i < freePools.length; i++) {
      const remaining = freePools[i].limit - freePools[i].used;
      if (remaining > bestRemaining) {
        best = freePools[i];
        bestRemaining = remaining;
      }
    }
    return { choice: best.id, reason: "free" };
  }

  // Rule 4: paid pools
  const paidPools = valid.filter((p) => p.kind === "paid");
  if (paidPools.length > 0) {
    const behindPace: Array<{ pool: Pool; gap: number }> = [];
    const onPace: Array<{ pool: Pool; usedFrac: number }> = [];

    for (const p of paidPools) {
      const startMs = new Date(p.windowStart).getTime();
      const endMs = new Date(p.resetAt).getTime();
      const elapsed = (nowMs - startMs) / (endMs - startMs);
      const usedFrac = p.used / p.limit;

      // Reserve check: if usedFrac >= 0.9, skip unless within 24h of resetAt
      if (usedFrac >= 0.9 - EPS) {
        const timeToReset = endMs - nowMs;
        if (timeToReset > dayMs) {
          // Still more than 24h away, skip this pool
          continue;
        }
        // Within 24h, reserve is released, but still skip if used >= limit
        if (p.used >= p.limit) {
          continue;
        }
      }

      // Pace check with epsilon for floating-point precision
      const diff = usedFrac - elapsed;
      if (diff < -0.10 - EPS) {
        // Behind pace
        behindPace.push({ pool: p, gap: -diff });
      } else if (diff <= 0.10 + EPS) {
        // On pace
        onPace.push({ pool: p, usedFrac });
      }
      // Ahead of pace (diff > 0.10 + EPS) is skipped
    }

    // Prefer behind-pace pools (largest gap first)
    if (behindPace.length > 0) {
      behindPace.sort((a, b) => b.gap - a.gap);
      return { choice: behindPace[0].pool.id, reason: "paid-behind-pace" };
    }

    // Then on-pace pools (smallest usedFrac first)
    if (onPace.length > 0) {
      onPace.sort((a, b) => a.usedFrac - b.usedFrac);
      return { choice: onPace[0].pool.id, reason: "paid-on-pace" };
    }
  }

  // Rule 5: fallback to local
  return { choice: "local", reason: "local" };
}