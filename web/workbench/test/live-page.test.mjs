import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

test("live page source contains no remote dependencies", () => {
  const html = readFileSync(new URL("../live.html", import.meta.url), "utf8");
  const css = readFileSync(new URL("../live.css", import.meta.url), "utf8");
  const sources = [
    html,
    css,
    readFileSync(new URL("../live/live.js", import.meta.url), "utf8"),
    readFileSync(new URL("../live/nebula-face.js", import.meta.url), "utf8"),
    readFileSync(new URL("../live/mood.js", import.meta.url), "utf8"),
    readFileSync(new URL("../live/voice.js", import.meta.url), "utf8"),
    readFileSync(new URL("../live/sight.js", import.meta.url), "utf8"),
  ].join("\n");
  assert.doesNotMatch(sources, /https?:\/\//i);
  assert.match(html, /\/faraday\/assets\/live\.css/);
  assert.match(html, /\/faraday\/assets\/live\/live\.js/);
  const shell = readFileSync(new URL("../app-shell.js", import.meta.url), "utf8");
  assert.match(shell, /href="\/faraday\/live\.html"/);
});

test("the face's box has its own height, so a long page cannot stretch it", () => {
  const css = readFileSync(new URL("../live.css", import.meta.url), "utf8");
  assert.match(css, /#live-face \{[^}]*position: absolute/);
  assert.equal([...css.matchAll(/\.live-face-wrap \{[^}]*\bheight: clamp\(/g)].length, 2);
});

test("settings live in the options menu, and what a run needs does not", () => {
  const html = readFileSync(new URL("../live.html", import.meta.url), "utf8");
  const menu = html.slice(html.indexOf("<details"), html.indexOf("</details>"));
  for (const id of ["persona", "palette", "colours", "voice", "speak", "camera", "screen"]) {
    assert.equal(html.split(`id="live-${id}"`).length, 2, id);
    assert.ok(menu.includes(`id="live-${id}"`), id);
  }
  for (const id of ["project", "prompt", "send", "stop", "talk", "approvals", "device-indicator"]) {
    assert.ok(html.includes(`id="live-${id}"`) && !menu.includes(`id="live-${id}"`), id);
  }
});

test("Space on a control works that control and never starts the microphone", () => {
  const source = readFileSync(new URL("../live/live.js", import.meta.url), "utf8");
  const from = source.indexOf('event.code !== "Space"');
  const guard = source.slice(from, source.indexOf("startRecording()", from));
  for (const control of ["button", "summary", "select", "a"]) assert.match(guard, new RegExp(`closest\\("[^"]*\\b${control}\\b`));
});

test("quick prompt chips, prompt, send, and hold-to-talk start disabled until a project is chosen", () => {
  const html = readFileSync(new URL("../live.html", import.meta.url), "utf8");
  assert.match(html, /<textarea id="live-prompt"[^>]*\bdisabled\b/);
  assert.match(html, /<button type="submit" id="live-send"[^>]*\bdisabled\b/);
  assert.match(html, /<button type="button" id="live-talk"[^>]*\bdisabled\b/);
  const ideas = [...html.matchAll(/<button\b[^>]*data-live-idea="[^"]*"[^>]*>/g)];
  assert.equal(ideas.length, 3);
  for (const [tag] of ideas) {
    assert.match(tag, /\bdisabled\b/);
  }
});
