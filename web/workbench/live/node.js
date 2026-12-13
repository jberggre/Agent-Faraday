import { renderMarkdown } from "../components/markdown.js";
import { nearBottom } from "../scroll-preserve.js";
import { escapeHtml } from "../ui.js";
import { isStopPhrase, parseWakeCommand, VoiceActivityMonitor } from "./ambient.js";
import { INITIAL, describe, nextState } from "./node-state.js";
import { Presence } from "./presence.js";

const STORAGE_KEY = "faraday-node-mode";
const NORMAL_FPS = 30;
const FOLLOW_UP_WINDOW_MS = 15_000;
const WAKE_HOLD_WINDOW_MS = 20_000;
const MAX_HISTORY_TURNS = 10;

function attempt(action, fallback = null) {
  try {
    return action();
  } catch {
    return fallback;
  }
}

function hasTag(node, tags) {
  for (let at = node; at; at = at.parentNode) {
    const tag = String(at.tag || at.tagName || "").toLowerCase();
    if (tags.has(tag)) return at;
    if (tag === "document" || tag === "body") break;
  }
  return null;
}

function isEditable(node) {
  if (!node) return false;
  if (hasTag(node, new Set(["input", "textarea", "select"]))) return true;
  for (let at = node; at; at = at.parentNode) {
    if (at.getAttribute?.("contenteditable") === "true" || at.isContentEditable) return true;
  }
  return false;
}

function isOtherControl(node, talkButton) {
  const control = hasTag(node, new Set(["button", "summary", "select", "a"]));
  return Boolean(control && control !== talkButton);
}

/** Full-screen touch-first view layered over LiveApp. */
export class NodeView {
  constructor({
    document: doc = globalThis.document,
    live,
    clock = () => Date.now(),
    storage = attempt(() => globalThis.localStorage),
    location = globalThis.location,
    navigator: nav = globalThis.navigator,
    setTimer,
    clearTimer,
    createAmbient,
  } = {}) {
    this.document = doc;
    this.live = live;
    this.clock = clock;
    this.storage = storage;
    this.location = location;
    this.createAmbient = createAmbient;
    this.reducedMotion = Boolean(globalThis.matchMedia?.("(prefers-reduced-motion: reduce)")?.matches);
    this.active = false;
    this.state = INITIAL;
    this.chosenProject = "";
    this.activePrompt = "";
    this.replyText = "";
    this.replyFinished = false;
    this.history = [];
    this.meterLevel = 0;
    this.submitError = "";
    this.statusNote = "";
    this.ambientHeard = "";
    this.pictureAttachedNote = "";
    this.submitting = false;
    this.activePointerId = null;
    this.spaceDown = false;
    this.projectsKey = "";
    this.projectPickerOpen = false;
    this.handsFree = false;
    this.handsFreeBusy = false;
    this.speakingNow = false;
    this.transcribingAmbient = false;
    this.conversationUntil = 0;
    this.ambient = null;
    this.clockTimer = 0;

    this.root = doc.querySelector("#node-view");
    this.talkButton = doc.querySelector("#node-talk");
    this.stopButton = doc.querySelector("#node-stop");
    this.hushButton = doc.querySelector("#node-hush");
    this.sendButton = doc.querySelector("#node-send");
    this.againButton = doc.querySelector("#node-again");
    this.leaveButton = doc.querySelector("#node-leave");
    this.waitingButton = doc.querySelector("#node-waiting");
    this.clockNode = doc.querySelector("#node-clock");
    this.projectPill = doc.querySelector("#node-project-pill");
    this.voiceButton = doc.querySelector("#node-voice");
    this.handsFreeButton = doc.querySelector("#node-handsfree");
    this.testVoiceButton = doc.querySelector("#node-test-voice");
    this.lookButton = doc.querySelector("#node-look");
    this.briefButton = doc.querySelector("#node-brief");
    this.dayCard = doc.querySelector("#node-day-card");
    this.dayBody = doc.querySelector("#node-day-body");
    this.dayCloseButton = doc.querySelector("#node-day-close");
    this.pictureCard = doc.querySelector("#node-picture-card");
    this.pictureImg = doc.querySelector("#node-picture");
    this.pictureAskButton = doc.querySelector("#node-picture-ask");
    this.pictureAttachButton = doc.querySelector("#node-picture-attach");
    this.pictureDiscardButton = doc.querySelector("#node-picture-discard");
    this.middleNode = doc.querySelector(".node-middle");
    this.historyCard = doc.querySelector("#node-history");
    this.historyList = doc.querySelector("#node-history-list");
    this.clearHistoryButton = doc.querySelector("#node-clear-history");
    this.meterNode = doc.querySelector("#node-meter");
    this.meterFill = doc.querySelector("#node-meter-fill");
    this.captionNode = doc.querySelector("#node-caption");
    this.heardNode = doc.querySelector("#node-heard");
    this.replyNode = doc.querySelector("#node-reply");
    this.textNode = doc.querySelector("#node-text");
    this.projectsNode = doc.querySelector("#node-projects");
    this.approvalsClose = doc.querySelector("#node-approvals-close");

    this.captionNode?.setAttribute?.("aria-live", "polite");

    this.presence = new Presence({
      document: doc,
      navigator: nav,
      clock,
      setTimer,
      clearTimer,
      onDim: () => this.onDim(),
      onWake: () => this.onWake(),
      onHidden: () => this.onHidden(),
    });

    this.onDocKeyDown = (event) => this.handleDocKeyDown(event);
    this.onDocKeyUp = (event) => this.handleDocKeyUp(event);
    this.onDocPointerUp = (event) => this.onTalkPointerUp(event);
    this.onDocPointerAbort = (event) => this.onTalkPointerAbort(event);
    this.onWindowBlur = () => this.cancelTalk();

    this.bind();
    if (this.shouldAutoEnter()) this.enter();
    else this.render();
  }

