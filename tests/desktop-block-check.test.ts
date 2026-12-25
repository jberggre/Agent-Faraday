import test from "node:test";
import assert from "node:assert/strict";
import { checkWindow, type WindowInfo } from "../packages/kernel/src/desktop/blockCheck.ts";

function win(over: Partial<WindowInfo>): WindowInfo {
  return { wmClass: "firefox", title: "Example page", exe: "/usr/lib/firefox/firefox", pidTree: [], ...over };
}

test("terminals are blocked", () => {
  const r = checkWindow(win({ wmClass: "gnome-terminal-server", exe: "/usr/bin/gnome-terminal", title: "bash" }));
  assert.equal(r.blocked, true);
});

test("Faraday's own windows are blocked by the title marker", () => {
  const r = checkWindow(win({ wmClass: "electron", title: "Faraday - Chat" }));
  assert.equal(r.blocked, true);
});

test("banking windows are blocked by title", () => {
  const r = checkWindow(win({ title: "Chase - Online Banking" }));
  assert.equal(r.blocked, true);
});

test("password managers are blocked", () => {
  const r = checkWindow(win({ wmClass: "keepassxc", exe: "/usr/bin/keepassxc", title: "KeePassXC" }));
  assert.equal(r.blocked, true);
});

test("polkit agent windows are blocked", () => {
  const r = checkWindow(win({ wmClass: "polkit-gnome-authentication-agent-1", exe: "/usr/lib/policykit-1-gnome/polkit-gnome-authentication-agent-1" }));
  assert.equal(r.blocked, true);
});

test("pinentry windows are blocked", () => {
  const r = checkWindow(win({ wmClass: "pinentry-gtk-2", exe: "/usr/bin/pinentry-gtk-2", title: "Enter passphrase" }));
  assert.equal(r.blocked, true);
});

test("keyring windows are blocked", () => {
  const r = checkWindow(win({ wmClass: "seahorse", exe: "/usr/bin/seahorse", title: "Passwords and Keys" }));
  assert.equal(r.blocked, true);
});

test("an ordinary browser window is not blocked and has no warning", () => {
  const r = checkWindow(win({}));
  assert.deepEqual(r, { blocked: false });
});

test("a Freebuff process-tree match is not blocked but carries the strike warning", () => {
  const r = checkWindow(win({ wmClass: "someapp", title: "Some app", exe: "/usr/bin/someapp", pidTree: ["bash", "freebuff"] }));
  assert.equal(r.blocked, false);
  assert.ok(r.blocked === false && r.extraWarning && /strike/i.test(r.extraWarning));
});

test("a DeepAI Code window is not blocked and carries the strike warning", () => {
  const r = checkWindow(win({ wmClass: "deepai-code", title: "DeepAI Code", exe: "/usr/bin/deepai-code" }));
  assert.equal(r.blocked, false);
  assert.ok(r.blocked === false && r.extraWarning && /strike/i.test(r.extraWarning));
});

test("a terminal that runs Freebuff stays blocked as a terminal", () => {
  const r = checkWindow(win({ wmClass: "xterm", title: "freebuff", exe: "/usr/bin/xterm", pidTree: ["freebuff"] }));
  assert.equal(r.blocked, true);
});
