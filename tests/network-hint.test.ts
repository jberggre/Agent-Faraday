import test from "node:test";
import assert from "node:assert/strict";
import { networkHint } from "../packages/kernel/src/tools.ts";

test("a command that failed for want of network is told how to get it", () => {
  for (const output of [
    "curl: (6) Could not resolve host: registry.npmjs.org",
    "npm error code EAI_AGAIN",
    "Error: getaddrinfo ENOTFOUND example.com",
    "Temporary failure in name resolution",
    "connect: Network is unreachable",
  ]) assert.match(networkHint(output, 1) ?? "", /run_background with network: true/, output);
});

test("a command that worked, or failed for another reason, gets no such line", () => {
  assert.equal(networkHint("Could not resolve host: x", 0), null);
  assert.equal(networkHint("1 test failed", 1), null);
});