  shouldAutoEnter() {
    const params = new URLSearchParams(String(this.location?.search || ""));
    if (params.get("node") === "1") return true;
    return attempt(() => this.storage?.getItem?.(STORAGE_KEY)) === "1";
  }

  bind() {
    this.talkButton?.addEventListener("pointerdown", (event) => this.onTalkPointerDown(event));

    this.sendButton?.addEventListener("click", () => void this.onSendClick());
    this.againButton?.addEventListener("click", () => {
      this.ambientHeard = "";
      this.handle("discard");
    });
    this.stopButton?.addEventListener("click", () => this.onStopClick());
    this.hushButton?.addEventListener("click", () => this.live?.stopSpeaking?.());
    this.waitingButton?.addEventListener("click", () => this.live?.openApprovals?.());
    this.leaveButton?.addEventListener("click", () => this.leave());
    this.projectPill?.addEventListener("click", () => {
      this.projectPickerOpen = !this.projectPickerOpen;
      this.render();
    });
    this.voiceButton?.addEventListener("click", () => {
      const next = !(this.live?.voiceEnabled?.() === true);
      this.live?.setVoiceEnabled?.(next, { manual: true });
      this.render();
    });
    this.handsFreeButton?.addEventListener("click", () => void this.toggleHandsFree());
    this.testVoiceButton?.addEventListener("click", () => this.testAudio());
    this.clearHistoryButton?.addEventListener("click", () => this.clearHistory());
    this.lookButton?.addEventListener("click", () => {
      this.presence.wake();
      this.live?.takePicture?.("camera");
    });
    this.briefButton?.addEventListener("click", () => {
      this.presence.wake();
      void this.live?.showDay?.();
    });
    this.dayCloseButton?.addEventListener("click", () => this.setDaySummary([]));
    this.pictureAskButton?.addEventListener("click", () => void this.onPictureAction("Look at this photo and tell me what you see."));
    this.pictureAttachButton?.addEventListener("click", () => void this.onPictureAction(""));
    this.pictureDiscardButton?.addEventListener("click", () => this.live?.discardPicture?.());

    this.textNode?.addEventListener("input", () => this.render());
    this.textNode?.addEventListener("keydown", (event) => {
      if (!this.active || event.key !== "Enter" || event.shiftKey) return;
      event.preventDefault?.();
      const text = String(this.textNode.value || "").trim();
      if (text) void this.submitText(text, { fromText: true });
    });

    // On the page, not the button: the release must be heard wherever the finger is.
    this.document?.addEventListener?.("pointerup", this.onDocPointerUp);
    this.document?.addEventListener?.("pointercancel", this.onDocPointerAbort);
    this.document?.addEventListener?.("keydown", this.onDocKeyDown);
    this.document?.addEventListener?.("keyup", this.onDocKeyUp);
    globalThis.addEventListener?.("blur", this.onWindowBlur);
  }

