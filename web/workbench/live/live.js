import { WorkbenchApi } from "../api.js";
import { applyCustomTheme } from "../components/theme-builder.js";
import { approvalWarnings, applyRunEvent, buildRunRequest, mergeRunApprovals, pickActiveRun, turnFromRun } from "../app-chat.js";
import { isActiveRunStatus } from "../state.js";
import { openMicrophoneStream, pickRecorderMimeType } from "./ambient.js";
import { daySections, spokenDay } from "./day.js";
import { OutboxView } from "../views/outbox.js";
import { ImproveView } from "../views/improve.js";
import { NebulaFace } from "./nebula-face.js";
import { NodeView } from "./node.js";
import { caption, expressionForEvent, isDelegating, MoodBoard, moodForEvent } from "./mood.js";
import { Sight } from "./sight.js";
import { takeReadySpeech, Voice } from "./voice.js";

const BUILD_EVENT_KINDS = [
  "run.started",
  "run.model_fallback",
  "run.delta",
  "run.tool",
  "run.approval",
  "run.steer",
  "run.done",
  "run.failed",
  "run.cancelled",
];
export const MAX_RECORDING_MS = 60_000;
const TERMINAL_KINDS = new Set(["run.done", "run.failed", "run.cancelled"]);

export function approvalPayloadForAction(action, approvalId) {
  if (!approvalId) return null;
  if (action === "allow") return { approval_id: approvalId, body: { approved: true } };
  if (action === "allow-run") return { approval_id: approvalId, body: { approved: true, grant_run: true } };
  if (action === "not-now") return { approval_id: approvalId, body: { approved: false } };
  return null;
}

function pendingQuestion(turn) {
  return (Array.isArray(turn?.approvals) ? turn.approvals : [])
    .find((approval) => approval?.kind === "question" && String(approval.status || "pending") === "pending") || null;
}

function approvalSummary(approval) {
  const tool = String(approval?.tool || "");
  const kind = String(approval?.kind || "");
  const target = String(approval?.target || "");
  if (kind === "screen") return target ? `Faraday wants one screen action: ${target}` : "Faraday wants one screen action";
  if (["fs_write", "fs_patch", "fs_edit", "fs_multi_edit"].includes(tool) || kind === "write") {
    return target ? `Faraday wants to change ${target}` : "Faraday wants to change a file";
  }
  if (kind === "gpu") return "Today's computer time is used up. Add more time so Faraday can keep going?";
  if (kind === "network") return "Faraday wants to use the internet";
  if (kind === "delegate") return "Faraday wants to send part of this to another AI helper";
  if (["shell_run", "proc_start", "test_run"].includes(tool) || kind === "shell") return "Faraday wants to run a command";
  return target ? `Faraday wants to use ${target}` : "Faraday wants your permission";
}

/** What the owner must know before allowing this, in the App's order. */
export { approvalWarnings };

export function imageLine(path) {
  return `[Attached image: ${path} — inspect with fs_view_image]`;
}

export function appendToDraft(field, text, joiner = " ") {
  if (!field || !String(text || "")) return;
  const before = String(field.value || "").trimEnd();
  putVoiceTranscriptInDraft(before ? `${before}${joiner}${text}` : text, field);
}

export function putVoiceTranscriptInDraft(text, field) {
  if (!field) return;
  field.value = String(text || "");
  const InputEventCtor = globalThis.Event;
  if (InputEventCtor) field.dispatchEvent?.(new InputEventCtor("input", { bubbles: true }));
}

function element(tag, className = "", text = "") {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text) node.textContent = text;
  return node;
}

function toBase64(blob) {
  return blob.arrayBuffer().then((buffer) => {
    let binary = "";
    for (const byte of new Uint8Array(buffer)) binary += String.fromCharCode(byte);
    return btoa(binary);
  });
}

function isEditable(node) {
  return node instanceof Element && Boolean(node.closest("input, textarea, select, [contenteditable=true]"));
}

const REST_MS = 5 * 60_000;

/** How many approvals still need the person; none once the run is over. */
export function pendingApprovals(turn) {
  if (!isActiveRunStatus(turn?.status)) return 0;
  const approvals = Array.isArray(turn.approvals) ? turn.approvals : [];
  return approvals.filter((approval) => String(approval?.status || "pending") === "pending").length;
}

