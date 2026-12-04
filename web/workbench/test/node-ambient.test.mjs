import test from "node:test";
import assert from "node:assert/strict";

import {
  VoiceActivityMonitor,
  computeRmsFromBytes,
  isStopPhrase,
  openMicrophoneStream,
  parseWakeCommand,
  pickRecorderMimeType,
} from "../live/ambient.js";

test("parseWakeCommand extracts inline commands after Faraday wake words", () => {
  assert.deepEqual(parseWakeCommand("Hey Faraday, what is on my calendar?"), {
    triggered: true,
    wakeOnly: false,
    command: "what is on my calendar?",
    matchedWake: "hey faraday",
  });

  assert.deepEqual(parseWakeCommand("Hey, Faraday: check the build status"), {
    triggered: true,
    wakeOnly: false,
    command: "check the build status",
    matchedWake: "hey faraday",
  });

  assert.deepEqual(parseWakeCommand("Faraday!"), {
    triggered: true,
    wakeOnly: true,
    command: "",
    matchedWake: "faraday",
  });
});

test("parseWakeCommand ignores ambient chatter unless wake is optional or conversation is open", () => {
  assert.deepEqual(parseWakeCommand("just talking to someone in the room"), {
    triggered: false,
    wakeOnly: false,
    command: "",
    matchedWake: "",
  });

  assert.deepEqual(
    parseWakeCommand("and what about tomorrow?", {
      wakeRequired: true,
      activeConversation: true,
    }),
    {
      triggered: true,
      wakeOnly: false,
      command: "and what about tomorrow?",
      matchedWake: "",
    },
  );

  assert.deepEqual(
    parseWakeCommand("read my unread emails", { wakeRequired: false }),
    {
      triggered: true,
      wakeOnly: false,
      command: "read my unread emails",
      matchedWake: "",
    },
  );
});

test("isStopPhrase identifies local speech interruption phrases", () => {
  assert.equal(isStopPhrase("Stop."), true);
  assert.equal(isStopPhrase("Hey Faraday, stop!"), true);
  assert.equal(isStopPhrase("stop building and tell me later"), false);
});

test("pickRecorderMimeType picks the first supported codec", () => {
  const MockRecorder = {
    isTypeSupported(mime) {
      return mime === "audio/webm" || mime === "audio/mp4";
    },
  };
  assert.equal(pickRecorderMimeType(MockRecorder), "audio/webm");
  assert.equal(pickRecorderMimeType({}), "");
});

test("openMicrophoneStream falls back to audio:true when constraints are rejected", async () => {
  const seen = [];
  const fakeStream = { getTracks: () => [] };
  const devices = {
    async getUserMedia(constraints) {
      seen.push(constraints);
      if (typeof constraints.audio === "object") {
        const err = new Error("Unsupported constraint");
        err.name = "OverconstrainedError";
        throw err;
      }
      return fakeStream;
    },
  };

  const result = await openMicrophoneStream(devices);
  assert.equal(result, fakeStream);
  assert.equal(seen.length, 2);
  assert.deepEqual(seen[0], {
    audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
    video: false,
  });
  assert.deepEqual(seen[1], { audio: true, video: false });
});

test("computeRmsFromBytes returns zero for silence and ~0.5 for half-scale square wave", () => {
  const quiet = new Uint8Array(64).fill(128);
  assert.equal(computeRmsFromBytes(quiet), 0);

  const loud = new Uint8Array(64);
  for (let i = 0; i < loud.length; i += 1) {
    loud[i] = i % 2 === 0 ? 192 : 64;
  }
  const rms = computeRmsFromBytes(loud);
  assert.ok(rms > 0.45 && rms < 0.55);
});

