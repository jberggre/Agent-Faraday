import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { MoodBoard } from "../live/mood.js";
import { Voice } from "../live/voice.js";
import { approvalWarnings, appendToDraft, imageLine, MAX_RECORDING_MS } from "../live/live.js";

const live = readFileSync(new URL("../live/live.js", import.meta.url), "utf8");

test("a long step keeps its mood for as long as the run is alive", () => {
  let now = 0;
  const board = new MoodBoard(() => now);
  board.report("run:1", "working");
  for (let i = 0; i < 20; i += 1) { now += 10_000; board.touch("run:1"); }
  assert.equal(board.current(), "working");
  now += 31_000;
  assert.equal(board.current(), "idle");
});

test("a mood that ends by itself is not kept alive", () => {
  let now = 0;
  const board = new MoodBoard(() => now);
  board.report("run:1", "pleased");
  now += 3_000; board.touch("run:1"); now += 3_000;
  assert.equal(board.current(), "idle");
});

test("a picture is put in the message so a run can see it", () => {
  assert.equal(imageLine(".faraday_attachments/camera-picture.jpg"), "[Attached image: .faraday_attachments/camera-picture.jpg — inspect with fs_view_image]");
  assert.match(live, /appendToDraft\(this\.prompt, imageLine\(/);
});

test("dictation adds to the message instead of replacing it", () => {
  const field = { value: "Make it blue", dispatchEvent() {} };
  appendToDraft(field, "and bigger");
  assert.equal(field.value, "Make it blue and bigger");
  const empty = { value: "", dispatchEvent() {} };
  appendToDraft(empty, "hello");
  assert.equal(empty.value, "hello");
});

test("the microphone follows the pointer off the button and has a time limit", () => {
  assert.match(live, /setPointerCapture\(event\.pointerId\)/);
  assert.equal(MAX_RECORDING_MS, 60_000);
  assert.match(live, /MAX_RECORDING_MS\)/);
});

test("an approval says when it uses the network or has no sandbox", () => {
  assert.deepEqual(approvalWarnings({ kind: "shell", network: true, sandbox: "off" }), ["Uses the network", "No sandbox"]);
  assert.deepEqual(approvalWarnings({ kind: "write", sandbox: "off" }), []);
});

function speech() {
  const spoken = [];
  return { spoken, synthesis: { getVoices: () => [{ localService: true }], speak: (u) => spoken.push(u), cancel() {}, speaking: true } };
}

test("the mouth stops when speech fails", () => {
  const { spoken, synthesis } = speech();
  const levels = [];
  const voice = new Voice({ synthesis, Utterance: class { constructor(t) { this.text = t; } }, onLevel: (l) => levels.push(l) });
  voice.setEnabled(true);
  voice.speak("Hello there.");
  spoken[0].onstart();
  assert.ok(voice.levelTimer);
  spoken[0].onerror();
  assert.equal(voice.levelTimer, 0);
  assert.equal(levels.at(-1), 0);
});

test("voices that arrive late are still found", () => {
  let voices = [];
  const asked = [];
  const voice = new Voice({ synthesis: { getVoices: () => { asked.push(1); return voices; }, addEventListener: () => {}, cancel() {} }, Utterance: class {} });
  assert.ok(asked.length >= 1);
  voices = [{ localService: true }];
  assert.equal(voice.setEnabled(true), true);
});

test("a command held to named sites says which, as text", () => {
  assert.deepEqual(approvalWarnings({ kind: "shell", network: true, sites: ["pypi.org", "<b>x</b>"] }), ["Uses the network, only pypi.org, <b>x</b>"]);
  assert.deepEqual(approvalWarnings({ kind: "shell", network: true, sites: [] }), ["Uses the network"]);
  assert.deepEqual(approvalWarnings({ kind: "shell", sites: ["pypi.org"] }), []);
});

test("a command that borrows a key says whose and where", () => {
  const warnings = approvalWarnings({ kind: "shell", network: true, sites: ["a.com"], keys: ["your key EXAMPLE_KEY for a.com (GET)"] });
  assert.deepEqual(warnings, ["Uses the network, only a.com", "Uses your key EXAMPLE_KEY for a.com (GET)"]);
});