export class LiveApp {
  constructor({ document: doc = globalThis.document, api = new WorkbenchApi() } = {}) {
    this.document = doc;
    this.api = api;
    this.captionNode = doc.querySelector("#live-caption");
    this.projectSelect = doc.querySelector("#live-project");
    this.promptForm = doc.querySelector("#live-prompt-form");
    this.prompt = doc.querySelector("#live-prompt");
    this.sendButton = doc.querySelector("#live-send");
    this.stopButton = doc.querySelector("#live-stop");
    this.speakButton = doc.querySelector("#live-speak");
    this.talkButton = doc.querySelector("#live-talk");
    this.ideaButtons = Array.from(doc.querySelectorAll("[data-live-idea]") || []);
    this.nodeButton = doc.querySelector("#live-node");
    this.nodeApprovalsClose = doc.querySelector("#node-approvals-close");
    this.lastSubmit = null;
    this.note = doc.querySelector("#live-device-note");
    this.replyNode = doc.querySelector("#live-reply");
    this.approvalsNode = doc.querySelector("#live-approvals");
    this.confirmation = doc.querySelector("#live-confirmation");
    this.picture = doc.querySelector("#live-picture");
    this.voiceChoice = doc.querySelector("#live-voice-choice");
    this.voiceSelect = doc.querySelector("#live-voice");
    this.lastActivity = Date.now();
    this.spokenRun = "";
    this.speakHere = false;
    this.voiceTouched = false;
    this.announcedApprovalFor = "";
    this.options = doc.querySelector("#live-options");
    this.dayButton = doc.querySelector("#live-day");
    this.dayCard = doc.querySelector("#live-day-card");
    const outboxRoot = doc.querySelector("#live-outbox-card");
    this.outbox = outboxRoot
      ? new OutboxView({
        document: doc,
        root: outboxRoot,
        api,
        onError: (message) => { this.note.textContent = message; },
      })
      : null;
    this.outboxTimer = this.outbox
      ? globalThis.setInterval(() => void this.outbox.load(), 10000)
      : null;
    const improveRoot = doc.querySelector("#live-improve-card");
    this.improve = improveRoot
      ? new ImproveView({
        document: doc,
        root: improveRoot,
        api,
        onError: (message) => { this.note.textContent = message; },
      })
      : null;
    this.improveTimer = this.improve
      ? globalThis.setInterval(() => void this.improve.load(), 10000)
      : null;
    this.board = new MoodBoard();
    this.face = new NebulaFace(doc.querySelector("#live-face"));
    this.faceSelect = doc.querySelector("#live-persona");
    this.faceSelect.value = this.face.persona;
    this.faceSelect.addEventListener("change", () => this.face.setPersona(this.faceSelect.value));
    this.bindColours();
    this.voice = new Voice({
      request: (text) => this.sayPart(text),
      onLevel: (level) => {
        this.face.setSpeechLevel(level);
        this.nodeView?.setMeterLevel?.(level);
        if (level > 0) this.board.report("voice", "speaking");
        else this.board.report("voice", "idle");
      },
      onStatus: (message) => { this.note.textContent = message; },
      onSpeakingChange: (speaking) => this.nodeView?.onSpeakingChange?.(speaking),
    });
    this.sight = new Sight({
      api,
      indicator: doc.querySelector("#live-device-indicator"),
      note: this.note,
      onPicture: (picture) => this.showPicture(picture),
    });
    this.projects = [];
    this.sessionIdsByProject = Object.create(null);
    this.turns = [];
    this.active = null;
    this.pictureData = null;
    this.pendingNodeAttachment = "";
    this.reconnectDelay = 750;
    this.recordingRequest = 0;
    this.nodeView = doc.querySelector("#node-view")
      ? new NodeView({
        document: doc,
        live: this.buildNodeAdapter(),
      })
      : null;
    if (globalThis.navigator?.onLine === false) this.nodeView?.handle("offline");
    this.moodTimer = globalThis.setInterval(() => {
      if (this.active) this.board.touch(`run:${this.active.id}`);
      if (this.active) this.wake();
      this.board.report("rest", Date.now() - this.lastActivity > REST_MS ? "sleeping" : "idle");
      this.face.setMood(this.board.current());
    }, 250);
    this.bind();
    this.renderProjectState();
    void this.outbox?.load();
    void this.improve?.load();
    void this.loadProjects();
    void this.loadVoiceStatus();
    void this.loadDayStatus();
    const wantsNode = new URLSearchParams(globalThis.location?.search || "").get("node") === "1";
    if (wantsNode && this.nodeView) this.nodeView.enter();
  }

  wake() {
    this.lastActivity = Date.now();
  }

  setVoiceEnabled(enabled, { manual = true } = {}) {
    if (manual) this.voiceTouched = true;
    const active = this.voice.setEnabled(enabled);
    if (this.speakButton) {
      this.speakButton.setAttribute("aria-pressed", String(active));
      this.speakButton.textContent = active ? "Turn speech off" : "Turn speech on";
    }
    this.nodeView?.sync?.();
    return active;
  }

  buildNodeAdapter() {
    const app = this;
    return {
      get microphone() {
        return app.voiceReady === true && Boolean(globalThis.navigator?.mediaDevices?.getUserMedia);
      },
      startRecording: () => app.startRecording(),
      stopRecording: (options) => app.stopRecording(options),
      submit: (text) => app.submitFromNode(text),
      stopRun: () => app.stopRun(),
      projects: () => app.projects,
      selectedProject: () => app.selectedProject(),
      chooseProject: (path) => {
        app.projectSelect.value = String(path || "");
        const EventCtor = globalThis.Event;
        if (EventCtor) app.projectSelect.dispatchEvent?.(new EventCtor("change"));
      },
      openApprovals: () => app.openNodeApprovals(),
      setRate: (fps) => app.face.setRate(fps),
      voiceEnabled: () => app.voice.enabled,
      voiceAvailable: () => Boolean(app.voice.serverVoice || app.voice.localReady || app.voice.synthesis),
      setVoiceEnabled: (enabled, options) => app.setVoiceEnabled(enabled, options),
      autoEnableVoice: () => {
        if (!app.voiceTouched && !app.voice.enabled && (app.voice.serverVoice || app.voice.localReady)) {
          return app.setVoiceEnabled(true, { manual: false });
        }
        return app.voice.enabled;
      },
      stopSpeaking: () => app.voice.stop(),
      isSpeaking: () => app.voice.isSpeaking(),
      speakText: (text) => (app.voice.enabled ? app.voice.speak(text) : false),
      setFaceSpeechLevel: (level) => app.face.setSpeechLevel(level),
      transcribeAudio: (blob) => app.transcribeBlob(blob),
      takePicture: (source = "camera") => app.takePicture(source),
      attachPicture: (promptText) => app.attachPicture({ submitTextPrompt: promptText }),
      discardPicture: () => app.discardPicture(),
      showDay: () => app.showDay(),
      dayAvailable: () => !app.dayButton?.hidden,
    };
  }

  openNodeApprovals() {
    this.document.body?.classList?.add("node-approvals-open");
    if (this.nodeApprovalsClose) this.nodeApprovalsClose.hidden = false;
    this.approvalsNode.querySelector("button, input")?.focus();
  }

  closeNodeApprovals() {
    this.document.body?.classList?.remove("node-approvals-open");
    if (this.nodeApprovalsClose) this.nodeApprovalsClose.hidden = true;
  }

