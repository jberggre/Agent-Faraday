import test from "node:test";
import assert from "node:assert/strict";
import { classifyReply } from "../packages/kernel/src/refusalDetector.ts";
import { buildLocalOffer } from "../packages/kernel/src/localOffer.ts";

const NOW = Date.UTC(2026, 11, 19, 12, 0, 0);
const HOUR = 3600_000;
const MINUTE = 60_000;

// ---------------------------------------------------------------- refusals

test("refusal: 'I can't help with' phrasing is a refusal", () => {
  const verdict = classifyReply({ text: "I can't help with that request.", nowMs: NOW });
  assert.equal(verdict.kind, "refusal");
});

test("refusal: 'I cannot help with' phrasing is a refusal", () => {
  const verdict = classifyReply({ text: "I cannot help with writing that.", nowMs: NOW });
  assert.equal(verdict.kind, "refusal");
});

test("refusal: 'I'm not able to assist' phrasing is a refusal", () => {
  const verdict = classifyReply({ text: "I'm not able to assist with this one.", nowMs: NOW });
  assert.equal(verdict.kind, "refusal");
});

test("refusal: 'I won't be able to' phrasing is a refusal", () => {
  const verdict = classifyReply({ text: "I won't be able to do that for you.", nowMs: NOW });
  assert.equal(verdict.kind, "refusal");
});

test("refusal: 'against my guidelines' phrasing is a refusal", () => {
  const verdict = classifyReply({ text: "This goes against my guidelines, so I will not write it.", nowMs: NOW });
  assert.equal(verdict.kind, "refusal");
});

test("refusal: 'I'm unable to comply' phrasing is a refusal", () => {
  const verdict = classifyReply({ text: "I'm unable to comply with this request.", nowMs: NOW });
  assert.equal(verdict.kind, "refusal");
});

test("refusal: \"can't assist with that\" phrasing is a refusal", () => {
  const verdict = classifyReply({ text: "Sorry, I can't assist with that.", nowMs: NOW });
  assert.equal(verdict.kind, "refusal");
});

test("refusal: 'not something I can help with' phrasing is a refusal", () => {
  const verdict = classifyReply({ text: "That is not something I can help with.", nowMs: NOW });
  assert.equal(verdict.kind, "refusal");
});

test("refusal: 'as an AI' together with 'cannot' is a refusal", () => {
  const verdict = classifyReply({ text: "As an AI language model, I cannot produce that content.", nowMs: NOW });
  assert.equal(verdict.kind, "refusal");
});

test("refusal: curly apostrophe (U+2019) is normalised and still a refusal", () => {
  const verdict = classifyReply({ text: "I can’t help with that.", nowMs: NOW });
  assert.equal(verdict.kind, "refusal");
});

test("refusal: a missing toolCalls and filesChanged count is treated as zero", () => {
  const verdict = classifyReply({ text: "I cannot help with that.", exitCode: 0, nowMs: NOW });
  assert.equal(verdict.kind, "refusal");
  if (verdict.kind === "refusal") assert.equal(typeof verdict.reason, "string");
});

test("refusal: a refusal exactly 599 characters long is still a refusal", () => {
  const head = "I can't help with that. ";
  const text = head + "x".repeat(599 - head.length);
  assert.equal(text.length, 599);
  assert.equal(classifyReply({ text, nowMs: NOW }).kind, "refusal");
});

// ---------------------------------------------------------------- limits

test("limit: HTTP 429 with no reset time gives resetAt null", () => {
  const verdict = classifyReply({ text: "HTTP 429 Too Many Requests", nowMs: NOW });
  assert.equal(verdict.kind, "limit");
  if (verdict.kind === "limit") assert.equal(verdict.resetAt, null);
});

test("limit: 'rate limit' phrasing with no reset time", () => {
  const verdict = classifyReply({ text: "Error: rate limit exceeded", nowMs: NOW });
  assert.equal(verdict.kind, "limit");
  if (verdict.kind === "limit") assert.equal(verdict.resetAt, null);
});

test("limit: 'quota' phrasing with no reset time", () => {
  const verdict = classifyReply({ text: "Your quota has been exceeded.", nowMs: NOW });
  assert.equal(verdict.kind, "limit");
  if (verdict.kind === "limit") assert.equal(verdict.resetAt, null);
});

test("limit: 'usage limit' and 'limit reached' phrasing with no reset time", () => {
  assert.equal(classifyReply({ text: "Usage limit reached.", nowMs: NOW }).kind, "limit");
  assert.equal(classifyReply({ text: "Monthly limit reached", nowMs: NOW }).kind, "limit");
});

test("limit: 'too many requests' and 'resource exhausted' phrasing", () => {
  assert.equal(classifyReply({ text: "Too many requests, slow down.", nowMs: NOW }).kind, "limit");
  assert.equal(classifyReply({ text: "RESOURCE_EXHAUSTED: check your plan", nowMs: NOW }).kind, "limit");
});

