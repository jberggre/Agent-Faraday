/**
 * Compact onboarding mascot tutor component for the Faraday workbench.
 * Uses only createElement + textContent (no innerHTML) and degrades cleanly
 * to particle ASCII art when Canvas/2D rendering is unavailable.
 */

import { escapeAttr } from "../ui.js";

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

const ORB_GRADIENTS = Object.freeze({
  nebula: "radial-gradient(circle at 48% 48%, rgba(255,176,102,0.28), rgba(56,189,248,0.18) 54%, #05070e 95%)",
  buddy: "radial-gradient(circle at 48% 48%, rgba(255,146,51,0.28), rgba(59,158,255,0.2) 54%, #05070e 95%)",
  vesper: "radial-gradient(circle at 48% 48%, rgba(99,230,255,0.24), rgba(168,85,247,0.18) 54%, #05070e 95%)",
});

const FALLBACK_ASCII = Object.freeze({
  nebula: [
    "  . * .--===-. *  ",
    " * .=/ .*@Oo*. \\. ",
    " .=( ( ( (O) ) )= ",
    " * .\\  `*o@*' /.  ",
    "  . + `--===-` .  ",
  ].join("\n"),
  buddy: [
    "   . * _/\\_/\\_ *  ",
    "  * /  (o) (o) \\  ",
    "   |    .-^-.   | ",
    "  * \\   \\___/  /  ",
    "   . `-=======-`  ",
  ].join("\n"),
  vesper: [
    "   /\\   . * .  /\\ ",
    "  (  \\_/-----\\_/  )",
    "   \\ (O)  v  (O) / ",
    "  * \\   /___\\   / ",
    "   . `--=*=*=--`  ",
  ].join("\n"),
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

/**
 * Floating/docked tutor widget pairing a compact mascot avatar with contextual hints.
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
    this.avatarWrap = null;
    this.canvas = null;
    this.orb = null;
    this.bubble = null;
    this.titleEl = null;
    this.mascotEl = null;
    this.bodyEl = null;
    this.learnBtn = null;
    this.dismissBtn = null;
    this.pauseBtn = null;

    this.face = null;
    this.facePromise = null;
    this.faceFailed = false;
    this.frameId = 0;
    this.destroyed = false;
    this.currentTip = null;
    this.state = {
      enabled: false,
      mascot: "nebula",
      reducedMotion: false,
      tipId: "",
      open: true,
      mood: "pleased",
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

    const avatarWrap = this.doc.createElement("div");
    avatarWrap.className = "fa-tutor-avatar";

    const canvas = this.doc.createElement("canvas");
    canvas.className = "fa-tutor-canvas";
    canvas.width = 120;
    canvas.height = 120;
    canvas.setAttribute?.("width", "120");
    canvas.setAttribute?.("height", "120");
    canvas.setAttribute?.("aria-hidden", "true");
    if (canvas.style) {
      canvas.style.width = "100%";
      canvas.style.height = "100%";
    }
    setDisplay(canvas, false);

    const orb = this.doc.createElement("pre");
    orb.className = "fa-tutor-orb fa-tutor-ascii-orb";
    orb.setAttribute?.("aria-hidden", "true");
    orb.textContent = FALLBACK_ASCII.nebula;
    if (orb.style) {
      orb.style.width = "100%";
      orb.style.height = "100%";
      orb.style.background = ORB_GRADIENTS.nebula;
      orb.style.flexShrink = "0";
    }

    avatarWrap.appendChild(canvas);
    avatarWrap.appendChild(orb);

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

    root.appendChild(avatarWrap);
    root.appendChild(bubble);

    this.el = root;
    this.avatarWrap = avatarWrap;
    this.canvas = canvas;
    this.orb = orb;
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

  #canUseCanvas() {
    if (typeof globalThis.HTMLCanvasElement === "undefined") return false;
    if (!this.canvas || typeof this.canvas.getContext !== "function") return false;
    try {
      return Boolean(this.canvas.getContext("2d"));
    } catch {
      return false;
    }
  }

  #applyFallbackOrb() {
    setDisplay(this.canvas, false);
    setDisplay(this.orb, true);
    if (this.orb) {
      this.orb.textContent = FALLBACK_ASCII[this.state.mascot] || FALLBACK_ASCII.nebula;
      if (this.orb.style) {
        this.orb.style.background = ORB_GRADIENTS[this.state.mascot] || ORB_GRADIENTS.nebula;
      }
    }
  }

  #syncFaceState() {
    if (!this.face) return;
    try {
      this.face.reducedMotion = Boolean(this.state.reducedMotion);
      this.face.setPersona?.(this.state.mascot);
      this.face.setMood?.(this.state.mood);
      setDisplay(this.orb, false);
      setDisplay(this.canvas, true);
      if (this.state.enabled && this.currentTip) {
        this.face.resize?.();
        this.face.resume?.();
      } else {
        this.face.pause?.();
      }
    } catch {
      this.faceFailed = true;
      this.#applyFallbackOrb();
    }
  }

  #ensureFace() {
    if (this.destroyed || this.face || this.facePromise || this.faceFailed) return;
    if (!this.#canUseCanvas()) {
      this.#applyFallbackOrb();
      return;
    }
    this.facePromise = (async () => {
      try {
        const mod = await import("../live/nebula-face.js");
        if (this.destroyed || !mod?.NebulaFace) return;
        const face = new mod.NebulaFace(this.canvas, {
          reducedMotion: Boolean(this.state.reducedMotion),
          autostart: true,
          persist: false,
          persona: this.state.mascot,
          fontPx: 4.1,
          minCellW: 2.5,
          minCellH: 4.2,
        });
        if (this.destroyed) {
          face.destroy?.();
          return;
        }
        this.face = face;
        this.#syncFaceState();
      } catch {
        this.faceFailed = true;
        this.#applyFallbackOrb();
      } finally {
        this.facePromise = null;
      }
    })();
  }

  /**
   * Attaches the tutor element into a parent DOM node.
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
   * Updates visibility, active mascot, motion preference, and current tip.
   * @param {{
   *   enabled?: boolean,
   *   mascot?: string,
   *   reducedMotion?: boolean,
   *   tipId?: string,
   *   open?: boolean,
   *   mood?: string,
   * }} [next]
   */
  update({
    enabled = false,
    mascot = "nebula",
    reducedMotion = false,
    tipId = "",
    open = true,
    mood = "pleased",
  } = {}) {
    if (this.destroyed) return;
    if (!this.el) this.#build();

    const mascotMeta = MASCOTS[String(mascot || "")] || MASCOTS.nebula;
    const tip = tipId ? TUTOR_TIPS[String(tipId)] || null : null;
    const isVisible = Boolean(enabled && tip);

    this.state = {
      enabled: Boolean(enabled),
      mascot: mascotMeta.id,
      reducedMotion: Boolean(reducedMotion),
      tipId: tip ? tip.id : "",
      open: open !== false,
      mood: String(mood || "pleased"),
    };
    this.currentTip = isVisible ? tip : null;

    if (!this.el) return;

    if (!isVisible) {
      setDisplay(this.el, false);
      this.el.setAttribute?.("aria-hidden", "true");
      this.face?.pause?.();
      return;
    }

    setDisplay(this.el, true);
    this.el.removeAttribute?.("aria-hidden");
    this.el.setAttribute?.("data-mascot", mascotMeta.id);
    this.el.setAttribute?.("data-tip-id", tip.id);

    this.titleEl.textContent = tip.title;
    this.mascotEl.textContent = mascotMeta.name;
    this.bodyEl.textContent = tip.body;
    setDisplay(this.bubble, this.state.open);

    if (this.face) {
      this.#syncFaceState();
    } else {
      this.#applyFallbackOrb();
      this.#ensureFace();
    }
  }

  /**
   * Cancels animation frames, removes event listeners, and detaches from the DOM.
   */
  destroy() {
    if (this.destroyed) return;
    this.destroyed = true;
    if (this.frameId) {
      globalThis.cancelAnimationFrame?.(this.frameId);
      this.frameId = 0;
    }
    try {
      this.face?.destroy?.();
    } catch {
      // Ignore renderer teardown failures.
    }
    this.face = null;
    this.facePromise = null;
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