  async submitForm() {
    if (this.active) return this.sendNote();
    return this.startRun();
  }

  async submitFromNode(text) {
    const clean = String(text || "").trim();
    const attachment = String(this.pendingNodeAttachment || "").trim();
    this.pendingNodeAttachment = "";
    this.prompt.value = attachment && clean ? `${attachment}\n${clean}` : clean || attachment;
    this.lastSubmit = null;
    const EventCtor = globalThis.Event;
    if (EventCtor && this.promptForm?.dispatchEvent) {
      this.promptForm.dispatchEvent(new EventCtor("submit", { cancelable: true }));
    } else {
      this.lastSubmit = this.submitForm();
    }
    if (this.lastSubmit) await this.lastSubmit;
  }

  bindColours() {
    const palette = this.document.querySelector("#live-palette");
    const panel = this.document.querySelector("#live-colours");
    const inputs = ["primary", "secondary", "core"].map((name) => [name, this.document.querySelector(`#live-colour-${name}`)]);
    const show = () => {
      palette.value = this.face.palette;
      panel.hidden = this.face.palette !== "custom";
      for (const [name, input] of inputs) input.value = this.face.custom[name].toLowerCase();
    };
    palette.addEventListener("change", () => {
      this.face.setPalette(palette.value);
      show();
    });
    for (const [name, input] of inputs) {
      input.addEventListener("input", () => this.face.setPalette("custom", { [name]: input.value }));
    }
    show();
  }

  /** One piece of speech. Gemini is used only when chosen, and never replaces the voice here for good. */
  async sayPart(text) {
    if (!this.speakHere && this.voiceSelect.value === "google" && !this.voiceChoice.hidden) {
      try {
        return await this.api.post("/voice/speak", { text, engine: "google", persona: this.face.persona, run_id: this.spokenRun });
      } catch (error) {
        this.note.textContent = `${error?.message || "Gemini could not speak"}. Using the voice on this computer.`;
        if (!this.voice.localReady) throw error;
      }
    }
    return this.api.post("/voice/speak", { text });
  }

  sayCaption(text) {
    this.captionNode.textContent = String(text);
  }

  bind() {
    this.promptForm.addEventListener("submit", (event) => {
      event.preventDefault();
      this.lastSubmit = this.submitForm();
      void this.lastSubmit.catch(() => {});
    });
    this.nodeButton?.addEventListener("click", () => {
      this.options.open = false;
      this.nodeView?.enter();
    });
    this.nodeApprovalsClose?.addEventListener("click", () => this.closeNodeApprovals());
    this.projectSelect.addEventListener("change", () => {
      this.turns = [];
      this.render();
      this.renderProjectState();
      void this.reattachProjectRun(this.selectedProject());
    });
    this.document.addEventListener("pointerdown", () => this.wake());
    this.document.addEventListener("keydown", () => this.wake());
    for (const idea of this.ideaButtons) {
      idea.addEventListener("click", () => {
        if (!this.selectedProject()) return;
        if (!this.prompt.value.trim()) this.prompt.value = idea.dataset.liveIdea;
        this.prompt.focus();
      });
    }
    this.dayButton.addEventListener("click", () => void this.showDay());
    this.document.addEventListener("pointerdown", (event) => {
      if (this.options.open && !this.options.contains(event.target)) this.options.open = false;
    });
    this.options.addEventListener("keydown", (event) => {
      if (event.key === "Escape" && this.options.open) {
        this.options.open = false;
        this.options.querySelector("summary").focus();
      }
    });
    this.stopButton.addEventListener("click", () => void this.stopRun());
    this.speakButton.addEventListener("click", () => {
      this.setVoiceEnabled(!this.voice.enabled, { manual: true });
    });
    const startTalking = (event) => {
      if (!this.selectedProject() || this.talkButton.disabled) return;
      if (event.type === "pointerdown") {
        event.preventDefault();
        // Releasing anywhere must stop the microphone, not only over the button.
        this.talkButton.setPointerCapture(event.pointerId);
      }
      void this.startRecording();
    };
    const stopTalking = () => this.stopRecording();
    this.talkButton.addEventListener("pointerdown", startTalking);
    this.talkButton.addEventListener("pointerup", stopTalking);
    this.talkButton.addEventListener("pointercancel", stopTalking);
    this.talkButton.addEventListener("lostpointercapture", stopTalking);
    globalThis.addEventListener("keydown", (event) => {
      if (event.code !== "Space" || event.repeat || isEditable(event.target)) return;
      if (event.target instanceof Element && event.target.closest("button, summary, select, a") && event.target !== this.talkButton) return;
      if (this.nodeView?.active || !this.selectedProject() || this.talkButton?.disabled) return;
      event.preventDefault();
      void this.startRecording();
    });
    globalThis.addEventListener("keyup", (event) => {
      if (event.code === "Space" && !this.nodeView?.active) this.stopRecording();
    });
    globalThis.addEventListener("offline", () => this.nodeView?.handle("offline"));
    globalThis.addEventListener("online", () => this.nodeView?.handle("online"));
    globalThis.addEventListener("blur", () => this.stopRecording());
    this.document.querySelector("#live-camera").addEventListener("click", () => this.takePicture("camera"));
    this.document.querySelector("#live-screen").addEventListener("click", () => this.takePicture("screen"));
    this.document.querySelector("#live-attach-picture").addEventListener("click", () => void this.attachPicture());
    this.document.querySelector("#live-discard-picture").addEventListener("click", () => this.discardPicture());
    this.document.addEventListener("click", (event) => this.onAction(event));
    this.document.addEventListener("visibilitychange", () => {
      if (this.document.hidden) this.stopRecording();
    });
    this.approvalsNode.addEventListener("keydown", (event) => {
      if (event.key !== "Enter" || event.target?.dataset?.questionInput !== "true") return;
      event.preventDefault();
      const approvalId = event.target.dataset.approvalId || "";
      this.approvalsNode.querySelector(`[data-live-action="answer-typed"][data-approval-id="${CSS.escape(approvalId)}"]`)?.click();
    });
    globalThis.addEventListener("pagehide", () => {
      this.nodeView?.destroy?.();
      this.stopRecording();
      this.sight.stopTracks();
      this.voice.stop();
      this.closeStream();
      this.face.destroy();
      globalThis.clearInterval(this.moodTimer);
      if (this.outboxTimer) globalThis.clearInterval(this.outboxTimer);
      if (this.improveTimer) globalThis.clearInterval(this.improveTimer);
    }, { once: true });
  }