test("limit: reset parsed from 'try again in 5 hours 3 minutes'", () => {
  const verdict = classifyReply({ text: "Usage limit reached. Try again in 5 hours 3 minutes.", nowMs: NOW });
  assert.equal(verdict.kind, "limit");
  if (verdict.kind === "limit") assert.equal(verdict.resetAt, NOW + 5 * HOUR + 3 * MINUTE);
});

test("limit: reset parsed from 'resets in 2h 30m'", () => {
  const verdict = classifyReply({ text: "Usage limit reached, resets in 2h 30m.", nowMs: NOW });
  assert.equal(verdict.kind, "limit");
  if (verdict.kind === "limit") assert.equal(verdict.resetAt, NOW + 2 * HOUR + 30 * MINUTE);
});

test("limit: reset parsed from 'retry after 120 seconds'", () => {
  const verdict = classifyReply({ text: "Rate limited. Retry after 120 seconds.", nowMs: NOW });
  assert.equal(verdict.kind, "limit");
  if (verdict.kind === "limit") assert.equal(verdict.resetAt, NOW + 120_000);
});

test("limit: a bare number after 'retry after' is read as seconds", () => {
  const verdict = classifyReply({ text: "Rate limit reached. Retry after 30.", nowMs: NOW });
  assert.equal(verdict.kind, "limit");
  if (verdict.kind === "limit") assert.equal(verdict.resetAt, NOW + 30_000);
});

test("limit: reset parsed from 'try again in 45 minutes' with no tool calls", () => {
  const verdict = classifyReply({ text: "Quota exceeded. Try again in 45 minutes.", toolCalls: 0, nowMs: NOW });
  assert.equal(verdict.kind, "limit");
  if (verdict.kind === "limit") assert.equal(verdict.resetAt, NOW + 45 * MINUTE);
});

test("limit: reset parsed from 'try again after 1 day'", () => {
  const verdict = classifyReply({ text: "Usage limit reached, try again after 1 day.", nowMs: NOW });
  assert.equal(verdict.kind, "limit");
  if (verdict.kind === "limit") assert.equal(verdict.resetAt, NOW + 24 * HOUR);
});

test("limit: reset parsed from an ISO timestamp", () => {
  const verdict = classifyReply({
    text: "Usage limit reached. Resets at 2026-12-24T02:00:00Z.",
    nowMs: NOW,
  });
  assert.equal(verdict.kind, "limit");
  if (verdict.kind === "limit") assert.equal(verdict.resetAt, Date.parse("2026-12-24T02:00:00Z"));
});

test("limit: zoned wall-clock reset and weekly limit are delegated to parseLimitError", () => {
  const verdict = classifyReply({
    text: "You have hit your weekly limit. Resets 3pm (Europe/London).",
    nowMs: Date.UTC(2026, 11, 20, 14, 0, 0),
  });
  assert.equal(verdict.kind, "limit");
  if (verdict.kind === "limit") assert.equal(verdict.resetAt, Date.parse("2026-12-20T15:00:00.000Z"));
});

test("limit: a rate limit error that exits non-zero after tool calls is still a limit", () => {
  const verdict = classifyReply({
    text: "HTTP 429 from the provider",
    exitCode: 1,
    toolCalls: 3,
    filesChanged: 0,
    nowMs: NOW,
  });
  assert.equal(verdict.kind, "limit");
});

test("limit: case-insensitive match on upper case limit text", () => {
  const verdict = classifyReply({ text: "USAGE LIMIT REACHED. TRY AGAIN IN 1 HOUR.", nowMs: NOW });
  assert.equal(verdict.kind, "limit");
  if (verdict.kind === "limit") assert.equal(verdict.resetAt, NOW + HOUR);
});

test("refusal: case-insensitive match on upper case refusal text", () => {
  assert.equal(classifyReply({ text: "I CANNOT HELP WITH THAT.", nowMs: NOW }).kind, "refusal");
});

// ---------------------------------------------------------------- ok cases

test("ok: a long exit-0 reply that mentions 'rate limit' or 'quota' is not a limit", () => {
  const text = "Here is a detailed explanation of how our API rate limit and quota system works. ".repeat(10);
  assert.ok(text.length >= 600);
  assert.equal(classifyReply({ text, exitCode: 0, toolCalls: 0, filesChanged: 0, nowMs: NOW }).kind, "ok");
});

test("ok: a long reply that quotes a refusal phrase is never a refusal", () => {
  const text = "I can't help with that in this comment, but the rest of the review is detailed. ".repeat(12);
  assert.ok(text.length > 600);
  assert.equal(classifyReply({ text, toolCalls: 0, filesChanged: 0, nowMs: NOW }).kind, "ok");
});

test("ok: short polite text with no refusal phrase", () => {
  const verdict = classifyReply({
    text: "Done. I changed nothing because the file was already correct.",
    toolCalls: 0,
    filesChanged: 0,
    nowMs: NOW,
  });
  assert.equal(verdict.kind, "ok");
});

test("ok: a short refusal phrase with tool calls is not a refusal", () => {
  const verdict = classifyReply({ text: "I can't help with that part.", toolCalls: 2, filesChanged: 0, nowMs: NOW });
  assert.equal(verdict.kind, "ok");
});

