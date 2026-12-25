const MS_PER_UNIT: Record<string, number> = { h: 3_600_000, m: 60_000, s: 1_000 };

// "try again in 2h", "resets in 45 minutes"
const RELATIVE_PATTERN =
  /\b(?:try again|resets?|available|come back)\s+(?:again\s+)?in\s+(\d+(?:\.\d+)?)\s*(hours?|hrs?|h|minutes?|mins?|m|seconds?|secs?|s)\b/i;

// "resets 3pm (Europe/London)", "resets at 15:00 Europe/London", "resets 3pm" (zone from param)
const ZONED_PATTERN =
  /\bresets?\s+(?:at\s+)?(\d{1,2})(?::(\d{2}))?(?!\d)\s*(am|pm)?(?:\s*\(?\s*([A-Za-z_]+\/[A-Za-z_]+(?:\/[A-Za-z_]+)?)\s*\)?)?/i;

function relativeReset(text: string, now: string): string | undefined {
  const m = text.match(RELATIVE_PATTERN);
  if (!m) return undefined;
  const base = Date.parse(now);
  if (Number.isNaN(base)) return undefined;
  const unit = MS_PER_UNIT[m[2][0].toLowerCase()];
  return new Date(base + Number(m[1]) * unit).toISOString();
}

/** Offset of `tz` from UTC at the instant, in ms (positive east of Greenwich). */
function zoneOffsetMs(instantMs: number, tz: string): number {
  const parts = new Intl.DateTimeFormat("en-US", {
    timeZone: tz,
    hourCycle: "h23",
    year: "numeric",
    month: "numeric",
    day: "numeric",
    hour: "numeric",
    minute: "numeric",
    second: "numeric",
  }).formatToParts(new Date(instantMs));
  const f = (type: string) => Number(parts.find((p) => p.type === type)?.value);
  const asUtc = Date.UTC(f("year"), f("month") - 1, f("day"), f("hour"), f("minute"), f("second"));
  return asUtc - Math.floor(instantMs / 1000) * 1000;
}

/** Wall-clock time in `tz` on the given calendar day, as a UTC instant. Day may overflow. */
function zonedWallClockToUtc(y: number, mo: number, d: number, h: number, mi: number, tz: string): number {
  const guess = Date.UTC(y, mo - 1, d, h, mi);
  const first = guess - zoneOffsetMs(guess, tz);
  return guess - zoneOffsetMs(first, tz);
}

function zonedReset(text: string, now: string, tzParam: string | undefined): string | undefined {
  const m = text.match(ZONED_PATTERN);
  if (!m) return undefined;
  const nowMs = Date.parse(now);
  const tz = m[4] ?? tzParam;
  if (Number.isNaN(nowMs) || !tz) return undefined;

  let hour = Number(m[1]);
  const minute = m[2] ? Number(m[2]) : 0;
  const meridiem = m[3]?.toLowerCase();
  if (meridiem) {
    if (hour < 1 || hour > 12) return undefined;
    if (meridiem === "pm" && hour < 12) hour += 12;
    if (meridiem === "am" && hour === 12) hour = 0;
  }
  if (hour > 23 || minute > 59) return undefined;

  // Calendar date of "now" in the zone, then the next occurrence of that wall-clock time.
  const today = new Intl.DateTimeFormat("en-US", {
    timeZone: tz,
    year: "numeric",
    month: "numeric",
    day: "numeric",
  }).formatToParts(new Date(nowMs));
  const f = (type: string) => Number(today.find((p) => p.type === type)?.value);
  const y = f("year");
  const mo = f("month");
  const d = f("day");

  let target = zonedWallClockToUtc(y, mo, d, hour, minute, tz);
  if (target <= nowMs) target = zonedWallClockToUtc(y, mo, d + 1, hour, minute, tz);
  return new Date(target).toISOString();
}

export function parseLimitError(
  text: string,
  now?: string,
  tz?: string,
): {
  provider: string;
  kind: "rate" | "quota" | "none";
  resetAt?: string;
} {
  try {
    const lower = text.toLowerCase();

    // Provider detection
    let provider = "unknown";
    if (lower.includes("claude")) {
      provider = "claude";
    } else if (lower.includes("gemini")) {
      provider = "gemini";
    }

    // Kind detection
    let kind: "rate" | "quota" | "none" = "none";

    // Quota patterns
    const quotaPatterns = [
      /usage limit reached/i,
      /weekly limit/i,
      /5-hour limit/i,
      /quota exceeded/i,
      /resource_exhausted/i,
      /quota.*exceeded/i,
      /exceeded.*quota/i,
    ];

    if (quotaPatterns.some((p) => p.test(text))) {
      kind = "quota";
    }

    // Rate patterns
    const ratePatterns = [
      /429\s+too many requests/i,
      /too many requests/i,
      /rate limit/i,
      /retry in \d+/i,
    ];

    // Special case: 429 as a whole word next to error context
    const has429Context = /\b429\b/i.test(text) &&
      /(http|error|too many requests|rate limit)/i.test(text);

    if (kind !== "quota" && (ratePatterns.some((p) => p.test(text)) || has429Context)) {
      kind = "rate";
    }

    // ResetAt detection - look for ISO date-time strings
    let resetAt: string | undefined;
    const isoDatePattern = /\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})?/;
    const match = text.match(isoDatePattern);
    if (match) {
      try {
        const date = new Date(match[0]);
        if (!isNaN(date.getTime())) {
          resetAt = date.toISOString();
        }
      } catch {
        // Invalid date, leave undefined
      }
    } else if (now !== undefined) {
      // Relative durations and zoned wall-clock times, resolved against the caller's clock.
      try {
        resetAt = relativeReset(text, now) ?? zonedReset(text, now, tz);
      } catch {
        // Unknown zone or malformed input: leave resetAt undefined
      }
    }

    return { provider, kind, resetAt };
  } catch {
    return { provider: "unknown", kind: "none" };
  }
}