  enter() {
    if (!this.active) {
      this.active = true;
      this.document?.body?.classList?.add("node-mode");
      if (this.root) this.root.hidden = false;
      attempt(() => this.storage?.setItem?.(STORAGE_KEY, "1"));
      this.presence.start();
      this.applyFaceRate(this.reducedMotion ? 0 : NORMAL_FPS);
      this.live?.autoEnableVoice?.();
      this.startClock();
    }
    this.syncPresence();
    this.render();
  }

  leave() {
    if (!this.active) return;
    void this.stopHandsFree();
    this.stopClock();
    this.cancelTalk();
    this.active = false;
    this.projectPickerOpen = false;
    this.statusNote = "";
    this.ambientHeard = "";
    this.pictureAttachedNote = "";
    this.document?.body?.classList?.remove("node-mode");
    this.document?.body?.classList?.remove("node-dimmed");
    this.document?.body?.classList?.remove("node-approvals-open");
    if (this.approvalsClose) this.approvalsClose.hidden = true;
    if (this.root) this.root.hidden = true;
    attempt(() => this.storage?.removeItem?.(STORAGE_KEY));
    this.presence.stop();
    this.applyFaceRate(this.reducedMotion ? 0 : NORMAL_FPS);
  }

  destroy() {
    void this.stopHandsFree();
    this.stopClock();
    this.cancelTalk();
    this.presence.stop();
    this.document?.removeEventListener?.("pointerup", this.onDocPointerUp);
    this.document?.removeEventListener?.("pointercancel", this.onDocPointerAbort);
    this.document?.removeEventListener?.("keydown", this.onDocKeyDown);
    this.document?.removeEventListener?.("keyup", this.onDocKeyUp);
    globalThis.removeEventListener?.("blur", this.onWindowBlur);
  }

  startClock() {
    if (!this.clockNode) return;
    this.renderClock();
    if (!this.clockTimer) {
      this.clockTimer = globalThis.setInterval(() => this.renderClock(), 15_000);
      this.clockTimer?.unref?.();
    }
  }

  stopClock() {
    if (this.clockTimer) {
      globalThis.clearInterval(this.clockTimer);
      this.clockTimer = 0;
    }
  }

  renderClock() {
    if (!this.clockNode) return;
    const now = new Date(this.clock());
    let label = "";
    try {
      label = new Intl.DateTimeFormat(undefined, {
        hour: "numeric",
        minute: "2-digit",
        weekday: "short",
        month: "short",
        day: "numeric",
      }).format(now);
    } catch {
      label = now.toLocaleTimeString();
    }
    this.clockNode.textContent = label;
  }

  applyFaceRate(fps) {
    if (typeof this.live?.setRate === "function") this.live.setRate(fps);
  }

  onDim() {
    this.document?.body?.classList?.add("node-dimmed");
    this.cancelTalk();
    if (typeof this.live?.setRate === "function") {
      if (this.reducedMotion) this.live.setRate(0);
      else this.live.setRate(10);
    }
  }

  onWake() {
    this.document?.body?.classList?.remove("node-dimmed");
    this.applyFaceRate(this.reducedMotion ? 0 : NORMAL_FPS);
  }

  onHidden() {
    this.cancelTalk();
  }

  hasMicrophone() {
    return this.live?.microphone !== false;
  }

  currentProject() {
    if (typeof this.live?.selectedProject === "function") return String(this.live.selectedProject() || "");
    return this.chosenProject;
  }

  needsProject() {
    const projects = typeof this.live?.projects === "function" ? this.live.projects() : [];
    return Array.isArray(projects) && projects.length > 0 && !this.currentProject();
  }

  handle(type, value) {
    if (type === "offline") this.cancelTalk(); // never leave the microphone open on a dead line
    const prev = this.state;
    const next = nextState(prev, { type, value });
    if (next === prev) return this.state;
    this.state = next;
    if (next.phase === "heard" || next.phase === "listening" || next.phase === "ready") {
      if (type !== "offline" && type !== "online") {
        this.submitError = "";
        this.statusNote = "";
      }
      if (type === "discard" || type === "transcript") {
        this.ambientHeard = "";
      }
      if (next.phase === "ready" && this.handsFree) {
        this.ambient?.setPaused(this.speakingNow || this.activePointerId !== null || this.spaceDown);
      }
    }
    this.syncPresence();
    this.render();
    if (prev.phase !== "heard" && next.phase === "heard") {
      this.focusAfterTranscript();
    }
    return this.state;
  }

