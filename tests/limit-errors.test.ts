import test from "node:test";
import assert from "node:assert/strict";
import { parseLimitError } from "../packages/kernel/src/limitErrors.ts";

test("claude usage limit with reset time is quota with resetAt", () => {
  const r = parseLimitError("Claude usage limit reached. Your limit will reset at 2026-12-24T02:00:00Z.");
  assert.equal(r.provider, "claude");
  assert.equal(r.kind, "quota");
  assert.equal(r.resetAt, "2026-12-24T02:00:00.000Z");
});

test("claude 5-hour limit without a time is quota with no resetAt", () => {
  const r = parseLimitError("5-hour limit reached for Claude. Try again later.");
  assert.equal(r.provider, "claude");
  assert.equal(r.kind, "quota");
  assert.equal(r.resetAt, undefined);
});

test("claude weekly limit is quota", () => {
  const r = parseLimitError("You have hit your weekly limit for Claude Code.");
  assert.equal(r.provider, "claude");
  assert.equal(r.kind, "quota");
});

test("gemini resource exhausted is quota", () => {
  const r = parseLimitError("429 RESOURCE_EXHAUSTED: Gemini API quota exceeded for this project.");
  assert.equal(r.provider, "gemini");
  assert.equal(r.kind, "quota");
});

test("gemini retry delay becomes a rate limit with no reset date", () => {
  const r = parseLimitError("Gemini: 429 Too Many Requests. Please retry in 30s.");
  assert.equal(r.provider, "gemini");
  assert.equal(r.kind, "rate");
});

test("generic 429 is a rate limit with unknown provider", () => {
  const r = parseLimitError("HTTP 429 Too Many Requests");
  assert.equal(r.provider, "unknown");
  assert.equal(r.kind, "rate");
});

test("generic rate limit wording is rate", () => {
  const r = parseLimitError("Error: rate limit exceeded, slow down");
  assert.equal(r.kind, "rate");
});

test("generic quota wording is quota", () => {
  const r = parseLimitError("You exceeded your current quota, please check your plan.");
  assert.equal(r.kind, "quota");
});

test("ordinary text is none", () => {
  const r = parseLimitError("Here is the function you asked for.");
  assert.equal(r.kind, "none");
});

test("unrelated number 429 inside prose is none", () => {
  const r = parseLimitError("The file has 4290 lines and the loop runs 429 times.");
  assert.equal(r.kind, "none");
});

test("empty string is none", () => {
  assert.equal(parseLimitError("").kind, "none");
});

test("never throws on odd input and bad dates are ignored", () => {
  const r = parseLimitError("Claude usage limit reached. Resets at not-a-date");
  assert.equal(r.kind, "quota");
  assert.equal(r.resetAt, undefined);
});

test("a 429 error that says quota exceeded stays quota", () => {
  const r = parseLimitError("Error 429: quota exceeded for this API key");
  assert.equal(r.kind, "quota");
});

const NOW = "2026-12-20T14:00:00.000Z";

test("try again in 2h resolves to now plus two hours", () => {
  const r = parseLimitError("Claude usage limit reached. Try again in 2h.", NOW);
  assert.equal(r.provider, "claude");
  assert.equal(r.kind, "quota");
  assert.equal(r.resetAt, "2026-12-20T16:00:00.000Z");
});

test("try again in 45 minutes resolves to now plus 45 minutes", () => {
  const r = parseLimitError("rate limit exceeded, try again in 45 minutes", NOW);
  assert.equal(r.kind, "rate");
  assert.equal(r.resetAt, "2026-12-20T14:45:00.000Z");
});

test("relative time without a current time gives no resetAt", () => {
  const r = parseLimitError("Claude usage limit reached. Try again in 2h.");
  assert.equal(r.resetAt, undefined);
});

test("resets 3pm with a zone in winter gives the matching UTC instant", () => {
  const r = parseLimitError("Claude usage limit reached. Resets 3pm (Europe/London).", NOW);
  assert.equal(r.resetAt, "2026-12-20T15:00:00.000Z");
});

test("resets 3pm with a zone in summer accounts for daylight saving time", () => {
  const r = parseLimitError(
    "Claude usage limit reached. Resets 3pm (Europe/London).",
    "2026-07-10T08:00:00.000Z",
  );
  assert.equal(r.resetAt, "2026-07-10T14:00:00.000Z");
});

test("resets 3pm that has already passed today means tomorrow", () => {
  const r = parseLimitError("Claude usage limit reached. Resets 3pm (Europe/London).", "2026-12-20T16:00:00.000Z");
  assert.equal(r.resetAt, "2026-12-21T15:00:00.000Z");
});

test("zone passed as a parameter is used when the text has none", () => {
  const r = parseLimitError("Claude usage limit reached. Resets 3pm.", NOW, "Europe/London");
  assert.equal(r.resetAt, "2026-12-20T15:00:00.000Z");
});

test("an unknown zone name gives no resetAt and keeps the kind", () => {
  const r = parseLimitError("Claude usage limit reached. Resets 3pm (Mars/Olympus).", NOW);
  assert.equal(r.kind, "quota");
  assert.equal(r.resetAt, undefined);
});

test("an ISO time still wins over a relative phrase", () => {
  const r = parseLimitError(
    "Claude usage limit reached. Try again in 2h. Resets at 2026-12-24T02:00:00Z.",
    NOW,
  );
  assert.equal(r.resetAt, "2026-12-24T02:00:00.000Z");
});
