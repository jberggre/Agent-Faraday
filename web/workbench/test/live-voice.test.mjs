import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

import { chooseLocalVoice, filterSpeechText, Voice } from "../live/voice.js";
import { captureStill } from "../live/sight.js";
import { approvalPayloadForAction, putVoiceTranscriptInDraft } from "../live/live.js";

test("speech filtering omits code, links, and secret-looking values", () => {
  const filtered = filterSpeechText(
    "I changed the page. ```js\nconst token = 'secret';\n``` Read https://example.test/a. api_key=sk-example-secret. JSON: {\"password\":\"private\"}.",
  );
  assert.match(filtered, /I changed the page/);
  assert.doesNotMatch(filtered, /const token|example\.test|api_key|sk-example-secret|private/);
});

test("speech uses only an available local voice", () => {
  const hosted = { name: "Remote", localService: false };
  const local = { name: "Local", localService: true };
  assert.equal(chooseLocalVoice([hosted, local]), local);
  assert.equal(chooseLocalVoice([hosted]), null);
  const statuses = [];
  const voice = new Voice({ synthesis: { getVoices: () => [hosted] }, onStatus: (status) => statuses.push(status) });
  assert.equal(voice.enabled, false);
  assert.equal(voice.setEnabled(true), false);
  assert.equal(voice.enabled, false);
  assert.match(statuses.at(-1), /captions will remain on screen/);
});

test("still capture stops every track after a successful frame or a draw failure", async () => {
  const makeStream = () => {
    const tracks = [{ stopped: false, stop() { this.stopped = true; } }, { stopped: false, stop() { this.stopped = true; } }];
    return { tracks, getTracks: () => tracks };
  };
  const makeVideo = () => ({
    readyState: 2,
    videoWidth: 640,
    videoHeight: 480,
    play: async () => {},
  });
  const makeCanvas = (fail = false) => ({
    width: 0,
    height: 0,
    getContext: () => ({ drawImage() { if (fail) throw new Error("frame failed"); } }),
    toBlob(callback) { callback(new Blob(["still"], { type: "image/jpeg" })); },
  });

  for (const fail of [false, true]) {
    const stream = makeStream();
    if (fail) {
      await assert.rejects(captureStill(stream, makeVideo(), makeCanvas(true)));
    } else {
      assert.equal((await captureStill(stream, makeVideo(), makeCanvas())).type, "image/jpeg");
    }
    assert.ok(stream.tracks.every((track) => track.stopped));
  }
});

test("voice transcripts only fill the draft; approval requires an explicit UI action", () => {
  const prompt = { value: "", dispatchEvent() {} };
  putVoiceTranscriptInDraft("Allow the change", prompt);
  assert.equal(prompt.value, "Allow the change");
  assert.equal(approvalPayloadForAction("voice", "approval-1"), null);
  assert.deepEqual(approvalPayloadForAction("allow", "approval-1"), { approval_id: "approval-1", body: { approved: true } });
  assert.deepEqual(approvalPayloadForAction("not-now", "approval-1"), { approval_id: "approval-1", body: { approved: false } });
});

test("the live voice implementation does not use browser speech recognition", () => {
  const source = readFileSync(new URL("../live/voice.js", import.meta.url), "utf8");
  assert.equal(source.includes(["Speech", "Recognition"].join("")), false);
});


test("live mode allow-run action sends grant_run only on explicit UI button press", () => {
  assert.deepEqual(approvalPayloadForAction("allow-run", "approval-1"), {
    approval_id: "approval-1",
    body: { approved: true, grant_run: true },
  });
  assert.equal(approvalPayloadForAction("voice", "approval-1"), null);
});