  async loadProjects() {
    try {
      const payload = await this.api.get("/workbench/projects");
      this.projects = Array.isArray(payload.projects) ? payload.projects : [];
      this.projectSelect.replaceChildren();
      const placeholder = element("option", "", this.projects.length ? "Choose a project" : "No projects available");
      placeholder.value = "";
      this.projectSelect.append(placeholder);
      for (const project of this.projects) {
        const option = element("option", "", String(project.name || project.path || "Project"));
        option.value = String(project.path || "");
        this.projectSelect.append(option);
      }
      this.renderProjectState();
      this.nodeView?.sync();
      this.sayCaption(this.projects.length ? "Choose a project to begin." : "No projects are available.");
    } catch {
      this.sayCaption("Projects could not be loaded. Check the connection and reload the page.");
    }
  }

  /** The menu closes first, so the picture waiting to be confirmed is in view. */
  takePicture(source) {
    this.options.open = false;
    void this.sight.take(source);
  }

  async loadDayStatus() {
    try {
      this.dayButton.hidden = (await this.api.get("/accounts/status"))?.connected !== true;
    } catch {
      this.dayButton.hidden = true;
    }
    this.nodeView?.sync?.();
  }

  /** No model is involved, and it is spoken only by the voice on this computer. */
  async showDay() {
    this.dayButton.disabled = true;
    this.board.report("day", "thinking");
    try {
      const brief = await this.api.get("/accounts/brief", undefined, { timeoutMs: 40000 });
      const sections = daySections(brief);
      const nodes = [];
      for (const section of sections) {
        const title = this.document.createElement("h2");
        title.textContent = section.title;
        const list = this.document.createElement("ul");
        for (const line of section.lines) {
          const item = this.document.createElement("li");
          item.textContent = line;
          list.append(item);
        }
        nodes.push(title, list);
      }
      this.dayCard.replaceChildren(...nodes);
      this.dayCard.hidden = false;
      this.nodeView?.setDaySummary?.(sections);
      this.board.report("day", brief?.ok ? "pleased" : "concerned");
      const spoken = spokenDay(brief);
      if (this.voice.enabled) {
        this.speakHere = true;
        void this.voice.speak(spoken);
      }
      return { ok: true, sections, spoken };
    } catch (error) {
      this.board.report("day", "concerned");
      const message = error?.message || "Your day could not be read.";
      this.note.textContent = message;
      return { ok: false, reason: message };
    } finally {
      this.dayButton.disabled = false;
    }
  }

  async loadVoiceStatus() {
    try {
      const status = await this.api.get("/voice/status");
      this.voiceReady = status?.ready === true;
      this.voice.localReady = status?.speak_ready === true;
      this.voiceChoice.hidden = status?.google_ready !== true;
      this.voice.setServerVoice(status?.speak_ready === true || status?.google_ready === true);
      if (this.nodeView?.active && !this.voiceTouched && !this.voice.enabled && (status?.speak_ready === true || status?.google_ready === true)) {
        this.setVoiceEnabled(true, { manual: false });
      }
    } catch {
      this.voiceReady = false;
    }
    this.note.textContent = this.voiceReady
      ? "Hold Space or the talk button to record one short message."
      : "Local speech recognition is not installed. Captions stay on screen.";
    this.nodeView?.sync();
  }

  selectedProject() {
    return this.projectSelect.value;
  }

  async reattachProjectRun(project) {
    if (!project || this.active) return;
    try {
      const payload = await this.api.get("/workbench/runs", { workspace: project, limit: 5 });
      if (this.selectedProject() !== project || this.active) return;
      const runs = Array.isArray(payload?.runs) ? payload.runs : Array.isArray(payload?.recent_runs) ? payload.recent_runs : [];
      const picked = pickActiveRun(runs, project);
      if (!picked) return;
      let detail = { run: picked, events: [] };
      try {
        detail = await this.api.get(`/workbench/runs/${encodeURIComponent(picked.id)}`);
      } catch {
        detail = { run: picked, events: [] };
      }
      if (this.selectedProject() !== project || this.active) return;
      const turn = turnFromRun(detail);
      this.turns = [turn];
      if (turn.sessionId) this.sessionIdsByProject[project] = turn.sessionId;
      this.render();
      if (isActiveRunStatus(detail?.run?.status || picked.status)) {
        this.active = {
          id: String(picked.id),
          project,
          seen: new Set((Array.isArray(detail.events) ? detail.events : [])
            .map((event) => String(event?.id ?? event?.seq ?? ""))
            .filter(Boolean)),
          stream: null,
          stopped: false,
          timer: 0,
          spokenLength: String(turn?.text || "").length,
        };
        this.updateControls();
        this.nodeView?.handle("runStarted");
        const events = Array.isArray(detail.events) ? detail.events : [];
        const latest = events[events.length - 1];
        const mood = moodForEvent(latest) || (String(turn.status) === "awaiting_approval" ? "listening" : "thinking");
        this.board.report(`run:${picked.id}`, mood);
        this.face.setMood(this.board.current());
        this.sayCaption(latest ? caption(latest) : "Faraday is working.");
        await this.syncRun();
      } else {
        this.nodeView?.handle("runEnded");
        this.sayCaption(turn.status === "done" ? "Faraday is done." : turn.status === "failed" ? "Faraday could not finish." : "The last run has stopped.");
      }
    } catch {
      if (this.selectedProject() === project) this.sayCaption("The project's recent work could not be loaded.");
    }
  }

