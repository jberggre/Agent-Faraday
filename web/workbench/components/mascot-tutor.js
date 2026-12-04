/**
 * The mascot tutor: tips in context from the active persona.
 *
 * The mascot itself is the roaming particle ASCII canvas in mascot-roamer.js.
 * This class owns the tip bubble beside it. With helpers on, a tip shows in free
 * space next to the mascot; with helpers off the mascot roams silently and no
 * bubble ever appears. Uses only createElement + textContent (no innerHTML).
 */

import { escapeAttr } from "../ui.js";
import { MascotRoamer } from "./mascot-roamer.js";

export const MASCOTS = Object.freeze({
  nebula: Object.freeze({
    id: "nebula",
    name: "Helix Nebula",
    tagline: "Calm cosmic guide",
  }),
  buddy: Object.freeze({
    id: "buddy",
    name: "Buddy",
    tagline: "Playful workshop buddy",
  }),
  vesper: Object.freeze({
    id: "vesper",
    name: "Vesper",
    tagline: "Quiet night owl",
  }),
});

export const TUTOR_TIPS = Object.freeze({
  welcome_done: Object.freeze({
    id: "welcome_done",
    title: "You're ready to build",
    body: "Type anything you'd like to make below — no coding needed.",
    learnPrompt: "What kinds of things can you help me build?",
  }),
  first_tools: Object.freeze({
    id: "first_tools",
    title: "Behind-the-scenes steps",
    body: "Click that 'Used tools' pill anytime to peek at which files Faraday read or updated.",
    learnPrompt: "Explain in simple terms what tools you just used.",
  }),
  preview_ready: Object.freeze({
    id: "preview_ready",
    title: "Live preview is open",
    body: "As Faraday builds your site, you can see and click around it right here on the right.",
    learnPrompt: "How can I change colors, text, or layout on this page?",
  }),
  first_approval: Object.freeze({
    id: "first_approval",
    title: "You're always in control",
    body: "Faraday asks before editing files or running checks. You can click 'View technical details' anytime you're curious.",
    learnPrompt: "What happens when I click Allow?",
  }),
  first_connection: Object.freeze({
    id: "first_connection",
    title: "Connected assistants & memory",
    body: "Once you link tools like Gemini or Claude, Faraday can share your style and ask them for help.",
    learnPrompt: "How does Faraday work with other AI assistants?",
  }),
});

export function renderMascotPreview(mascot) {
  const id = typeof mascot === "string" ? mascot : mascot?.id || "nebula";
  return `<span class="fa-mascot-preview" aria-hidden="true"><canvas class="fa-mascot-canvas" data-mascot-canvas="${escapeAttr(id)}" width="80" height="80"></canvas></span>`;
}

function noop() {}

function setDisplay(node, shown) {
  if (!node) return;
  node.hidden = !shown;
  if (node.style) node.style.display = shown ? "" : "none";
}

const BUBBLE_SIZE = { width: 268, height: 168 };

/**
 * The tip bubble and the roaming mascot it speaks for.
 */
