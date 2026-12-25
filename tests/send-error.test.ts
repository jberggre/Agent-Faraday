import test from "node:test";
import assert from "node:assert/strict";
import { plainSendError, BENCH_NOTICE } from "../apps/web/src/sendError.ts";

test("a benchmark-busy 400 becomes the plain-words notice", () => {
  const server = "A model benchmark is running. Wait for it to finish or cancel it in Settings -> Models.";
  assert.equal(plainSendError(server), BENCH_NOTICE);
  assert.equal(
    BENCH_NOTICE,
    "A model test is running, so chats are waiting. You can wait for it to finish, or cancel it in Settings, then Models.",
  );
});

test("the benchmark match ignores case and surrounding text", () => {
  assert.equal(plainSendError("Request failed: a MODEL BENCHMARK IS RUNNING now"), BENCH_NOTICE);
});

test("any other server error is shown as its own message", () => {
  assert.equal(plainSendError("Session not found"), "Session not found");
  assert.equal(plainSendError("  Route unavailable  "), "Route unavailable");
});

test("an empty error message still gives the person a readable notice", () => {
  assert.equal(plainSendError(""), "Your message was not sent. Try again.");
  assert.equal(plainSendError("   "), "Your message was not sent. Try again.");
});