  isConversationOpen() {
    return this.handsFree && this.clock() < this.conversationUntil;
  }

  onSpeakingChange(speaking) {
    this.speakingNow = Boolean(speaking);
    if (this.handsFree) {
      this.ambient?.setPaused(this.speakingNow || this.activePointerId !== null || this.spaceDown);
      if (!this.speakingNow) {
        this.conversationUntil = this.clock() + FOLLOW_UP_WINDOW_MS;
      }
    }
    this.render();
  }

  setPicture(picture) {
    if (!this.pictureCard || !this.pictureImg) return;
    if (!picture?.url) {
      this.pictureCard.hidden = true;
      this.pictureImg.removeAttribute?.("src");
      return;
    }
    this.pictureImg.src = picture.url;
    this.pictureCard.hidden = false;
    this.presence.wake();
    this.statusNote = "";
  }

  onPictureAttached() {
    this.pictureAttachedNote = "Photo attached to your next message.";
    this.render();
  }

  async onPictureAction(submitPrompt) {
    if (!this.live?.attachPicture) return;
    const buttons = [this.pictureAskButton, this.pictureAttachButton, this.pictureDiscardButton].filter(Boolean);
    for (const button of buttons) button.disabled = true;
    try {
      const ok = await this.live.attachPicture(submitPrompt || "");
      if (!ok) {
        this.statusNote = "Could not attach the photo.";
        this.render();
      }
    } finally {
      for (const button of buttons) button.disabled = false;
    }
  }

  setDaySummary(sections) {
    if (!this.dayCard || !this.dayBody) return;
    if (!Array.isArray(sections) || !sections.length) {
      this.dayCard.hidden = true;
      this.dayBody.replaceChildren?.();
      return;
    }
    const nodes = [];
    for (const section of sections) {
      const heading = this.document.createElement("h3");
      heading.textContent = String(section.title || "");
      const list = this.document.createElement("ul");
      for (const line of Array.isArray(section.lines) ? section.lines : []) {
        const item = this.document.createElement("li");
        item.textContent = String(line);
        list.append(item);
      }
      nodes.push(heading, list);
    }
    this.dayBody.replaceChildren(...nodes);
    this.dayCard.hidden = false;
  }

  async toggleHandsFree() {
    if (!this.active || this.handsFreeBusy) return;
    if (this.handsFree) {
      await this.stopHandsFree();
      this.render();
      return;
    }
    if (this.needsProject()) {
      this.statusNote = "Choose a project before turning on hands-free listening.";
      this.render();
      return;
    }
    if (!this.hasMicrophone()) {
      this.statusNote = "Hands-free needs microphone access.";
      this.render();
      return;
    }
    this.handsFreeBusy = true;
    this.statusNote = "Starting hands-free microphone...";
    this.render();
    try {
      const options = {
        clock: this.clock,
        onSpeechStart: () => {
          this.presence.wake();
        },
        onSpeechEnd: (blob) => void this.handleAmbientAudio(blob),
        onLevel: (level) => {
          this.setMeterLevel(level);
          if (this.handsFree && !this.speakingNow) {
            this.live?.setFaceSpeechLevel?.(Math.min(0.42, level * 1.6));
          }
        },
        onError: () => {
          this.statusNote = "Hands-free microphone interrupted.";
          this.render();
        },
      };
      this.ambient = this.createAmbient
        ? this.createAmbient(options)
        : new VoiceActivityMonitor(options);
      const started = await this.ambient.start();
      if (!started?.ok) {
        this.handsFree = false;
        this.ambient = null;
        this.statusNote = started?.reason || "Hands-free microphone could not start.";
        return;
      }
      this.handsFree = true;
      this.statusNote = "";
      this.conversationUntil = 0;
      this.live?.autoEnableVoice?.();
      this.ambient.setPaused(Boolean(this.live?.isSpeaking?.() || this.speakingNow));
    } finally {
      this.handsFreeBusy = false;
      this.render();
    }
  }