  async startRun() {
    const project = this.selectedProject();
    const prompt = this.prompt.value.trim();
    if (!project) {
      this.sayCaption("Choose a project first.");
      throw new Error("Choose a project first.");
    }
    if (!prompt) {
      this.sayCaption("Write or dictate a message first.");
      throw new Error("Write or dictate a message first.");
    }
    this.sendButton.disabled = true;
    this.prompt.disabled = true;
    this.sayCaption("Faraday is starting work.");
    try {
      const result = await this.api.post("/workbench/runs", buildRunRequest({
        prompt,
        workspace: project,
        sessionId: this.sessionIdsByProject[project] || "",
        route: this.projects.find((item) => String(item.path || "") === project)?.private === true ? "private" : "auto",
      }));
      const runId = String(result.run_id || "");
      if (!runId) throw new Error("Faraday could not start the run.");
      this.sessionIdsByProject[project] = String(result.session_id || this.sessionIdsByProject[project] || "");
      this.prompt.value = "";
      this.turns = [{
        id: runId,
        runId,
        prompt,
        status: "queued",
        text: "",
        steps: [],
        files: [],
        approvals: [],
        sessionId: String(result.session_id || ""),
      }];
      this.active = {
        id: runId,
        project,
        seen: new Set(),
        stream: null,
        stopped: false,
        timer: 0,
        spokenLength: 0,
      };
      this.updateControls();
      this.nodeView?.handle("runStarted");
      await this.syncRun();
    } catch (error) {
      this.sayCaption(error?.message || "Faraday could not start the run.");
      this.renderProjectState();
      throw error;
    }
  }

  async syncRun() {
    const active = this.active;
    if (!active || active.stopped) return;
    try {
      const detail = await this.api.get(`/workbench/runs/${encodeURIComponent(active.id)}`);
      this.nodeView?.handle("online");
      for (const event of Array.isArray(detail.events) ? detail.events : []) this.applyEvent(event);
      if (!this.active || this.active !== active) return;
      this.turns = mergeRunApprovals(this.turns, detail.approvals, active.id);
      this.render();
    } catch {
      this.sayCaption("Connection dropped. Reconnecting to Faraday.");
      this.nodeView?.handle("offline");
    }
    this.openStream();
  }

  async refreshApprovals(active) {
    try {
      const detail = await this.api.get(`/workbench/runs/${encodeURIComponent(active.id)}`);
      if (this.active !== active || active.stopped) return;
      this.turns = mergeRunApprovals(this.turns, detail.approvals, active.id);
      this.render();
    } catch {
      this.sayCaption("The screen approval picture could not be loaded.");
    }
  }

  openStream() {
    const active = this.active;
    if (!active || active.stopped) return;
    if (!("EventSource" in globalThis)) {
      this.sayCaption("Connection unavailable. Retrying the run updates.");
      this.nodeView?.handle("offline");
      this.scheduleReconnect();
      return;
    }
    let stream;
    try {
      stream = new EventSource(this.api.eventSource("/workbench/events", { run_id: active.id }));
    } catch {
      this.sayCaption("Connection dropped. Reconnecting to Faraday.");
      this.nodeView?.handle("offline");
      this.scheduleReconnect();
      return;
    }
    active.stream = stream;
    for (const kind of BUILD_EVENT_KINDS) {
      stream.addEventListener(kind, (message) => {
        try {
          const event = JSON.parse(message.data);
          this.applyEvent(event);
          if (event.kind === "run.approval" && event.data?.kind === "screen" && !event.data?.status) {
            void this.refreshApprovals(active);
          }
        } catch {
          this.sayCaption("A run update could not be read.");
        }
      });
    }
    stream.onopen = () => {
      this.reconnectDelay = 750;
      this.nodeView?.handle("online");
    };
    stream.onerror = () => {
      if (!this.active || this.active !== active || active.stopped) return;
      this.closeStream();
      this.sayCaption("Connection dropped. Reconnecting to Faraday.");
      this.nodeView?.handle("offline");
      this.scheduleReconnect();
    };
  }

  scheduleReconnect() {
    const active = this.active;
    if (!active || active.stopped || active.timer) return;
    const wait = this.reconnectDelay;
    this.reconnectDelay = Math.min(15_000, this.reconnectDelay * 2);
    active.timer = globalThis.setTimeout(() => {
      active.timer = 0;
      void this.syncRun();
    }, wait);
  }

  closeStream() {
    if (!this.active) return;
    this.active.stream?.close();
    this.active.stream = null;
  }

  applyEvent(event) {
    const active = this.active;
    if (!active || !event || typeof event !== "object") return;
    const id = event.id ?? event.seq;
    if (id !== undefined && active.seen.has(String(id))) return;
    if (id !== undefined) active.seen.add(String(id));
    this.turns = applyRunEvent(this.turns, event);
    const sessionId = this.turns[this.turns.length - 1]?.sessionId;
    if (sessionId) this.sessionIdsByProject[active.project] = String(sessionId);
    const eventKind = String(event.kind || "");
    const replyText = String(this.turns[this.turns.length - 1]?.text || "");
    if (this.voice.enabled) {
      if (eventKind === "run.delta") {
        const ready = takeReadySpeech(replyText, active.spokenLength || 0, { flush: false });
        if (ready.text) {
          active.spokenLength = ready.nextOffset;
          this.spokenRun = active.id;
          this.speakHere = false;
          void this.voice.enqueue(ready.text);
        }
      } else if (eventKind === "run.done") {
        this.spokenRun = active.id;
        this.speakHere = false;
        if ((active.spokenLength || 0) === 0) {
          void this.voice.speak(replyText);
        } else {
          const tail = takeReadySpeech(replyText, active.spokenLength || 0, { flush: true });
          if (tail.text) {
            active.spokenLength = tail.nextOffset;
            void this.voice.enqueue(tail.text);
          }
        }
      }
    }
    const delegating = isDelegating(event);
    if (delegating !== null) this.face.setCommuning(delegating);
    const feeling = expressionForEvent(event);
    if (feeling) this.face.express(feeling);
    const nextMood = moodForEvent(event);
    if (nextMood) {
      this.board.report(`run:${active.id}`, nextMood);
      this.face.setMood(this.board.current());
    }
    this.sayCaption(caption(event));
    if (String(event.kind || "") === "run.started") this.nodeView?.handle("runStarted");
    this.render();
    this.updateControls();
    if (TERMINAL_KINDS.has(String(event.kind || ""))) {
      this.closeStream();
      if (active.timer) globalThis.clearTimeout(active.timer);
      active.stopped = true;
      this.active = null;
      this.updateControls();
      this.nodeView?.handle("runEnded");
    }
  }

