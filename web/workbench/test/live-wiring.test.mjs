import test from "node:test";
import assert from "node:assert/strict";
import { LiveApp } from "../live/live.js";

function app({ voice = "local", hidden = false, localReady = true, post } = {}) {
  const calls = [];
  const self = Object.create(LiveApp.prototype);
  Object.assign(self, {
    calls,
    api: { post: async (path, body) => { calls.push(["post", body]); return post ? post(body) : { audio_base64: "x" }; } },
    voiceSelect: { value: voice },
    voiceChoice: { hidden },
    voice: { localReady, enabled: false },
    note: { textContent: "" },
    face: {
      persona: "vesper",
      express: (phase) => calls.push(["express", phase]),
      setCommuning: (on) => calls.push(["commune", on]),
      setMood: (mood) => calls.push(["mood", mood]),
    },
    board: { report: (source, mood) => calls.push(["report", mood]), current: () => "thinking" },
    active: { id: "run-1", seen: new Set(), project: "/p" },
    turns: [],
    sessionIdsByProject: {},
    spokenRun: "run-1",
    sayCaption() {}, render() {}, updateControls() {}, closeStream() {},
  });
  return self;
}

const google = (body) => body.engine === "google";

test("the voice here is used unless Gemini was chosen and is offered", async () => {
  for (const options of [{}, { voice: "google", hidden: true }]) {
    const self = app(options);
    await self.sayPart("hi");
    assert.deepEqual(self.calls, [["post", { text: "hi" }]]);
  }
});

test("Gemini is told which run is being spoken, so private work can be refused", async () => {
  const self = app({ voice: "google" });
  await self.sayPart("hi");
  assert.deepEqual(self.calls, [["post", { text: "hi", engine: "google", persona: "vesper", run_id: "run-1" }]]);
});

test("a refusal falls back to the voice here and says why", async () => {
  const post = (body) => {
    if (google(body)) throw new Error("private work is spoken only on this computer");
    return { audio_base64: "local" };
  };
  const self = app({ voice: "google", post });
  assert.equal((await self.sayPart("hi")).audio_base64, "local");
  assert.match(self.note.textContent, /private work/);
  await assert.rejects(app({ voice: "google", localReady: false, post }).sayPart("hi"), /private work/);
});

test("events reach the face", () => {
  const self = app();
  self.applyEvent({ id: 1, kind: "run.tool", data: { tool: "web_search" } });
  assert.deepEqual(self.calls.filter(([kind]) => kind === "express"), [["express", "wonder"]]);
  self.applyEvent({ id: 2, kind: "run.handoff", data: { tool: "delegate", state: "started" } });
  assert.deepEqual(self.calls.filter(([kind]) => kind === "commune").at(-1), ["commune", true]);
  self.applyEvent({ id: 3, kind: "run.tool", data: { tool: "fs_read", subagent: true } });
  assert.deepEqual(self.calls.filter(([kind]) => kind === "commune").at(-1), ["commune", true]);
  self.applyEvent({ id: 4, kind: "run.handoff", data: { tool: "delegate", state: "done" } });
  assert.deepEqual(self.calls.filter(([kind]) => kind === "commune").at(-1), ["commune", false]);
});

test("an event seen twice moves the face once", () => {
  const self = app();
  for (let i = 0; i < 2; i += 1) self.applyEvent({ id: 9, kind: "run.tool", data: { tool: "web_search" } });
  assert.equal(self.calls.filter(([kind]) => kind === "express").length, 1);
});

test("the last event of a run ends communing", () => {
  const self = app();
  self.applyEvent({ id: 1, kind: "run.handoff", data: { state: "started" } });
  self.applyEvent({ id: 2, kind: "run.done", data: {} });
  assert.deepEqual(self.calls.filter(([kind]) => kind === "commune").at(-1), ["commune", false]);
});

test("quick prompt chips and Hold to talk stay disabled until a project is selected", () => {
  const self = Object.create(LiveApp.prototype);
  let project = "";
  Object.assign(self, {
    projectSelect: { get value() { return project; }, disabled: false },
    prompt: { disabled: false },
    sendButton: { disabled: false, textContent: "" },
    stopButton: { disabled: false },
    talkButton: { disabled: false },
    ideaButtons: [{ disabled: false }, { disabled: false }, { disabled: false }],
    active: null,
    turns: [],
  });

  self.renderProjectState();
  assert.equal(self.prompt.disabled, true);
  assert.equal(self.sendButton.disabled, true);
  assert.equal(self.talkButton.disabled, true);
  assert.deepEqual(self.ideaButtons.map((b) => b.disabled), [true, true, true]);

  project = "/work/demo";
  self.renderProjectState();
  assert.equal(self.prompt.disabled, false);
  assert.equal(self.sendButton.disabled, false);
  assert.equal(self.talkButton.disabled, false);
  assert.deepEqual(self.ideaButtons.map((b) => b.disabled), [false, false, false]);

  project = "";
  self.updateControls();
  assert.equal(self.prompt.disabled, true);
  assert.equal(self.sendButton.disabled, true);
  assert.equal(self.talkButton.disabled, true);
  assert.deepEqual(self.ideaButtons.map((b) => b.disabled), [true, true, true]);
});