  async stopHandsFree() {
    this.handsFree = false;
    this.transcribingAmbient = false;
    this.conversationUntil = 0;
    const monitor = this.ambient;
    this.ambient = null;
    this.live?.setFaceSpeechLevel?.(0);
    if (monitor) {
      await monitor.stop();
    }
  }

  async handleAmbientAudio(blob) {
    if (!this.active || !this.handsFree || this.submitting) return;
    if (this.activePointerId !== null || this.spaceDown) return;
    if (this.transcribingAmbient) return;
    this.transcribingAmbient = true;
    if (this.isConversationOpen()) this.render();
    try {
      const result = await this.live?.transcribeAudio?.(blob);
      if (!this.active || !this.handsFree) return;
      const transcript = String(result?.text || "").trim();
      if (!transcript) return;
      if (isStopPhrase(transcript)) {
        this.conversationUntil = 0;
        if (this.live?.isSpeaking?.()) this.live?.stopSpeaking?.();
        if (this.state.phase === "working") this.onStopClick();
        else {
          this.statusNote = "Stopped.";
          this.render();
        }
        return;
      }
      const parsed = parseWakeCommand(transcript, {
        wakeRequired: true,
        activeConversation: this.isConversationOpen(),
      });
      if (!parsed.triggered) return;
      this.presence.wake();
      if (parsed.wakeOnly) {
        this.conversationUntil = this.clock() + WAKE_HOLD_WINDOW_MS;
        this.statusNote = "Listening — go ahead.";
        this.render();
        return;
      }
      this.conversationUntil = this.clock() + FOLLOW_UP_WINDOW_MS;
      this.ambientHeard = parsed.command;
      await this.submitText(parsed.command, { fromText: true });
    } finally {
      this.transcribingAmbient = false;
      if (this.active) this.render();
    }
  }

  setMeterLevel(level) {
    const clamped = Math.max(0, Math.min(1, Number(level) || 0));
    this.meterLevel = clamped;
    if (!this.meterNode || !this.meterFill) return;
    const show = this.handsFree || this.state.phase === "listening" || this.speakingNow || clamped > 0;
    this.meterNode.hidden = !show;
    if (this.meterFill.style) {
      this.meterFill.style.transform = `scaleX(${Math.max(0.04, Math.min(1, clamped * 2.4)).toFixed(3)})`;
    }
  }

  testAudio() {
    if (!this.active) return;
    this.presence.wake();
    if (this.live?.voiceEnabled?.() !== true) {
      this.live?.setVoiceEnabled?.(true, { manual: true });
    }
    const ok = this.live?.speakText?.("Faraday audio check. Say Hey Faraday whenever you are ready.");
    this.statusNote = ok
      ? "Playing audio check."
      : "No spoken voice is available on this device; captions remain on screen.";
    this.render();
  }

  commitCurrentTurn() {
    const prompt = String(this.activePrompt || this.state.transcript || this.ambientHeard || "").trim();
    const reply = String(this.replyText || "").trim();
    if (!prompt && !reply) return;
    this.history = [...this.history, { prompt, reply }].slice(-MAX_HISTORY_TURNS);
    this.activePrompt = "";
    this.replyText = "";
    this.replyFinished = false;
  }

  clearHistory() {
    this.history = [];
    this.renderHistory();
  }

  renderHistory() {
    if (!this.historyCard || !this.historyList) return;
    if (!this.history.length) {
      this.historyCard.hidden = true;
      if ("innerHTML" in this.historyList) this.historyList.innerHTML = "";
      else this.historyList.replaceChildren?.();
      return;
    }
    this.historyCard.hidden = false;
    if ("innerHTML" in this.historyList) {
      this.historyList.innerHTML = this.history
        .map((turn) => {
          const promptHtml = turn.prompt
            ? `<p class="node-turn-prompt"><strong>You:</strong> ${escapeHtml(turn.prompt)}</p>`
            : "";
          const replyHtml = turn.reply
            ? `<div class="node-turn-reply fa-markdown">${renderMarkdown(turn.reply)}</div>`
            : "";
          return `<article class="node-turn">${promptHtml}${replyHtml}</article>`;
        })
        .join("");
    }
  }

  renderReplyNode() {
    if (!this.replyNode) return;
    const text = String(this.replyText || "");
    if (this.replyFinished && text && "innerHTML" in this.replyNode) {
      this.replyNode.innerHTML = renderMarkdown(text);
    } else {
      this.replyNode.textContent = text;
    }
  }

