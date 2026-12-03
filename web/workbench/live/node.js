import { INITIAL, describe, nextState } from "./node-state.js";
import { Presence } from "./presence.js";

const STORAGE_KEY = "faraday-node-mode";
const NORMAL_FPS = 30;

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
  } = {}) {
    this.document = doc;
    this.live = live;
    this.clock = clock;
    this.storage = storage;
    this.location = location;
    this.reducedMotion = Boolean(globalThis.matchMedia?.("(prefers-reduced-motion: reduce)")?.matches);
    this.active = false;
    this.state = INITIAL;
    this.chosenProject = "";
    this.replyText = "";
    this.submitError = "";
    this.submitting = false;
    this.activePointerId = null;
    this.spaceDown = false;
    this.projectsKey = "";

    this.root = doc.querySelector("#node-view");
    this.talkButton = doc.querySelector("#node-talk");
    this.stopButton = doc.querySelector("#node-stop");
    this.sendButton = doc.querySelector("#node-send");
    this.againButton = doc.querySelector("#node-again");
    this.leaveButton = doc.querySelector("#node-leave");
    this.waitingButton = doc.querySelector("#node-waiting");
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
    this.talkButton?.addEventListener("pointerleave", (event) => this.onTalkPointerAbort(event));

    this.sendButton?.addEventListener("click", () => void this.onSendClick());
    this.againButton?.addEventListener("click", () => this.handle("discard"));
    this.stopButton?.addEventListener("click", () => this.onStopClick());
    this.waitingButton?.addEventListener("click", () => this.live?.openApprovals?.());
    this.leaveButton?.addEventListener("click", () => this.leave());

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
    }
    this.syncPresence();
    this.render();
  }

  leave() {
    if (!this.active) return;
    this.cancelTalk();
    this.active = false;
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
    this.cancelTalk();
    this.presence.stop();
    this.document?.removeEventListener?.("pointerup", this.onDocPointerUp);
    this.document?.removeEventListener?.("pointercancel", this.onDocPointerAbort);
    this.document?.removeEventListener?.("keydown", this.onDocKeyDown);
    this.document?.removeEventListener?.("keyup", this.onDocKeyUp);
    globalThis.removeEventListener?.("blur", this.onWindowBlur);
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
      if (type !== "offline" && type !== "online") this.submitError = "";
    }
    this.syncPresence();
    this.render();
    if (prev.phase !== "heard" && next.phase === "heard") {
      this.focusAfterTranscript();
    }
    return this.state;
  }

  sync() {
    this.syncPresence();
    this.render();
  }

  setReply(text) {
    this.replyText = String(text || "");
    if (this.replyNode) this.replyNode.textContent = this.replyText;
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
    if (!this.startTalk()) this.activePointerId = null;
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
    this.chosenProject = String(path || "");
    this.live?.chooseProject?.(this.chosenProject);
    this.render();
  }

  renderProjects(needsProj) {
    if (!this.projectsNode) return;
    if (!needsProj) {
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

    let caption = info.caption;
    if (!offline) {
      if (this.state.phase === "listening" && this.activePointerId === null && !this.spaceDown) {
        caption = "Working out what you said.";
      }
      if (needsProj) caption = "Choose a project to begin.";
      else if (this.submitError) caption = this.submitError;
      else if (!hasMic && this.state.phase === "ready" && !this.state.note) {
        caption = "No microphone available. Type your message below.";
      }
    }

    if (this.captionNode) this.captionNode.textContent = caption;
    if (this.heardNode) {
      this.heardNode.textContent = this.state.transcript;
      this.heardNode.hidden = !this.state.transcript;
    }
    if (this.replyNode) this.replyNode.textContent = this.replyText;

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
    const showSend = info.send || (hasDraft && !needsProj && !offline);
    if (this.sendButton) {
      this.sendButton.hidden = !showSend;
      this.sendButton.disabled = !showSend || needsProj || offline || this.submitting;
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
    this.renderProjects(needsProj);
  }
}
