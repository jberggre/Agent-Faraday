import test from "node:test";
import assert from "node:assert/strict";
import { chunkSpeech, loudness, Voice } from "../live/voice.js";

test("long replies are spoken in pieces the server accepts", () => {
  const parts = chunkSpeech("One sentence here. ".repeat(200), 500);
  assert.ok(parts.length > 1 && parts.every((p) => p.length <= 500));
  assert.deepEqual(chunkSpeech("a".repeat(1200), 500).map((p) => p.length), [500, 500, 200]);
});

test("the mouth follows the real sound", () => {
  assert.equal(loudness(new Uint8Array(64).fill(128)), 0);
  const loud = new Uint8Array(64).map((_, i) => (i % 2 ? 0 : 255));
  assert.ok(loudness(loud) > 0.9 && loudness(loud) <= 1);
});

function player() {
  const log = [];
  return { log, play: async (audio, onLevel, signal) => { log.push(audio); onLevel(0.5); if (signal.aborted) return; onLevel(0); } };
}

test("Faraday's own voice is used when it is installed, in order", async () => {
  const asked = [];
  const { log, play } = player();
  const voice = new Voice({ synthesis: null, request: async (text) => { asked.push(text); return { audio_base64: `audio:${text}` }; }, play });
  voice.setServerVoice(true);
  assert.equal(voice.setEnabled(true), true);
  await voice.speak("Hello there. All done.");
  assert.deepEqual(asked, ["Hello there. All done."]);
  assert.deepEqual(log, ["audio:Hello there. All done."]);
});

test("stop ends it at once and the rest is not asked for", async () => {
  const asked = [];
  let release;
  const voice = new Voice({
    synthesis: null,
    request: async (text) => { asked.push(text); return { audio_base64: "x" }; },
    play: (_a, _l, signal) => new Promise((done) => { release = done; signal.addEventListener("abort", done); }),
  });
  voice.setServerVoice(true);
  voice.setEnabled(true);
  const speaking = voice.speak("One sentence here. ".repeat(100));
  await new Promise((r) => setTimeout(r, 5));
  voice.stop();
  await speaking;
  assert.equal(asked.length, 1);
});

test("a new reply replaces the one being spoken", async () => {
  const { log, play } = player();
  const voice = new Voice({ synthesis: null, request: async (t) => { await new Promise((r) => setTimeout(r, 5)); return { audio_base64: t }; }, play });
  voice.setServerVoice(true);
  voice.setEnabled(true);
  const first = voice.speak("First.");
  const second = voice.speak("Second.");
  await Promise.all([first, second]);
  assert.deepEqual(log, ["Second."]);
});

test("a failure says so and leaves the captions", async () => {
  let note = "";
  const voice = new Voice({ synthesis: null, request: async () => { throw new Error("x"); }, play: async () => {}, onStatus: (m) => { note = m; } });
  voice.setServerVoice(true);
  voice.setEnabled(true);
  await voice.speak("Hi.");
  assert.match(note, /could not be played/);
});

test("secrets and code are filtered before anything is sent", async () => {
  const asked = [];
  const voice = new Voice({ synthesis: null, request: async (t) => { asked.push(t); return { audio_base64: "x" }; }, play: async () => {} });
  voice.setServerVoice(true);
  voice.setEnabled(true);
  await voice.speak("Done. ```rm -rf``` password: hunter2 ok.");
  assert.doesNotMatch(asked.join(" "), /hunter2|rm -rf/);
});