export class MascotTutor {
  /**
   * @param {{
   *   document?: Document,
   *   onLearnMore?: (tip: typeof TUTOR_TIPS[keyof typeof TUTOR_TIPS]) => void,
   *   onDismiss?: (tipId: string) => void,
   *   onPause?: (tipId: string) => void,
   * }} [options]
   */
  constructor({
    document = globalThis.document,
    onLearnMore = noop,
    onDismiss = noop,
    onPause = noop,
  } = {}) {
    this.doc = document || null;
    this.onLearnMore = typeof onLearnMore === "function" ? onLearnMore : noop;
    this.onDismiss = typeof onDismiss === "function" ? onDismiss : noop;
    this.onPause = typeof onPause === "function" ? onPause : noop;

    this.el = null;
    this.bubble = null;
    this.titleEl = null;
    this.mascotEl = null;
    this.bodyEl = null;
    this.learnBtn = null;
    this.dismissBtn = null;
    this.pauseBtn = null;

    this.roamer = new MascotRoamer({ document: this.doc });
    this.destroyed = false;
    this.currentTip = null;
    this.state = {
      enabled: false,
      mascot: "nebula",
      reducedMotion: false,
      tipId: "",
      open: true,
      mood: "pleased",
      shown: true,
    };

    this.#handleLearn = () => {
      if (this.currentTip) this.onLearnMore(this.currentTip);
    };
    this.#handleDismiss = () => {
      this.onDismiss(this.currentTip?.id || this.state.tipId || "");
    };
    this.#handlePause = () => {
      this.onPause(this.currentTip?.id || this.state.tipId || "");
    };
  }

  #handleLearn;
  #handleDismiss;
  #handlePause;

  #build() {
    if (this.el || !this.doc?.createElement) return;

    const root = this.doc.createElement("section");
    root.className = "fa-tutor";
    root.setAttribute?.("aria-label", "Faraday tutor");
    root.hidden = true;
    if (root.style) root.style.display = "none";

    const bubble = this.doc.createElement("div");
    bubble.className = "fa-tutor-bubble";

    const head = this.doc.createElement("div");
    head.className = "fa-tutor-head";

    const titleEl = this.doc.createElement("strong");
    titleEl.className = "fa-tutor-title";

    const mascotEl = this.doc.createElement("span");
    mascotEl.className = "fa-tutor-mascot";

    head.appendChild(titleEl);
    head.appendChild(mascotEl);

    const bodyEl = this.doc.createElement("p");
    bodyEl.className = "fa-tutor-body";

    const actions = this.doc.createElement("div");
    actions.className = "fa-tutor-actions";

    const learnBtn = this.#makeButton("Tell me more", "fa-tutor-btn fa-tutor-btn--primary", "tutor-learn", this.#handleLearn);
    const dismissBtn = this.#makeButton("Got it", "fa-tutor-btn", "tutor-dismiss", this.#handleDismiss);
    const pauseBtn = this.#makeButton("Pause hints", "fa-tutor-btn fa-tutor-btn--quiet", "tutor-pause", this.#handlePause);

    actions.appendChild(learnBtn);
    actions.appendChild(dismissBtn);
    actions.appendChild(pauseBtn);

    bubble.appendChild(head);
    bubble.appendChild(bodyEl);
    bubble.appendChild(actions);
    root.appendChild(bubble);

    this.el = root;
    this.bubble = bubble;
    this.titleEl = titleEl;
    this.mascotEl = mascotEl;
    this.bodyEl = bodyEl;
    this.learnBtn = learnBtn;
    this.dismissBtn = dismissBtn;
    this.pauseBtn = pauseBtn;
  }

  #makeButton(label, className, actionName, handler) {
    const btn = this.doc.createElement("button");
    btn.type = "button";
    btn.className = className;
    btn.textContent = label;
    btn.setAttribute?.("data-action", actionName);
    btn.addEventListener?.("click", handler);
    return btn;
  }

  /** Put the bubble in free space next to the mascot, never over a control. */
  #placeBubble() {
    if (!this.el || !this.roamer.canvas) return true;
    const size = {
      width: this.el.offsetWidth || BUBBLE_SIZE.width,
      height: this.el.offsetHeight || BUBBLE_SIZE.height,
    };
    const spot = this.roamer.freeBoxFor(size);
    if (!spot) return false;
    if (this.el.style) {
      this.el.style.left = `${Math.round(spot.x)}px`;
      this.el.style.top = `${Math.round(spot.y)}px`;
    }
    return true;
  }

  /**
   * Attaches the tip bubble into a parent DOM node.
   * @param {Element | null | undefined} mount
   */
  attach(mount) {
    if (this.destroyed || !mount) return;
    if (!this.el) this.#build();
    if (!this.el) return;
    if (this.el.parentNode !== mount) {
      mount.appendChild(this.el);
    }
  }

  /**
   * Updates the mascot, the motion preference and the current tip.
   *
   * `enabled` is the helpers switch. On, a tip may speak; off, the mascot roams
   * silently and nothing pops up. `shown` hides the mascot altogether (a dialog
   * is open).
   * @param {{
   *   enabled?: boolean,
   *   mascot?: string,
   *   reducedMotion?: boolean,
   *   tipId?: string,
   *   open?: boolean,
   *   mood?: string,
   *   shown?: boolean,
   * }} [next]
   */
  update({
    enabled = false,
    mascot = "nebula",
    reducedMotion = false,
    tipId = "",
    open = true,
    mood = "pleased",
    shown = true,
  } = {}) {
    if (this.destroyed) return;
    if (!this.el) this.#build();

    const mascotMeta = MASCOTS[String(mascot || "")] || MASCOTS.nebula;
    const tip = tipId ? TUTOR_TIPS[String(tipId)] || null : null;
    const isVisible = Boolean(enabled && tip && shown);

    this.state = {
      enabled: Boolean(enabled),
      mascot: mascotMeta.id,
      reducedMotion: Boolean(reducedMotion),
      tipId: tip ? tip.id : "",
      open: open !== false,
      mood: String(mood || "pleased"),
      shown: Boolean(shown),
    };
    this.currentTip = isVisible ? tip : null;

    // The mascot stays put while it is talking.
    this.roamer.update({
      mascot: mascotMeta.id,
      reducedMotion,
      shown,
      pinned: isVisible,
      ignore: this.el,
    });

    if (!this.el) return;

    if (!isVisible) {
      setDisplay(this.el, false);
      this.el.setAttribute?.("aria-hidden", "true");
      return;
    }

    this.el.setAttribute?.("data-mascot", mascotMeta.id);
    this.el.setAttribute?.("data-tip-id", tip.id);
    this.titleEl.textContent = tip.title;
    this.mascotEl.textContent = mascotMeta.name;
    this.bodyEl.textContent = tip.body;
    setDisplay(this.bubble, this.state.open);
    setDisplay(this.el, true);
    this.el.removeAttribute?.("aria-hidden");
    // No free room beside the mascot: hold the tip back rather than cover a control.
    if (!this.#placeBubble()) {
      setDisplay(this.el, false);
      this.el.setAttribute?.("aria-hidden", "true");
    }
  }

  /**
   * Cancels animation frames, removes event listeners, and detaches from the DOM.
   */
  destroy() {
    if (this.destroyed) return;
    this.destroyed = true;
    try {
      this.roamer.destroy();
    } catch {
      // Ignore renderer teardown failures.
    }
    this.learnBtn?.removeEventListener?.("click", this.#handleLearn);
    this.dismissBtn?.removeEventListener?.("click", this.#handleDismiss);
    this.pauseBtn?.removeEventListener?.("click", this.#handlePause);
    if (this.el?.remove) {
      this.el.remove();
    } else if (this.el?.parentNode?.removeChild) {
      this.el.parentNode.removeChild(this.el);
    }
    this.el = null;
  }
}