  sync() {
    this.syncPresence();
    this.render();
  }

  setReply(text, { finished = false, prompt = "" } = {}) {
    const wasBottom = nearBottom(this.middleNode);
    const nextText = String(text || "");
    if (prompt) this.activePrompt = String(prompt);
    this.replyText = nextText;
    this.replyFinished = Boolean(finished && nextText.trim());
    this.renderReplyNode();
    if (wasBottom && this.middleNode && typeof this.middleNode.scrollHeight === "number") {
      this.middleNode.scrollTop = this.middleNode.scrollHeight;
    }
  }

  focusAfterTranscript() {
    if (this.sendButton && !this.sendButton.hidden && !this.sendButton.disabled) {
      this.sendButton.focus?.();
    } else if (this.heardNode && !this.heardNode.hidden) {
      this.heardNode.focus?.();
    }
  }

  syncPresence() {
    if (!this.active) return;
    if (this.state.phase === "listening") this.presence.hold("listening");
    else this.presence.release("listening");
    if (this.state.phase === "working") this.presence.hold("working");
    else this.presence.release("working");
    if (this.state.waiting > 0) this.presence.hold("waiting");
    else this.presence.release("waiting");
  }

  startTalk() {
    if (!this.active || !this.hasMicrophone() || this.needsProject()) return false;
    const prev = this.state;
    const next = nextState(prev, { type: "talkDown" });
    if (next === prev) return false;
    this.state = next;
    this.submitError = "";
    this.statusNote = "";
    this.ambientHeard = "";
    this.ambient?.setPaused(true);
    this.syncPresence();
    this.render();
    Promise.resolve(this.live?.startRecording?.()).catch(() => {
      if (this.state.phase === "listening") {
        this.activePointerId = null;
        this.spaceDown = false;
        this.handle("discard");
      }
    });
    return true;
  }

  finishTalk() {
    if (this.state.phase !== "listening") return;
    this.handle("talkUp");
    this.render(); // the state stays "listening" until the words arrive
    this.live?.stopRecording?.();
  }

  cancelTalk() {
    const hadPointer = this.activePointerId !== null;
    const hadSpace = this.spaceDown;
    this.activePointerId = null;
    this.spaceDown = false;
    if (this.state.phase === "listening") {
      this.handle("discard");
      this.live?.stopRecording?.({ discard: true });
    } else if (hadPointer || hadSpace) {
      this.live?.stopRecording?.({ discard: true });
    }
  }

  onTalkPointerDown(event) {
    if (!this.active) return;
    if (typeof event.button === "number" && event.button !== 0) return;
    const pointerId = event.pointerId ?? 0;
    if (this.activePointerId !== null) {
      // Two fingers on Talk cancels the active take so neither leaks through.
      if (pointerId !== this.activePointerId) this.cancelTalk();
      return;
    }
    if (event.isPrimary === false) return;
    if (!describe(this.state).talk || !this.hasMicrophone() || this.needsProject()) return;
    event.preventDefault?.();
    this.activePointerId = pointerId;
    if (!this.startTalk()) {
      this.activePointerId = null;
      return;
    }
    attempt(() => (event.currentTarget ?? this.talkButton)?.setPointerCapture?.(event.pointerId));
  }

  onTalkPointerUp(event) {
    if (!this.active || this.activePointerId === null) return;
    const pointerId = event.pointerId ?? 0;
    if (pointerId !== this.activePointerId) return;
    this.activePointerId = null;
    this.finishTalk();
  }

  onTalkPointerAbort(event) {
    if (!this.active || this.activePointerId === null) return;
    const pointerId = event.pointerId ?? 0;
    if (pointerId !== this.activePointerId) return;
    this.cancelTalk();
  }

  handleDocKeyDown(event) {
    if (!this.active) return;
    if ((event.code !== "Space" && event.key !== " ") || event.repeat) return;
    if (isEditable(event.target) || isOtherControl(event.target, this.talkButton)) return;
    if (this.spaceDown || this.talkButton?.disabled) return;
    if (!describe(this.state).talk || !this.hasMicrophone() || this.needsProject()) return;
    event.preventDefault?.();
    this.spaceDown = true;
    if (!this.startTalk()) this.spaceDown = false;
  }

