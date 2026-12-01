import test from "node:test";
import assert from "node:assert/strict";
import { LiveApp, pendingApprovals } from "../live/live.js";

// LiveApp's own recording methods, run on a plain object that stands in for the page.
function page({ words = "hello" } = {}) {
  const said = [];
  const posts = [];
  const app = Object.create(LiveApp.prototype);
  Object.assign(app, {
    recordingRequest: 0, recordingPending: false, recording: null, voiceReady: true,
    note: {}, prompt: { value: "" },
    nodeView: { active: true, handle: (type, value) => said.push([type, value]), sync: () => {} },
    api: {
      get: async () => ({ ready: true }),
      post: async (path) => { posts.push(path); return { text: words }; },
    },
  });
  return { app, said, posts };
}

class Recorder {
  static made = [];
  constructor() { this.state = "inactive"; this.on = {}; Recorder.made.push(this); }
  addEventListener(type, run) { (this.on[type] ||= []).push(run); }
  start() { this.state = "recording"; }
  stop() {
    this.state = "inactive";
    for (const run of this.on.dataavailable || []) run({ data: new Blob(["x"]) });
    for (const run of this.on.stop || []) run();
  }
}

const settle = async () => { for (let i = 0; i < 20; i += 1) await new Promise(setImmediate); };

async function withDevices(run, { getUserMedia } = {}) {
  const before = Object.getOwnPropertyDescriptor(globalThis, "navigator");
  const recorder = globalThis.MediaRecorder;
  Recorder.made = [];
  globalThis.MediaRecorder = Recorder;
  const stream = { getTracks: () => [{ stop() {} }] };
  Object.defineProperty(globalThis, "navigator", { configurable: true, value: { mediaDevices: { getUserMedia: getUserMedia || (async () => stream) } } });
  try { await run(stream); } finally {
    if (before) Object.defineProperty(globalThis, "navigator", before); else delete globalThis.navigator;
    globalThis.MediaRecorder = recorder;
  }
}

test("letting go before the microphone opens ends the take instead of listening for ever", async () => {
  let open;
  await withDevices(async (stream) => {
    const { app, said } = page();
    const started = app.startRecording();
    await settle();
    app.stopRecording();
    open(stream);
    await started;
    await settle();
    assert.deepEqual(said, [["noSpeech", undefined]]);
  }, { getUserMedia: () => new Promise((done) => { open = done; }) });
});

test("a recording called off is never written down", async () => {
  await withDevices(async () => {
    const { app, said, posts } = page();
    await app.startRecording();
    app.stopRecording({ discard: true });
    await settle();
    assert.deepEqual([said, posts], [[], []]);
  });
});

test("words from a take called off late do not land in the next one", async () => {
  await withDevices(async () => {
    const { app, said } = page();
    let answer;
    app.api.post = () => new Promise((done) => { answer = done; });
    await app.startRecording();
    app.stopRecording();
    await settle();
    app.stopRecording({ discard: true });
    await app.startRecording();
    answer({ text: "old words" });
    await settle();
    assert.deepEqual(said, []);
    app.stopRecording({ discard: true });
  });
});

test("a finished take is heard, in node mode and out of it", async () => {
  await withDevices(async () => {
    const { app, said } = page();
    await app.startRecording();
    app.stopRecording();
    await settle();
    assert.deepEqual(said, [["transcript", "hello"]]);
    app.nodeView.active = false;
    await app.startRecording();
    app.stopRecording();
    await settle();
    assert.match(app.prompt.value, /hello/);
  });
});

test("a run that was stopped needs nobody", () => {
  const approvals = [{ status: "pending" }, { status: "approved" }, {}];
  assert.equal(pendingApprovals({ status: "awaiting_approval", approvals }), 2);
  assert.equal(pendingApprovals({ status: "running", approvals }), 2);
  for (const status of ["cancelled", "failed", "done", "succeeded", ""]) assert.equal(pendingApprovals({ status, approvals }), 0, status);
  assert.equal(pendingApprovals(undefined), 0);
});