function createMonitorHarness() {
  let currentTime = 1000;
  let currentLevelByte = 128;
  let intervalFn = null;
  let trackStopped = 0;
  let closedContext = false;

  class FakeRecorder {
    constructor(stream, opts = {}) {
      this.stream = stream;
      this.mimeType = opts.mimeType || "audio/webm";
      this.state = "inactive";
      this.listeners = new Map();
    }
    static isTypeSupported(mime) {
      return mime === "audio/webm";
    }
    addEventListener(type, fn) {
      if (!this.listeners.has(type)) {
        this.listeners.set(type, []);
      }
      this.listeners.get(type).push(fn);
    }
    emit(type, payload) {
      for (const fn of this.listeners.get(type) || []) {
        fn(payload);
      }
    }
    start() {
      this.state = "recording";
    }
    stop() {
      this.state = "inactive";
      this.emit("dataavailable", { data: new Blob(["voice-bytes"], { type: this.mimeType }) });
      this.emit("stop");
    }
  }

  class FakeContext {
    constructor() {
      this.state = "suspended";
    }
    async resume() {
      this.state = "running";
    }
    createMediaStreamSource() {
      return { connect() {}, disconnect() {} };
    }
    createAnalyser() {
      return {
        fftSize: 512,
        frequencyBinCount: 64,
        getByteTimeDomainData(buf) {
          for (let i = 0; i < buf.length; i += 1) {
            buf[i] = i % 2 === 0 ? currentLevelByte : 256 - currentLevelByte;
          }
        },
      };
    }
    async close() {
      closedContext = true;
    }
  }

  const events = [];
  const monitor = new VoiceActivityMonitor({
    mediaDevices: {
      async getUserMedia() {
        return { getTracks: () => [{ stop: () => { trackStopped += 1; } }] };
      },
    },
    AudioContext: FakeContext,
    MediaRecorder: FakeRecorder,
    threshold: 0.04,
    silenceMs: 300,
    minSpeechMs: 120,
    pollMs: 60,
    now: () => currentTime,
    setInterval: (fn) => {
      intervalFn = fn;
      return 1;
    },
    clearInterval: () => {
      intervalFn = null;
    },
    onSpeechStart: () => events.push({ type: "start" }),
    onSpeechEnd: (blob) => events.push({ type: "end", size: blob.size, mime: blob.type }),
    onSpeechDiscard: () => events.push({ type: "discard" }),
  });

  return {
    monitor,
    events,
    step(byteValue, deltaMs = 60) {
      currentLevelByte = byteValue;
      currentTime += deltaMs;
      intervalFn?.();
    },
    stats() {
      return { trackStopped, closedContext };
    },
  };
}

test("VoiceActivityMonitor emits an audio blob after real speech followed by silence", async () => {
  const h = createMonitorHarness();
  const started = await h.monitor.start();
  assert.deepEqual(started, { ok: true });

  h.step(128, 60);
  h.step(129, 60);
  assert.equal(h.events.length, 0);

  h.step(160, 60);
  h.step(160, 60);
  h.step(160, 60);
  assert.deepEqual(h.events[0], { type: "start" });

  for (let i = 0; i < 6; i += 1) {
    h.step(128, 60);
  }
  assert.equal(h.events.some((e) => e.type === "end" && e.size > 0), true);

  await h.monitor.stop();
  assert.deepEqual(h.stats(), { trackStopped: 1, closedContext: true });
});

test("VoiceActivityMonitor discards short clicks and pauses cleanly during TTS echo guard", async () => {
  const h = createMonitorHarness();
  await h.monitor.start();

  h.step(165, 60);
  for (let i = 0; i < 6; i += 1) {
    h.step(128, 60);
  }
  assert.equal(h.events.filter((e) => e.type === "end").length, 0);
  assert.equal(h.events.filter((e) => e.type === "discard").length, 1);

  h.step(165, 60);
  h.monitor.setPaused(true);
  h.step(165, 60);
  assert.equal(h.events.filter((e) => e.type === "end").length, 0);
  assert.equal(h.events.filter((e) => e.type === "discard").length, 2);

  await h.monitor.stop();
});

import { takeReadySpeech, Voice } from "../live/voice.js";
import { NodeView } from "../live/node.js";

test("takeReadySpeech holds partial tokens and emits completed sentences", () => {
  const step1 = takeReadySpeech("Hello there", 0, { flush: false });
  assert.deepEqual(step1, { text: "", nextOffset: 0 });

  const step2 = takeReadySpeech("Hello there, all tests passed cleanly. Next I will check", 0, { flush: false });
  assert.equal(step2.text, "Hello there, all tests passed cleanly.");
  assert.equal(step2.nextOffset > 0, true);

  const step3 = takeReadySpeech("Hello there, all tests passed cleanly. Next I will check the logs.", step2.nextOffset, { flush: true });
  assert.equal(step3.text, "Next I will check the logs.");
});

