const DEFAULT_IDLE_MS = 120_000;
const SWALLOW_WINDOW_MS = 2_000;
const POINTER_FOLLOWUPS = new Set(["mousedown", "pointerup", "pointercancel", "mouseup", "touchend", "click"]);

function swallow(event) {
  event.preventDefault?.();
  event.stopPropagation?.();
  event.stopImmediatePropagation?.();
}

/** Tracks idle dimming, waking gesture capture, holds, and screen wake lock. */
export class Presence {
  constructor({
    document: doc = globalThis.document,
    navigator: nav = globalThis.navigator,
    clock = () => Date.now(),
    setTimer = (fn, ms) => globalThis.setTimeout(fn, ms),
    clearTimer = (id) => globalThis.clearTimeout(id),
    idleMs = DEFAULT_IDLE_MS,
    onDim = null,
    onWake = null,
    onHidden = null,
  } = {}) {
    this.document = doc;
    this.navigator = nav;
    this.clock = clock;
    this.setTimer = setTimer;
    this.clearTimer = clearTimer;
    this.idleMs = idleMs;
    this.onDim = onDim;
    this.onWake = onWake;
    this.onHidden = onHidden;
    this.active = false;
    this.dimmed = false;
    this.holds = new Set();
    this.timerId = null;
    this.wakeLock = null;
    this.wakeLockPending = false;
    this.swallowPointer = null;
    this.swallowKey = null;

    this.handlePointer = (event) => this.onPointerEvent(event);
    this.handleKey = (event) => this.onKeyEvent(event);
    this.handleVisibility = () => this.onVisibilityChange();
  }

  start() {
    if (this.active) return;
    this.active = true;
    this.dimmed = false;
    this.swallowPointer = null;
    this.swallowKey = null;
    this.attachListeners();
    this.resetTimer();
    void this.requestWakeLock();
  }

  stop() {
    if (!this.active) return;
    this.active = false;
    this.dimmed = false;
    this.swallowPointer = null;
    this.swallowKey = null;
    this.clearIdleTimer();
    this.detachListeners();
    void this.releaseWakeLock();
  }

  touch() {
    if (!this.active) return;
    if (this.dimmed) {
      this.wake();
      return;
    }
    this.resetTimer();
  }

  hold(reason) {
    const key = String(reason || "");
    if (!key) return;
    this.holds.add(key);
    if (this.active && this.dimmed) this.wake();
  }

  release(reason) {
    this.holds.delete(String(reason || ""));
    if (this.active && !this.dimmed && this.holds.size === 0 && !this.document?.hidden) {
      this.resetTimer();
    }
  }

  attachListeners() {
    const doc = this.document;
    if (!doc?.addEventListener) return;
    for (const type of ["pointerdown", "pointerup", "pointercancel", "mousedown", "mouseup", "touchend", "click"]) {
      doc.addEventListener(type, this.handlePointer, { capture: true });
    }
    for (const type of ["keydown", "keyup"]) {
      doc.addEventListener(type, this.handleKey, { capture: true });
    }
    doc.addEventListener("visibilitychange", this.handleVisibility, false);
  }

  detachListeners() {
    const doc = this.document;
    if (!doc?.removeEventListener) return;
    for (const type of ["pointerdown", "pointerup", "pointercancel", "mousedown", "mouseup", "touchend", "click"]) {
      doc.removeEventListener(type, this.handlePointer, { capture: true });
    }
    for (const type of ["keydown", "keyup"]) {
      doc.removeEventListener(type, this.handleKey, { capture: true });
    }
    doc.removeEventListener("visibilitychange", this.handleVisibility, false);
  }

  clearIdleTimer() {
    if (this.timerId === null) return;
    this.clearTimer(this.timerId);
    this.timerId = null;
  }

  resetTimer() {
    this.clearIdleTimer();
    if (!this.active || this.dimmed || this.document?.hidden) return;
    this.timerId = this.setTimer(() => {
      this.timerId = null;
      this.dim();
    }, this.idleMs);
  }

  dim() {
    if (!this.active || this.dimmed || this.holds.size > 0 || this.document?.hidden) return;
    this.dimmed = true;
    this.clearIdleTimer();
    this.onDim?.();
  }

  wake() {
    if (!this.dimmed) return;
    this.dimmed = false;
    this.resetTimer();
    this.onWake?.();
  }

  onPointerEvent(event) {
    if (!this.active || !event) return;
    const type = String(event.type || "");
    const now = this.clock();

    if (this.dimmed) {
      swallow(event);
      this.swallowKey = null;
      this.swallowPointer = { pointerId: event.pointerId ?? null, until: now + SWALLOW_WINDOW_MS };
      this.wake();
      return;
    }

    if (type === "pointerdown") {
      // A fresh press starts a new gesture, even if an earlier wake never fired click.
      this.swallowPointer = null;
      this.swallowKey = null;
      this.touch();
      return;
    }

    if (this.swallowPointer && POINTER_FOLLOWUPS.has(type)) {
      if (now > this.swallowPointer.until) {
        this.swallowPointer = null;
        return;
      }
      if (
        type === "pointerup" &&
        this.swallowPointer.pointerId !== null &&
        event.pointerId !== undefined &&
        event.pointerId !== this.swallowPointer.pointerId
      ) {
        return;
      }
      swallow(event);
      if (type === "click" || type === "pointercancel") this.swallowPointer = null;
      return;
    }

    if (this.swallowKey && type === "click") {
      if (now <= this.swallowKey.until) swallow(event);
      this.swallowKey = null;
    }
  }

  onKeyEvent(event) {
    if (!this.active || !event) return;
    const type = String(event.type || "");
    const now = this.clock();

    if (this.dimmed) {
      swallow(event);
      this.swallowPointer = null;
      this.swallowKey = { key: event.key, code: event.code, until: now + SWALLOW_WINDOW_MS };
      this.wake();
      return;
    }

    if (type === "keydown" && event.repeat && this.swallowKey?.code === event.code) {
      this.swallowKey.until = now + SWALLOW_WINDOW_MS; // still held from the waking press
      swallow(event);
      return;
    }

    if (type === "keydown") {
      this.swallowKey = null;
      this.swallowPointer = null;
      this.touch();
      return;
    }

    if (type === "keyup" && this.swallowKey) {
      if (now > this.swallowKey.until) {
        this.swallowKey = null;
        return;
      }
      swallow(event);
    }
  }

  onVisibilityChange() {
    if (!this.active) return;
    if (this.document?.hidden) {
      this.clearIdleTimer();
      void this.releaseWakeLock();
      this.onHidden?.();
      return;
    }
    this.resetTimer();
    void this.requestWakeLock();
  }

  async requestWakeLock() {
    if (!this.active || this.document?.hidden || this.wakeLock || this.wakeLockPending) return;
    const request = this.navigator?.wakeLock?.request;
    if (typeof request !== "function") return;
    this.wakeLockPending = true;
    try {
      const lock = await request.call(this.navigator.wakeLock, "screen");
      if (!this.active || this.document?.hidden) {
        try {
          await lock?.release?.();
        } catch {}
        return;
      }
      this.wakeLock = lock || null;
      lock?.addEventListener?.("release", () => {
        if (this.wakeLock === lock) this.wakeLock = null;
      });
    } catch {
      // Missing or refused wake lock must not fail node mode.
    } finally {
      this.wakeLockPending = false;
    }
  }

  async releaseWakeLock() {
    const lock = this.wakeLock;
    this.wakeLock = null;
    if (!lock?.release) return;
    try {
      await lock.release();
    } catch {}
  }
}
