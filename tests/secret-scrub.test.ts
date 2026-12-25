import test from "node:test";
import assert from "node:assert/strict";
import { scrubSecrets, registerSecrets } from "../packages/kernel/src/secretScrub.ts";

test("plain text is unchanged", () => {
  assert.equal(scrubSecrets("server started on port 3000"), "server started on port 3000");
});

test("sk- style keys are masked", () => {
  const out = scrubSecrets("using key sk-abcdef1234567890ABCDEF now");
  assert.ok(!out.includes("abcdef1234567890"));
  assert.ok(out.includes("[hidden]"));
});

test("bearer tokens are masked but the word Bearer stays", () => {
  const out = scrubSecrets("Authorization: Bearer eyJhbGciOi.abc.def");
  assert.ok(!out.includes("eyJhbGciOi"));
  assert.ok(out.includes("Bearer [hidden]"));
});

test("github and aws style tokens are masked", () => {
  const out = scrubSecrets("ghp_ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789 and AKIAIOSFODNN7EXAMPLE");
  assert.ok(!out.includes("ghp_ABCDEF"));
  assert.ok(!out.includes("AKIAIOSFODNN7EXAMPLE"));
});

test("name=value pairs with secret-looking names have the value masked", () => {
  assert.equal(scrubSecrets("API_KEY=abc123xyz"), "API_KEY=[hidden]");
  assert.equal(scrubSecrets("password: hunter2"), "password: [hidden]");
  assert.equal(scrubSecrets("export GITHUB_TOKEN=zzz999"), "export GITHUB_TOKEN=[hidden]");
});

test("names that are not secret-looking keep their values", () => {
  assert.equal(scrubSecrets("PORT=3000 NAME=demo"), "PORT=3000 NAME=demo");
});

test("exact secret values passed in are masked wherever they appear", () => {
  const out = scrubSecrets("connecting with s3cr3tvalue to host", ["s3cr3tvalue"]);
  assert.equal(out, "connecting with [hidden] to host");
});

test("very short extra secrets are ignored so common words are not wrecked", () => {
  assert.equal(scrubSecrets("the cat sat", ["at", "a"]), "the cat sat");
});

test("empty input and repeated runs are stable", () => {
  assert.equal(scrubSecrets(""), "");
  const once = scrubSecrets("API_KEY=abc123xyz");
  assert.equal(scrubSecrets(once), once);
});

test("quoted values with spaces are masked whole", () => {
  assert.equal(scrubSecrets('DB_PASSWORD="my pass word" next'), "DB_PASSWORD=[hidden] next");
  assert.equal(scrubSecrets("token: 'a b c' ok"), "token: [hidden] ok");
});

test("words that merely contain sk- are not treated as keys", () => {
  assert.equal(scrubSecrets("desk-abcdefghijklmnopqrstuv"), "desk-abcdefghijklmnopqrstuv");
});

test("a registered stored secret inside a log line becomes [redacted]", () => {
  registerSecrets(["zq7-registered-value-91"]);
  const out = scrubSecrets("upstream said bad key zq7-registered-value-91 ok");
  assert.equal(out, "upstream said bad key [redacted] ok");
});

test("a registered value is also masked in its trimmed form", () => {
  registerSecrets(["  zq8-padded-value-42\n"]);
  const out = scrubSecrets("got zq8-padded-value-42 back");
  assert.equal(out, "got [redacted] back");
});

test("a registered value shorter than 8 characters is not registered", () => {
  registerSecrets(["abc"]);
  assert.equal(scrubSecrets("abc def"), "abc def");
});
