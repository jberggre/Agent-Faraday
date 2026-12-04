import test from "node:test";
import assert from "node:assert/strict";

import { renderSigninModal, signinHelperName } from "../components/helper-signin.js";
import { renderConnectionsHub } from "../views/connections-hub.js";

const setup = {
  helpers: [
    { name: "antigravity", state: "needs_sign_in", reason: "needs sign-in (agy)", command: "agy", hint: "Open a terminal and run agy once, then follow the sign-in steps." },
    { name: "antigravity-hydrogen", state: "ready", reason: "ready", command: "agy", hint: "" },
    { name: "copilot", state: "ready", reason: "ready", command: "copilot", hint: "Run copilot, then /login." },
  ],
  local_models: 3,
};

test("Connect on a card opens the sign-in window for that assistant, not another tab", () => {
  const html = renderConnectionsHub({ setup });
  const card = html.slice(html.indexOf('data-assistant-id="antigravity"'), html.indexOf("</article>", html.indexOf('data-assistant-id="antigravity"')));
  assert.match(card, /data-action="signin-open" data-assistant="antigravity"/);
  assert.doesNotMatch(card, /open-addon-tab/);
  assert.match(html, /data-action="signin-open"[^>]*>[^<]*Add an assistant/);
});

test("step 1 lists the assistants with their measured states", () => {
  const html = renderSigninModal({ signin: { step: 1 }, setup });
  assert.match(html, /1<\/span> Provider/);
  assert.doesNotMatch(html, /data-assistant="gemini"/);
  assert.match(html, /data-action="signin-pick" data-assistant="antigravity"/);
  assert.match(html, /data-action="signin-pick" data-assistant="copilot"/);
  assert.doesNotMatch(html, /data-assistant="codex"/);
});

test("step 2 opens the tool's own sign-in in a terminal and shows the command", () => {
  const html = renderSigninModal({ signin: { step: 2, id: "antigravity" }, setup });
  assert.match(html, /data-action="signin-terminal"/);
  assert.match(html, /<code>agy<\/code>/);
  assert.match(html, /run agy once/);
  assert.match(html, /Faraday never sees your password/);
  const opened = renderSigninModal({ signin: { step: 2, id: "antigravity", opened: { opened: true, command: "agy" } }, setup });
  assert.match(opened, /A terminal window opened/);
  const manual = renderSigninModal({ signin: { step: 2, id: "antigravity", opened: { opened: false, command: "agy", why: "No terminal program was found, so run the command yourself." } }, setup });
  assert.match(manual, /No terminal program was found/);
});

test("step 3 checks and says plainly whether the assistant answers", () => {
  const waiting = renderSigninModal({ signin: { step: 3, id: "antigravity" }, setup });
  assert.match(waiting, /data-action="signin-check"/);
  const ok = renderSigninModal({ signin: { step: 3, id: "antigravity", result: { ok: true, state: "ready" } }, setup });
  assert.match(ok, /Antigravity is connected/);
  const bad = renderSigninModal({ signin: { step: 3, id: "antigravity", result: { ok: false, reason: "needs sign-in: run agy" } }, setup });
  assert.match(bad, /needs sign-in: run agy/);
  assert.match(bad, /data-action="signin-check"/);
});

test("the helper to sign in prefers the one that needs it", () => {
  assert.equal(signinHelperName("antigravity", setup), "antigravity");
  assert.equal(signinHelperName("copilot", setup), "copilot");
  assert.equal(signinHelperName("ollama", setup), "");
});

test("Ollama needs no sign-in, only to be running", () => {
  const html = renderSigninModal({ signin: { step: 2, id: "ollama" }, setup });
  assert.match(html, /ollama serve/);
  assert.doesNotMatch(html, /signin-terminal/);
});