test("Voice.enqueue drains chunks sequentially and emits onSpeakingChange transitions", async () => {
  const spokenCalls = [];
  const speakingStates = [];
  const voice = new Voice({
    synthesis: null,
    Utterance: null,
    onSpeakingChange: (flag) => speakingStates.push(flag),
    request: async (part) => {
      spokenCalls.push(part);
      return { audio_base64: "AQID" };
    },
    play: async () => {},
  });
  voice.setServerVoice(true);
  voice.setEnabled(true);

  assert.equal(voice.enqueue("First sentence."), true);
  assert.equal(voice.enqueue("Second sentence."), true);
  await new Promise((r) => setTimeout(r, 25));

  assert.deepEqual(spokenCalls, ["First sentence.", "Second sentence."]);
  assert.deepEqual(speakingStates, [true, false]);
});

function createFakeDoc({ html = false } = {}) {
  const bySelector = new Map();
  function makeEl(tag, id = "", selector = "") {
    const listeners = new Map();
    const attrs = new Map();
    const classes = new Set();
    const el = {
      tagName: tag.toUpperCase(),
      tag,
      id,
      hidden: false,
      disabled: false,
      value: "",
      src: "",
      textContent: "",
      style: {},
      ...(html ? { innerHTML: "" } : {}),
      children: [],
      classList: {
        add: (c) => classes.add(c),
        remove: (c) => classes.delete(c),
        contains: (c) => classes.has(c),
      },
      setAttribute: (k, v) => attrs.set(k, String(v)),
      getAttribute: (k) => attrs.get(k) ?? null,
      removeAttribute: (k) => {
        attrs.delete(k);
        if (k === "src") el.src = "";
      },
      replaceChildren: (...items) => {
        el.children = items;
      },
      append: (...items) => {
        el.children.push(...items);
      },
      addEventListener: (type, fn) => {
        if (!listeners.has(type)) listeners.set(type, []);
        listeners.get(type).push(fn);
      },
      removeEventListener: (type, fn) => {
        const list = listeners.get(type) || [];
        listeners.set(type, list.filter((item) => item !== fn));
      },
      dispatchEvent: (event) => {
        for (const fn of listeners.get(event.type) || []) fn(event);
      },
      click: () => el.dispatchEvent({ type: "click" }),
      focus: () => {},
    };
    if (id) bySelector.set(`#${id}`, el);
    if (selector) bySelector.set(selector, el);
    return el;
  }

  for (const [id, tag] of [
    ["node-view", "section"],
    ["node-talk", "button"],
    ["node-stop", "button"],
    ["node-hush", "button"],
    ["node-send", "button"],
    ["node-again", "button"],
    ["node-leave", "button"],
    ["node-waiting", "button"],
    ["node-clock", "time"],
    ["node-project-pill", "button"],
    ["node-voice", "button"],
    ["node-test-voice", "button"],
    ["node-handsfree", "button"],
    ["node-look", "button"],
    ["node-brief", "button"],
    ["node-history", "section"],
    ["node-clear-history", "button"],
    ["node-history-list", "div"],
    ["node-meter", "div"],
    ["node-meter-fill", "div"],
    ["node-day-card", "section"],
    ["node-day-body", "div"],
    ["node-day-close", "button"],
    ["node-picture-card", "section"],
    ["node-picture", "img"],
    ["node-picture-ask", "button"],
    ["node-picture-attach", "button"],
    ["node-picture-discard", "button"],
    ["node-caption", "p"],
    ["node-heard", "p"],
    ["node-reply", "section"],
    ["node-text", "textarea"],
    ["node-projects", "div"],
    ["node-approvals-close", "button"],
  ]) {
    makeEl(tag, id);
  }
  const middle = makeEl("div", "", ".node-middle");
  middle.scrollTop = 0;
  middle.scrollHeight = 400;
  middle.clientHeight = 400;

  const body = makeEl("body", "");
  const docListeners = new Map();
  return {
    body,
    bySelector,
    querySelector: (sel) => bySelector.get(sel) || null,
    createElement: (tag) => makeEl(tag, ""),
    addEventListener: (type, fn) => {
      if (!docListeners.has(type)) docListeners.set(type, []);
      docListeners.get(type).push(fn);
    },
    removeEventListener: (type, fn) => {
      docListeners.set(type, (docListeners.get(type) || []).filter((i) => i !== fn));
    },
  };
}