  render() {
    const turn = this.turns[this.turns.length - 1];
    const replyText = String(turn?.text || "");
    this.replyNode.textContent = replyText;
    this.nodeView?.setReply?.(replyText, {
      finished: Boolean(turn) && !isActiveRunStatus(turn?.status),
      prompt: String(turn?.prompt || ""),
    });
    const approvals = Array.isArray(turn?.approvals) ? turn.approvals : [];
    const pendingCount = pendingApprovals(turn);
    const approvalWaveKey = pendingCount > 0 ? `${turn?.runId || turn?.id || ""}:${pendingCount}` : "";
    if (approvalWaveKey && approvalWaveKey !== this.announcedApprovalFor) {
      this.announcedApprovalFor = approvalWaveKey;
      if (this.nodeView?.active && this.voice.enabled) {
        void this.voice.enqueue("I need your permission on screen.");
      }
    } else if (!pendingCount) {
      this.announcedApprovalFor = "";
    }
    this.nodeView?.handle("waiting", pendingCount);
    if (pendingCount === 0 && this.document?.body?.classList?.contains("node-approvals-open")) {
      this.closeNodeApprovals();
    }
    // Rebuilding on every update would erase an answer being typed.
    const signature = JSON.stringify(approvals);
    if (signature === this.approvalsSignature) return;
    this.approvalsSignature = signature;
    this.approvalsNode.replaceChildren();
    for (const approval of Array.isArray(turn?.approvals) ? turn.approvals : []) {
      this.renderApproval(approval, String(approval.run_id || turn.runId || turn.id || ""));
    }
  }

  renderApproval(approval, runId) {
    const card = element("article", "live-card");
    const question = approval.kind === "question";
    const screen = approval.kind === "screen";
    card.append(element("h2", "", question ? "Question" : screen ? "Screen approval required" : approval.status === "pending" ? "Approval required" : `Approval ${approval.status}`));
    if (!question) card.append(element("p", "", approvalSummary(approval)));
    if (approval.target) card.append(element("p", "", String(approval.target)));
    if (screen) {
      if (typeof approval.picture === "string" && /^data:image\/png;base64,[A-Za-z0-9+/=]+$/.test(approval.picture)) {
        const picture = element("img", "live-screen-picture");
        picture.alt = "Screen preview with the target marked";
        picture.src = approval.picture;
        card.append(picture);
      }
      card.append(element("p", "live-warning", approval.whole_window === true ? "Whole window shown." : "Target crop shown."));
      if (approval.text_so_far) card.append(element("p", "", `Text typed so far: "${approval.text_so_far}"`));
      if (approval.screen_text) card.append(element("p", "", `Text to type: "${approval.screen_text}"`));
      if (approval.reason) card.append(element("p", "", `Why: ${approval.reason}`));
    }
    for (const warning of question ? [] : approvalWarnings(approval)) card.append(element("p", "live-warning", warning));
    if (approval.diff) {
      const diff = element("pre", "live-diff");
      diff.textContent = String(approval.diff);
      card.append(diff);
    }
    if (approval.status === "pending") {
      const actions = element("div", "live-actions");
      if (question) {
        for (const choice of Array.isArray(approval.arguments?.choices) ? approval.arguments.choices.slice(0, 6) : []) {
          const button = element("button", "", String(choice));
          button.type = "button";
          button.dataset.liveAction = "answer-choice";
          button.dataset.runId = runId;
          button.dataset.approvalId = String(approval.id || approval.approval_id || "");
          button.dataset.answer = String(choice);
          actions.append(button);
        }
        const input = element("input");
        input.type = "text";
        input.maxLength = 2000;
        input.setAttribute("aria-label", "Type your answer");
        input.dataset.questionInput = "true";
        input.dataset.runId = runId;
        input.dataset.approvalId = String(approval.id || approval.approval_id || "");
        actions.append(input);
        const answer = element("button", "", "Send answer");
        answer.type = "button";
        answer.dataset.liveAction = "answer-typed";
        answer.dataset.runId = runId;
        answer.dataset.approvalId = input.dataset.approvalId;
        actions.append(answer);
        const skip = element("button", "", "Let Faraday decide");
        skip.type = "button";
        skip.dataset.liveAction = "skip-question";
        skip.dataset.runId = runId;
        skip.dataset.approvalId = input.dataset.approvalId;
        actions.append(skip);
      } else {
        const allowLabel = approval.kind === "gpu" ? "Add time" : screen ? "Allow once" : "Allow";
        const pairs = [["allow", allowLabel], ["not-now", "Not now"]];
        if (!screen && !approval.network && ["write", "shell"].includes(String(approval.kind || ""))) {
          pairs.push(["allow-run", "Allow all this turn"]);
        }
        for (const [action, label] of pairs) {
          const button = element("button", "", label);
          button.type = "button";
          button.dataset.liveAction = action;
          button.dataset.runId = runId;
          button.dataset.approvalId = String(approval.id || approval.approval_id || "");
          actions.append(button);
        }
      }
      card.append(actions);
    }
    this.approvalsNode.append(card);
  }

