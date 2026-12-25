import test from "node:test";
import assert from "node:assert/strict";
import { authorize, type GuiAction, type GuiScope } from "../packages/kernel/src/desktop/actionPolicy.ts";

const SCOPE: GuiScope = {
  apps: ["chrome"],
  hostnames: ["example.com"],
  actions: ["read", "navigate", "type", "click"],
};
const READ_ONLY: GuiScope = { apps: ["chrome"], hostnames: ["example.com"], actions: ["read"] };
const ON = { grantActive: true };
const OFF = { grantActive: false };

test("nothing is allowed without an active grant", () => {
  const r = authorize({ type: "read" }, SCOPE, OFF);
  assert.equal(r.allow, false);
  assert.equal(r.allow === false && r.needsOwner, false);
});

test("a read is allowed under a read scope with a grant", () => {
  assert.deepEqual(authorize({ type: "read" }, READ_ONLY, ON), { allow: true });
});

test("an action type outside the scope is refused", () => {
  const r = authorize({ type: "click", target: "Details" }, READ_ONLY, ON);
  assert.equal(r.allow, false);
});

test("navigate to a listed hostname is allowed", () => {
  const r = authorize({ type: "navigate", url: "https://example.com/page" }, SCOPE, ON);
  assert.deepEqual(r, { allow: true });
});

test("navigate to a subdomain of a listed hostname is refused", () => {
  const r = authorize({ type: "navigate", url: "https://sub.example.com/" }, SCOPE, ON);
  assert.equal(r.allow, false);
});

test("navigate to an unlisted host is refused", () => {
  const r = authorize({ type: "navigate", url: "https://evil.com/login" }, SCOPE, ON);
  assert.equal(r.allow, false);
});

test("file, javascript and data URLs are always refused", () => {
  for (const url of ["file:///etc/passwd", "javascript:alert(1)", "data:text/html,hi"]) {
    const r = authorize({ type: "navigate", url }, SCOPE, ON);
    assert.equal(r.allow, false, url);
    assert.equal(r.allow === false && r.needsOwner, false, url);
  }
});

test("type needs a named field", () => {
  const r = authorize({ type: "type", text: "hello" }, SCOPE, ON);
  assert.equal(r.allow, false);
});

test("type into a named field is allowed", () => {
  const r = authorize({ type: "type", fieldName: "Search", text: "hello" }, SCOPE, ON);
  assert.deepEqual(r, { allow: true });
});

test("type with text read from the screen is refused", () => {
  const r = authorize({ type: "type", fieldName: "Search", text: "hello", fromScreenText: true }, SCOPE, ON);
  assert.equal(r.allow, false);
});

test("type of secret-looking text is refused", () => {
  const r = authorize({ type: "type", fieldName: "Notes", text: "my api_key is here" }, SCOPE, ON);
  assert.equal(r.allow, false);
});

test("type into a password field is refused", () => {
  const r = authorize({ type: "type", fieldName: "Password", text: "hunter2" }, SCOPE, ON);
  assert.equal(r.allow, false);
});

test("Enter is refused when the scope does not list click", () => {
  const r = authorize({ type: "press", key: "Enter" }, { ...SCOPE, actions: ["read", "type"] }, ON);
  assert.equal(r.allow, false);
  assert.equal(r.allow === false && r.needsOwner, false);
});

test("Enter with click in scope still needs the owner", () => {
  const r = authorize({ type: "press", key: "Enter" }, SCOPE, ON);
  assert.equal(r.allow, false);
  assert.equal(r.allow === false && r.needsOwner, true);
});

test("a sensitive target label such as Send needs the owner", () => {
  const r = authorize({ type: "click", target: "Send" }, SCOPE, ON);
  assert.equal(r.allow, false);
  assert.equal(r.allow === false && r.needsOwner, true);
});

test("sensitive labels cover pay, delete, sign in and install", () => {
  for (const target of ["Pay now", "Delete", "Sign in", "Install"]) {
    const r = authorize({ type: "click", target }, SCOPE, ON);
    assert.equal(r.allow === false && r.needsOwner, true, target);
  }
});

test("an ordinary click on a plain label is allowed", () => {
  assert.deepEqual(authorize({ type: "click", target: "Show more" }, SCOPE, ON), { allow: true });
});