test("NodeView hands-free ambient mode handles wake words, follow-up turns, echo guard, vision, and stop", async () => {
  const doc = createFakeDoc();
  let currentClock = 1_764_780_000_000;
  let currentProject = "/tmp/demo";
  let voiceOn = false;
  let speaking = false;
  let ambientPaused = null;
  let ambientCallbacks = null;
  let transcriptReply = "";
  const submitted = [];
  const attached = [];
  let stoppedSpeak = 0;

  const node = new NodeView({
    document: doc,
    clock: () => currentClock,
    storage: null,
    location: { search: "" },
    navigator: {},
    setTimer: () => 1,
    clearTimer: () => {},
    createAmbient: (opts) => {
      ambientCallbacks = opts;
      return {
        start: async () => ({ ok: true }),
        stop: async () => {},
        setPaused: (flag) => {
          ambientPaused = flag;
        },
      };
    },
    live: {
      microphone: true,
      projects: () => [
        { name: "Demo", path: "/tmp/demo" },
        { name: "Site", path: "/tmp/site" },
      ],
      selectedProject: () => currentProject,
      chooseProject: (p) => {
        currentProject = p;
      },
      voiceEnabled: () => voiceOn,
      setVoiceEnabled: (flag) => {
        voiceOn = Boolean(flag);
        return voiceOn;
      },
      autoEnableVoice: () => {
        voiceOn = true;
        return true;
      },
      isSpeaking: () => speaking,
      stopSpeaking: () => {
        stoppedSpeak += 1;
        speaking = false;
        node.onSpeakingChange(false);
      },
      transcribeAudio: async () => ({ ok: true, text: transcriptReply }),
      submit: async (text) => {
        submitted.push(text);
        node.handle("runEnded");
      },
      stopRun: () => {},
      attachPicture: async (promptText) => {
        attached.push(promptText);
        return true;
      },
      dayAvailable: () => true,
      showDay: async () => {
        node.setDaySummary([{ title: "Today", lines: ["Standalone standup at 10am"] }]);
        return { ok: true };
      },
    },
  });

  node.enter();
  assert.ok(doc.querySelector("#node-clock").textContent.length > 0);
  assert.equal(doc.querySelector("#node-voice").getAttribute("aria-pressed"), "true");

  // Project pill toggles switcher open cleanly
  doc.querySelector("#node-project-pill").click();
  assert.equal(doc.querySelector("#node-projects").hidden, false);
  assert.equal(doc.querySelector("#node-projects").children.length, 2);
  doc.querySelector("#node-projects").children[1].click();
  assert.equal(currentProject, "/tmp/site");
  assert.equal(doc.querySelector("#node-projects").hidden, true);

  // Toggle hands-free on
  await node.toggleHandsFree();
  assert.equal(node.handsFree, true);
  assert.equal(doc.querySelector("#node-handsfree").getAttribute("aria-pressed"), "true");

  // Ambient chatter without wake word is ignored
  transcriptReply = "just talking about lunch";
  await node.handleAmbientAudio(new Blob(["abc"], { type: "audio/webm" }));
  assert.deepEqual(submitted, []);

  // Wake phrase + command submits automatically
  transcriptReply = "Hey Faraday, summarize the latest changes";
  await node.handleAmbientAudio(new Blob(["abc"], { type: "audio/webm" }));
  assert.deepEqual(submitted, ["summarize the latest changes"]);

  // Speaking pauses ambient listener, finishing opens 15s follow-up conversation window
  speaking = true;
  node.onSpeakingChange(true);
  assert.equal(ambientPaused, true);
  assert.equal(doc.querySelector("#node-hush").hidden, false);
  doc.querySelector("#node-hush").click();
  assert.equal(stoppedSpeak, 1);
  assert.equal(ambientPaused, false);

  // Within follow-up window, user does not have to repeat wake word
  currentClock += 5_000;
  transcriptReply = "and run the tests next";
  await node.handleAmbientAudio(new Blob(["abc"], { type: "audio/webm" }));
  assert.deepEqual(submitted, ["summarize the latest changes", "and run the tests next"]);

  // After window expires, wake word is required again
  currentClock += 20_000;
  transcriptReply = "ignore background speech again";
  await node.handleAmbientAudio(new Blob(["abc"], { type: "audio/webm" }));
  assert.equal(submitted.length, 2);

  // Vision preview card inside Node Mode
  node.setPicture({ url: "blob:preview-1" });
  assert.equal(doc.querySelector("#node-picture-card").hidden, false);
  await node.onPictureAction("Look at this photo and tell me what you see.");
  assert.deepEqual(attached, ["Look at this photo and tell me what you see."]);

  // Day brief button populates Node brief card
  await doc.querySelector("#node-brief").click();
  await new Promise((r) => setTimeout(r, 10));
  assert.equal(doc.querySelector("#node-day-card").hidden, false);

  node.destroy();
  assert.equal(Boolean(ambientCallbacks), true);
});