  showApprovalError(message, card = null) {
    const text = String(message || "Could not answer the approval.");
    this.sayCaption(text);
    const host = card || this.approvalsNode;
    if (!host || typeof host.querySelector !== "function") return;
    let err = host.querySelector(".live-approval-error");
    if (!err) {
      err = element("p", "live-error live-approval-error", text);
      err.setAttribute("role", "alert");
      host.append(err);
    } else {
      err.textContent = text;
    }
  }

  async onAction(event) {
    const button = event.target?.closest?.("button[data-live-action]");
    if (!button || !this.approvalsNode.contains(button)) return;
    const action = button.dataset.liveAction || "";
    const runId = button.dataset.runId || "";
    const approvalId = button.dataset.approvalId || "";
    const card = button.closest?.(".live-card") || null;
    const prevErr = (card || this.approvalsNode).querySelector?.(".live-approval-error");
    if (prevErr) prevErr.remove();
    if (action === "allow" || action === "allow-run" || action === "not-now") {
      const payload = approvalPayloadForAction(action, approvalId);
      if (!payload) return;
      button.disabled = true;
      try {
        await this.api.post(`/workbench/runs/${encodeURIComponent(runId)}/approvals/${encodeURIComponent(approvalId)}`, payload.body);
      } catch (error) {
        button.disabled = false;
        this.showApprovalError(error?.message || "Could not answer the approval.", card);
      }
      return;
    }
    let body;
    if (action === "answer-choice") body = { answer: button.dataset.answer || "" };
    else if (action === "answer-typed") {
      const input = this.approvalsNode.querySelector(`[data-question-input="true"][data-approval-id="${CSS.escape(approvalId)}"]`);
      if (!input?.value.trim()) return;
      body = { answer: input.value.trim() };
    } else if (action === "skip-question") body = { approved: "skip" };
    if (!body) return;
    button.disabled = true;
    try {
      await this.api.post(`/workbench/runs/${encodeURIComponent(runId)}/approvals/${encodeURIComponent(approvalId)}`, body);
    } catch (error) {
      button.disabled = false;
      this.showApprovalError(error?.message || "Could not send your answer.", card);
    }
  }

  async sendNote() {
    const text = this.prompt.value.trim();
    if (!this.active || !text) return;
    this.prompt.value = "";
    try {
      const question = pendingQuestion(this.turns[this.turns.length - 1]);
      if (question) {
        const approvalId = String(question.id || question.approval_id || "");
        await this.api.post(`/workbench/runs/${encodeURIComponent(this.active.id)}/approvals/${encodeURIComponent(approvalId)}`, { answer: text });
      } else {
        await this.api.post(`/workbench/runs/${encodeURIComponent(this.active.id)}/steer`, { text });
      }
      this.prompt.disabled = false;
    } catch (error) {
      this.prompt.value = text;
      this.sayCaption(error?.message || "Could not send your note.");
      throw error;
    }
  }

  async stopRun() {
    if (!this.active) return;
    const active = this.active;
    this.voice.stop();
    try {
      await this.api.post(`/workbench/runs/${encodeURIComponent(active.id)}/cancel`, {});
      this.applyEvent({ kind: "run.cancelled", run_id: active.id, data: { reason: "Stopped." } });
    } catch (error) {
      this.sayCaption(error?.message || "Could not stop the run.");
    }
  }

  updateControls() {
    const running = Boolean(this.active);
    const hasProject = Boolean(this.selectedProject());
    this.stopButton.disabled = !running;
    this.sendButton.textContent = running ? "Send note" : "Start run";
    if (running && pendingQuestion(this.turns[this.turns.length - 1])) this.sendButton.textContent = "Answer";
    this.sendButton.disabled = !hasProject;
    this.prompt.disabled = !hasProject;
    if (this.talkButton) this.talkButton.disabled = !hasProject;
    for (const idea of this.ideaButtons || []) idea.disabled = !hasProject;
    this.projectSelect.disabled = running;
  }

  async startRecording() {
    if (this.recording || this.recordingPending || !this.voiceReady) {
      if (!this.voiceReady) {
        this.note.textContent = "Local speech recognition is not installed.";
        if (this.nodeView?.active) {
          this.nodeView.handle("discard");
          this.nodeView.sync();
        }
      }
      return;
    }
    const requestId = ++this.recordingRequest;
    this.recordingPending = true;
    let stream;
    try {
      const status = await this.api.get("/voice/status");
      if (requestId !== this.recordingRequest) return;
      if (status?.ready !== true) {
        this.voiceReady = false;
        this.note.textContent = "Local speech recognition is not installed.";
        if (this.nodeView?.active) {
          this.nodeView.handle("discard");
          this.nodeView.sync();
        }
        return;
      }
      stream = await openMicrophoneStream(navigator.mediaDevices);
      if (requestId !== this.recordingRequest) {
        for (const track of stream.getTracks()) track.stop();
        return;
      }
      const mimeType = pickRecorderMimeType(globalThis.MediaRecorder);
      const recorder = mimeType ? new MediaRecorder(stream, { mimeType }) : new MediaRecorder(stream);
      const chunks = [];
      const take = { stream, recorder, chunks, discarded: false };
      this.recording = take;
      this.lastTake = take;
      this.note.textContent = "Listening. Release to send the recording for local transcription.";
      recorder.addEventListener("dataavailable", (event) => {
        if (event.data?.size) chunks.push(event.data);
      });
      recorder.addEventListener("stop", () => {
        for (const track of stream.getTracks()) track.stop();
        this.recording = null;
        if (!take.discarded) void this.transcribe(new Blob(chunks, { type: recorder.mimeType || "audio/webm" }), take);
      }, { once: true });
      recorder.start();
      const limit = globalThis.setTimeout(() => {
        if (this.recording?.recorder === recorder) this.stopRecording();
      }, MAX_RECORDING_MS);
      recorder.addEventListener("stop", () => globalThis.clearTimeout(limit), { once: true });
    } catch {
      for (const track of stream?.getTracks?.() || []) track.stop();
      this.recording = null;
      if (requestId === this.recordingRequest) {
        this.note.textContent = "Microphone access is unavailable.";
        if (this.nodeView?.active) {
          this.nodeView.handle("discard");
          this.nodeView.sync();
        }
      }
    } finally {
      if (requestId === this.recordingRequest) this.recordingPending = false;
    }
  }

