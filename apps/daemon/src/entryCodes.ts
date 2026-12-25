// One-time codes that let a browser in. Kept only in memory: each works once, for ten minutes. Only the control key can
// ask for one, so a program has to be able to read Faraday's data folder to get one, which nothing Faraday starts can.

import { randomBytes } from "node:crypto";

const LASTS_MS = 10 * 60_000;
const MOST_WAITING = 20;

export function entryCodes(now: () => number = Date.now) {
  const waiting = new Map<string, number>();
  return {
    issue(): string {
      const code = randomBytes(16).toString("hex");
      waiting.set(code, now() + LASTS_MS);
      for (const old of waiting.keys()) {
        if (waiting.size <= MOST_WAITING) break;
        waiting.delete(old);
      }
      return code;
    },
    redeem(code: string): boolean {
      const until = waiting.get(code);
      waiting.delete(code);
      return until !== undefined && now() <= until;
    },
  };
}