test("NodeView renders settled Markdown replies, preserves scroll position, tracks turn history, scales meter, and tests audio", async () => {
  const doc = createFakeDoc({ html: true });
  let voiceOn = false;
  let speakReturn = true;
  const spoken = [];

  const node = new NodeView({
    document: doc,
    clock: () => 1_764_780_000_000,
    storage: null,
    location: { search: "" },
    navigator: {},
    setTimer: () => 1,
    clearTimer: () => {},
    live: {
      microphone: true,
      projects: () => [{ name: "Demo", path: "/tmp/demo" }],
      selectedProject: () => "/tmp/demo",
      chooseProject: () => {},
      voiceAvailable: () => true,
      voiceEnabled: () => voiceOn,
      setVoiceEnabled: (flag) => {
        voiceOn = Boolean(flag);
        return voiceOn;
      },
      autoEnableVoice: () => {
        voiceOn = true;
        return true;
      },
      isSpeaking: () => false,
      stopSpeaking: () => {},
      speakText: (phrase) => {
        spoken.push(phrase);
        return speakReturn;
      },
      submit: async () => {
        node.handle("runEnded");
      },
      stopRun: () => {},
      dayAvailable: () => false,
    },
  });

  node.enter();

  const testBtn = doc.querySelector("#node-test-voice");
  assert.equal(testBtn.hidden, false);
  testBtn.click();
  assert.equal(voiceOn, true);
  assert.equal(spoken.length, 1);
  assert.match(spoken[0], /Faraday audio check/i);
  assert.equal(doc.querySelector("#node-caption").textContent, "Playing audio check.");

  speakReturn = false;
  testBtn.click();
  assert.equal(
    doc.querySelector("#node-caption").textContent,
    "No spoken voice is available on this device; captions remain on screen.",
  );

  // Mic level meter visibility and clamped transform scale
  node.setMeterLevel(0.25);
  assert.equal(doc.querySelector("#node-meter").hidden, false);
  assert.equal(doc.querySelector("#node-meter-fill").style.transform, "scaleX(0.600)");
  node.setMeterLevel(0);
  assert.equal(doc.querySelector("#node-meter").hidden, true);

  // Streaming uses plain text; settled reply renders Markdown safely
  const middle = doc.querySelector(".node-middle");
  middle.scrollHeight = 1000;
  middle.clientHeight = 400;
  middle.scrollTop = 595;

  node.setReply("**streaming** `partial`", { finished: false, prompt: "first check <script>" });
  assert.equal(doc.querySelector("#node-reply").textContent, "**streaming** `partial`");
  assert.equal(middle.scrollTop, 1000);

  // User scrolls up: reply updates must not yank scroll position back down
  middle.scrollTop = 120;
  node.setReply("**done** `ok`", { finished: true, prompt: "first check <script>" });
  assert.ok(doc.querySelector("#node-reply").innerHTML.includes("<strong>done</strong>"));
  assert.ok(doc.querySelector("#node-reply").innerHTML.includes("<code>ok</code>"));
  assert.equal(middle.scrollTop, 120);

  // Submitting next turn archives previous turn into #node-history with escaped prompt HTML
  await node.submitText("second turn", { fromText: true });
  assert.equal(doc.querySelector("#node-history").hidden, false);
  const historyHtml = doc.querySelector("#node-history-list").innerHTML;
  assert.ok(historyHtml.includes("first check &lt;script&gt;"));
  assert.ok(historyHtml.includes("<strong>done</strong>"));

  // Clear button empties history and hides panel
  doc.querySelector("#node-clear-history").click();
  assert.deepEqual(node.history, []);
  assert.equal(doc.querySelector("#node-history").hidden, true);
  assert.equal(doc.querySelector("#node-history-list").innerHTML, "");

  node.destroy();
});