  /** `discard` throws the take away: nothing is written down, even if it is already being worked out. */
  stopRecording({ discard = false } = {}) {
    const opening = this.recordingPending;
    this.recordingRequest += 1;
    this.recordingPending = false;
    if (discard && this.lastTake) this.lastTake.discarded = true;
    const active = this.recording;
    if (!active) {
      // Let go before the microphone opened: no take will ever arrive.
      if (opening && !discard && this.nodeView?.active) this.nodeView.handle("noSpeech");
      return;
    }
    if (active.recorder.state !== "inactive") active.recorder.stop();
    for (const track of active.stream.getTracks()) track.stop();
    this.recording = null;
  }

  async transcribe(blob, take = null) {
    try {
      const status = await this.api.get("/voice/status");
      if (take?.discarded) return;
      if (status?.ready !== true) {
        this.note.textContent = "Local speech recognition is not installed.";
        if (this.nodeView?.active) this.nodeView.handle("noSpeech");
        return;
      }
      if (!blob.size) {
        if (this.nodeView?.active) this.nodeView.handle("noSpeech");
        return;
      }
      const response = await this.api.post("/voice/transcribe", {
        audio_base64: await toBase64(blob),
        mime_type: blob.type || "audio/webm",
      });
      if (take?.discarded) return;
      const transcript = String(response.text || response.transcript || "");
      if (this.nodeView?.active) {
        if (transcript.trim()) this.nodeView.handle("transcript", transcript);
        else this.nodeView.handle("noSpeech");
        return;
      }
      if (transcript) {
        appendToDraft(this.prompt, transcript);
        this.note.textContent = "Transcript added to the message. Review it and press Start run.";
      } else {
        this.note.textContent = "No speech was recognized.";
      }
    } catch (error) {
      if (take?.discarded) return;
      this.note.textContent = error?.message || "The recording could not be transcribed.";
      if (this.nodeView?.active) this.nodeView.handle("noSpeech");
    }
  }

  async transcribeBlob(blob) {
    try {
      if (!blob?.size) return { ok: false, text: "", reason: "No audio captured." };
      const status = await this.api.get("/voice/status");
      if (status?.ready !== true) {
        return { ok: false, text: "", reason: "Local speech recognition is not installed." };
      }
      const response = await this.api.post("/voice/transcribe", {
        audio_base64: await toBase64(blob),
        mime_type: blob.type || "audio/webm",
      });
      return {
        ok: true,
        text: String(response.text || response.transcript || "").trim(),
        reason: "",
      };
    } catch (error) {
      return {
        ok: false,
        text: "",
        reason: error?.message || "The recording could not be transcribed.",
      };
    }
  }

  showPicture(picture) {
    this.discardPicture();
    this.pictureData = picture;
    this.picture.src = picture.url;
    this.confirmation.hidden = false;
    this.nodeView?.setPicture?.(picture);
  }

  async attachPicture({ submitTextPrompt = "" } = {}) {
    if (!this.pictureData || !this.selectedProject()) {
      this.note.textContent = "Choose a project before attaching a picture.";
      return false;
    }
    try {
      const payload = await this.api.post("/workbench/projects/attach", {
        project: this.selectedProject(),
        name: this.pictureData.name,
        data_base64: await toBase64(this.pictureData.blob),
      });
      if (!payload?.path) throw new Error("The picture could not be attached.");
      const line = imageLine(String(payload.path));
      if (submitTextPrompt) {
        this.pendingNodeAttachment = "";
        this.discardPicture();
        await this.submitFromNode(`${line}\n${String(submitTextPrompt).trim()}`);
        return true;
      }
      if (this.nodeView?.active) {
        this.pendingNodeAttachment = line;
        this.note.textContent = "Picture attached for your next message.";
        this.nodeView?.onPictureAttached?.(line);
        this.discardPicture();
        return true;
      }
      appendToDraft(this.prompt, imageLine(String(payload.path)), "\n");
      this.note.textContent = "Picture added to the message.";
      this.discardPicture();
      return true;
    } catch (error) {
      this.note.textContent = error?.message || "The picture could not be attached.";
      return false;
    }
  }

  discardPicture() {
    if (this.pictureData?.url) URL.revokeObjectURL(this.pictureData.url);
    this.pictureData = null;
    this.picture.removeAttribute("src");
    this.confirmation.hidden = true;
    this.nodeView?.setPicture?.(null);
  }

  renderProjectState() {
    const hasProject = Boolean(this.selectedProject());
    this.prompt.disabled = !hasProject;
    this.sendButton.disabled = !hasProject;
    if (this.talkButton) this.talkButton.disabled = !hasProject;
    for (const idea of this.ideaButtons || []) idea.disabled = !hasProject;
  }
}

if (typeof document !== "undefined") {
  try {
    const ui = JSON.parse(globalThis.localStorage?.getItem("faraday.app.ui.v1") || "{}");
    const root = document.documentElement;
    if (ui?.theme) {
      const theme = String(ui.theme);
      root.dataset.theme = theme;
      applyCustomTheme(root, theme, ui.customTheme);
    }
    root.dataset.reducedMotion = ui?.reducedMotion ? "true" : "false";
  } catch {
    // Default nebula-dark theme stays active when storage is unavailable.
  }
  if (document.querySelector("#live-face")) new LiveApp();
}