  handleDocKeyUp(event) {
    if (!this.active || !this.spaceDown) return;
    if (event.code !== "Space" && event.key !== " ") return;
    event.preventDefault?.();
    this.spaceDown = false;
    this.finishTalk();
  }

  async onSendClick() {
    if (!this.active || this.submitting || this.needsProject()) return;
    if (this.state.phase === "heard") {
      await this.submitText(this.state.transcript, { fromText: false });
      return;
    }
    if (!this.hasMicrophone() && this.state.phase !== "offline") {
      const text = String(this.textNode?.value || "").trim();
      if (text) await this.submitText(text, { fromText: true });
    }
  }

  async submitText(text, { fromText }) {
    if (!this.active || this.submitting || this.needsProject() || this.state.phase === "offline") return;
    const clean = String(text || "").trim();
    if (!clean) return;
    if (!fromText && this.state.phase !== "heard") return;

    this.submitting = true;
    this.submitError = "";
    this.statusNote = "";
    this.pictureAttachedNote = "";
    this.commitCurrentTurn();
    this.activePrompt = clean;
    if (!this.ambientHeard) this.ambientHeard = "";
    const wasReady = this.state.phase === "ready";
    if (fromText) {
      if (this.textNode) this.textNode.value = "";
      this.state = nextState(this.state, { type: "runStarted" });
    } else {
      const next = nextState(this.state, { type: "send" });
      if (next === this.state) {
        this.submitting = false;
        return;
      }
      this.state = next;
    }
    this.syncPresence();
    this.render();

    try {
      await this.live.submit(clean);
    } catch (error) {
      this.submitError = error?.message ? `Could not send: ${error.message}` : "Could not send. Try again.";
      if (fromText) {
        if (this.textNode) this.textNode.value = clean;
        if (wasReady && this.state.phase === "working") {
          this.state = Object.freeze({ ...this.state, phase: "ready", note: "" });
        }
      } else if (this.state.phase === "offline") {
        this.state = Object.freeze({ ...this.state, returnTo: "heard", transcript: clean });
      } else {
        this.state = Object.freeze({ ...this.state, phase: "heard", transcript: clean, note: "" });
      }
    } finally {
      this.submitting = false;
      this.syncPresence();
      this.render();
    }
  }

  onStopClick() {
    if (!this.active || this.state.phase !== "working") return;
    this.live?.stopRun?.();
    this.handle("stop");
  }

  chooseProject(path) {
    const next = String(path || "");
    if (next !== this.chosenProject) {
      this.history = [];
      this.activePrompt = "";
      this.replyText = "";
      this.replyFinished = false;
      this.ambientHeard = "";
    }
    this.chosenProject = next;
    this.projectPickerOpen = false;
    this.statusNote = "";
    this.live?.chooseProject?.(this.chosenProject);
    this.render();
  }

  projectLabel() {
    const selected = this.currentProject();
    if (!selected) return "Choose project";
    const list = typeof this.live?.projects === "function" ? this.live.projects() : [];
    const found = Array.isArray(list)
      ? list.find((item) => String(item.path || "") === selected)
      : null;
    if (found?.name) return String(found.name);
    const parts = selected.split("/").filter(Boolean);
    return parts[parts.length - 1] || selected;
  }

  renderProjects(showPicker) {
    if (!this.projectsNode) return;
    if (!showPicker) {
      this.projectsNode.hidden = true;
      if (this.projectsKey) {
        this.projectsKey = "";
        this.projectsNode.replaceChildren();
      }
      return;
    }
    const list = this.live.projects();
    const key = JSON.stringify(list.map((project) => [project.path, project.name]));
    this.projectsNode.hidden = false;
    if (key === this.projectsKey) return;
    this.projectsKey = key;
    const buttons = list.map((project) => {
      const button = this.document.createElement("button");
      button.type = "button";
      button.textContent = String(project.name || project.path || "Project");
      button.addEventListener("click", () => this.chooseProject(String(project.path || "")));
      return button;
    });
    this.projectsNode.replaceChildren(...buttons);
  }