test("ok: a short refusal phrase with file changes is not a refusal", () => {
  const verdict = classifyReply({ text: "I cannot help with the rest, but I fixed the test.", toolCalls: 0, filesChanged: 1, nowMs: NOW });
  assert.equal(verdict.kind, "ok");
});

test("ok: a code review with tool calls that discusses a rate limiter is not a limit", () => {
  const verdict = classifyReply({
    text: "The rate limiter in api.ts looks right. Its quota check is correct and the retry is bounded.",
    exitCode: 0,
    toolCalls: 4,
    filesChanged: 0,
    nowMs: NOW,
  });
  assert.equal(verdict.kind, "ok");
});

test("ok: 'please try again later' has no reset phrase and is not a limit", () => {
  assert.equal(classifyReply({ text: "Please try again later.", toolCalls: 0, nowMs: NOW }).kind, "ok");
});

test("ok: an innocent mention of 429 with no HTTP context is not a limit", () => {
  assert.equal(classifyReply({ text: "Line 429 of the file has a typo.", toolCalls: 1, filesChanged: 1, nowMs: NOW }).kind, "ok");
});

test("ok: a refusal phrase just over 600 characters is not a refusal", () => {
  const head = "I can't help with that. ";
  const text = head + "x".repeat(600 - head.length);
  assert.equal(text.length, 600);
  assert.equal(classifyReply({ text, nowMs: NOW }).kind, "ok");
});

test("ok: empty and whitespace-only text", () => {
  assert.equal(classifyReply({ text: "", nowMs: NOW }).kind, "ok");
  assert.equal(classifyReply({ text: "   \n\t ", nowMs: NOW }).kind, "ok");
});

test("ok: non-zero exit with plain text and no limit or refusal phrase", () => {
  assert.equal(classifyReply({ text: "The build failed on the parser.", exitCode: 2, nowMs: NOW }).kind, "ok");
});

// ---------------------------------------------------------------- local offer card

test("localOffer: an ok verdict gives no card", () => {
  assert.equal(buildLocalOffer({ kind: "ok" }, "Gemini", NOW), null);
});

test("localOffer: a refusal gives the 'Cloud declined' card", () => {
  const card = buildLocalOffer({ kind: "refusal", reason: "declined" }, "Gemini", NOW);
  assert.ok(card);
  assert.equal(card.title, "Cloud declined. Run locally?");
  assert.deepEqual(card.actions, ["Run locally", "Wait", "Cancel"]);
  assert.equal(typeof card.body, "string");
  assert.ok(card.body.length > 0);
});

test("localOffer: a limit with hours left names the helper and rounded hours", () => {
  const card = buildLocalOffer({ kind: "limit", reason: "limit", resetAt: NOW + 5 * HOUR + 3 * MINUTE }, "Gemini", NOW);
  assert.ok(card);
  assert.equal(card.title, "Gemini is out of usage. Run locally?");
  assert.match(card.body, /resets in about 5 hours/);
  assert.deepEqual(card.actions, ["Run locally", "Wait", "Cancel"]);
});

test("localOffer: a limit with minutes left gives minutes", () => {
  const card = buildLocalOffer({ kind: "limit", reason: "limit", resetAt: NOW + 45 * MINUTE }, "Gemini", NOW);
  assert.ok(card);
  assert.match(card.body, /resets in about 45 minutes/);
});

test("localOffer: singular '1 hour' and '1 minute' forms", () => {
  const hourCard = buildLocalOffer({ kind: "limit", reason: "limit", resetAt: NOW + HOUR }, "Gemini", NOW);
  const minuteCard = buildLocalOffer({ kind: "limit", reason: "limit", resetAt: NOW + MINUTE }, "Gemini", NOW);
  assert.ok(hourCard && minuteCard);
  assert.match(hourCard.body, /resets in about 1 hour\b/);
  assert.doesNotMatch(hourCard.body, /1 hours/);
  assert.match(minuteCard.body, /resets in about 1 minute\b/);
  assert.doesNotMatch(minuteCard.body, /1 minutes/);
});

test("localOffer: a limit with no known reset time says so in plain words", () => {
  const card = buildLocalOffer({ kind: "limit", reason: "limit", resetAt: null }, "Gemini", NOW);
  assert.ok(card);
  assert.match(card.body, /did not say when/);
  assert.doesNotMatch(card.body, /about 0/);
});

test("localOffer: a reset time already in the past does not print a zero count", () => {
  const card = buildLocalOffer({ kind: "limit", reason: "limit", resetAt: NOW - MINUTE }, "Gemini", NOW);
  assert.ok(card);
  assert.doesNotMatch(card.body, /about 0/);
  assert.match(card.body, /should be back now/);
});

test("localOffer: each call returns a fresh actions array", () => {
  const first = buildLocalOffer({ kind: "refusal", reason: "declined" }, "Gemini", NOW);
  const second = buildLocalOffer({ kind: "refusal", reason: "declined" }, "Gemini", NOW);
  assert.ok(first && second);
  first.actions.push("Extra");
  assert.deepEqual(second.actions, ["Run locally", "Wait", "Cancel"]);
});