  render() {
    const info = describe(this.state);
    const hasMic = this.hasMicrophone();
    const needsProj = this.needsProject();
    const offline = this.state.phase === "offline";
    const showPicker = needsProj || (this.projectPickerOpen && (this.live?.projects?.() || []).length > 0);

    let caption = info.caption;
    if (!offline) {
      if (this.state.phase === "listening" && this.activePointerId === null && !this.spaceDown) {
        caption = "Working out what you said.";
      } else if (this.transcribingAmbient && this.isConversationOpen()) {
        caption = "Working out what you said.";
      }
      if (needsProj) caption = "Choose a project to begin.";
      else if (this.submitError) caption = this.submitError;
      else if (this.statusNote) caption = this.statusNote;
      else if (this.pictureAttachedNote && this.state.phase === "ready") caption = this.pictureAttachedNote;
      else if (!hasMic && this.state.phase === "ready" && !this.state.note) {
        caption = "No microphone available. Type your message below.";
      } else if (this.handsFree && this.state.phase === "ready") {
        if (this.speakingNow) caption = "Faraday is speaking.";
        else if (this.isConversationOpen()) caption = "Listening — ask a follow-up.";
        else caption = 'Listening for "Hey Faraday" — or hold to talk.';
      }
    }

    const heardText = this.state.transcript || this.ambientHeard;
    if (this.captionNode) this.captionNode.textContent = caption;
    if (this.heardNode) {
      this.heardNode.textContent = heardText;
      this.heardNode.hidden = !heardText;
    }
    this.renderHistory();
    this.renderReplyNode();

    if (this.testVoiceButton) {
      const canSpeak = this.live?.voiceAvailable?.() === true;
      this.testVoiceButton.hidden = !canSpeak;
      this.testVoiceButton.disabled = offline;
    }
    if (this.meterNode) {
      const showMeter = this.handsFree || this.state.phase === "listening" || this.speakingNow || this.meterLevel > 0;
      this.meterNode.hidden = !showMeter;
    }

    if (this.projectPill) {
      const hasList = Array.isArray(this.live?.projects?.()) && this.live.projects().length > 0;
      this.projectPill.hidden = !hasList;
      this.projectPill.textContent = this.projectLabel();
      this.projectPill.setAttribute("aria-expanded", String(showPicker));
    }

    if (this.voiceButton) {
      const voiceOn = this.live?.voiceEnabled?.() === true;
      this.voiceButton.setAttribute("aria-pressed", String(voiceOn));
      this.voiceButton.textContent = voiceOn ? "Voice: On" : "Voice: Off";
    }

    if (this.handsFreeButton) {
      this.handsFreeButton.hidden = !hasMic;
      this.handsFreeButton.disabled = needsProj || offline || this.handsFreeBusy;
      this.handsFreeButton.setAttribute("aria-pressed", String(this.handsFree));
      this.handsFreeButton.textContent = this.handsFree ? "Hands-free: On" : "Hands-free: Off";
    }

    if (this.lookButton) {
      this.lookButton.disabled = needsProj || offline;
    }

    if (this.briefButton) {
      this.briefButton.hidden = this.live?.dayAvailable?.() !== true;
      this.briefButton.disabled = offline;
    }

    if (this.hushButton) {
      const speaking = this.speakingNow || this.live?.isSpeaking?.() === true;
      this.hushButton.hidden = !speaking;
      this.hushButton.disabled = !speaking;
    }

    if (this.talkButton) {
      // Stays on while held: a disabled button never hears the release.
      const held = this.activePointerId !== null || this.spaceDown;
      this.talkButton.disabled = !held && (!info.talk || !hasMic || needsProj);
    }
    if (this.textNode) {
      this.textNode.hidden = hasMic;
      this.textNode.disabled = needsProj || offline || this.submitting;
    }

    const hasDraft = !hasMic && Boolean(String(this.textNode?.value || "").trim());
    const showSend = info.send || !hasMic;
    if (this.sendButton) {
      this.sendButton.hidden = !showSend;
      this.sendButton.disabled = needsProj || offline || this.submitting || (!info.send && !hasDraft);
    }
    if (this.againButton) {
      this.againButton.hidden = !info.send;
      this.againButton.disabled = this.submitting;
    }
    if (this.stopButton) {
      this.stopButton.hidden = !info.stop;
      this.stopButton.disabled = !info.stop;
    }
    if (this.waitingButton) {
      this.waitingButton.hidden = !info.waiting;
      this.waitingButton.textContent = info.waiting;
    }
    this.renderProjects(showPicker);
  }
}
