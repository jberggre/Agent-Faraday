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
  sparky: Object.freeze({
    id: "sparky",
    name: "Sparky",
    tagline: "Playful workshop sparky",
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
    category: "app",
    title: "You're ready to build",
    body: "Type anything you'd like to make below — no coding needed.",
    learnPrompt: "What kinds of things can you help me build?",
  }),
  first_tools: Object.freeze({
    id: "first_tools",
    category: "app",
    title: "Behind-the-scenes steps",
    body: "Click that 'Used tools' pill anytime to peek at which files Faraday read or updated.",
    learnPrompt: "Explain in simple terms what tools you just used.",
  }),
  preview_ready: Object.freeze({
    id: "preview_ready",
    category: "app",
    title: "Live preview is open",
    body: "As Faraday builds your site, you can see and click around it right here on the right.",
    learnPrompt: "How can I change colors, text, or layout on this page?",
  }),
  first_approval: Object.freeze({
    id: "first_approval",
    category: "app",
    title: "You're always in control",
    body: "Faraday asks before editing files or running checks. You can click 'View technical details' anytime you're curious.",
    learnPrompt: "What happens when I click Allow?",
  }),
  first_connection: Object.freeze({
    id: "first_connection",
    category: "app",
    title: "Connected assistants & memory",
    body: "Once you link tools like Gemini or Claude, Faraday can share your style and ask them for help.",
    learnPrompt: "How does Faraday work with other AI assistants?",
  }),
  app_context_pin: Object.freeze({
    id: "app_context_pin",
    category: "app",
    title: "Attach files or notes",
    body: "Type @ in the composer or click + Context to pin files, links, or notes so Faraday keeps them in mind.",
    learnPrompt: "How do I attach files or notes to a Faraday chat?",
  }),
  app_plan_first: Object.freeze({
    id: "app_plan_first",
    category: "app",
    title: "Preview a plan first",
    body: "Turn on Plan first in the composer when you want Faraday to outline steps before touching any files.",
    learnPrompt: "When should I use Plan first in Faraday?",
  }),
  app_revert_turn: Object.freeze({
    id: "app_revert_turn",
    category: "app",
    title: "Safe undo on any turn",
    body: "Every turn that edits files can be rolled back cleanly with the Undo button on that reply.",
    learnPrompt: "How does Undo on a turn restore my files?",
  }),
  app_model_route: Object.freeze({
    id: "app_model_route",
    category: "app",
    title: "Switch models or auto-route",
    body: "Pick Auto to let Faraday choose the best helper for the job, or lock in a specific model from the picker.",
    learnPrompt: "How does Faraday decide which AI model to use?",
  }),
  app_automations: Object.freeze({
    id: "app_automations",
    category: "app",
    title: "Run tasks on a schedule",
    body: "Open Dashboard -> Automations to schedule recurring checks, backups, or summaries.",
    learnPrompt: "What kinds of tasks can I automate in Faraday?",
  }),
  app_mascot_controls: Object.freeze({
    id: "app_mascot_controls",
    category: "app",
    title: "Customize your mascot",
    body: "Switch between Nebula, Sparky, and Vesper in Settings -> Mascot tutor, or toggle us anytime from the top bar.",
    learnPrompt: "How do the Nebula, Sparky, and Vesper personas differ?",
  }),
  code_git_commits: Object.freeze({
    id: "code_git_commits",
    category: "coding",
    title: "What a Git commit does",
    body: "A commit is a named save point for your project folder, letting you compare changes or jump back safely.",
    learnPrompt: "Explain Git commits and save points in plain English.",
  }),
  code_branches: Object.freeze({
    id: "code_branches",
    category: "coding",
    title: "Why branches keep work safe",
    body: "A branch is a parallel workspace where you can try an idea without affecting your main working app.",
    learnPrompt: "How do Git branches work and when should I use one?",
  }),
  code_tests: Object.freeze({
    id: "code_tests",
    category: "coding",
    title: "Why automated tests help",
    body: "Tests act like tiny checklists that re-verify your app's behavior in seconds after every edit.",
    learnPrompt: "What are unit tests and why do developers write them?",
  }),
  code_html_css_js: Object.freeze({
    id: "code_html_css_js",
    category: "coding",
    title: "HTML, CSS, and JavaScript",
    body: "HTML is the page's skeleton, CSS controls colors and layout, and JavaScript makes buttons and animations come alive.",
    learnPrompt: "Show me how HTML, CSS, and JavaScript work together.",
  }),
  code_apis: Object.freeze({
    id: "code_apis",
    category: "coding",
    title: "How APIs connect apps",
    body: "An API is a structured menu of requests one program exposes so another program can ask for data or trigger actions.",
    learnPrompt: "Explain what a web API is with an everyday analogy.",
  }),
  code_env_secrets: Object.freeze({
    id: "code_env_secrets",
    category: "coding",
    title: "Keeping API keys out of code",
    body: "Secret keys belong in environment files outside your repository so they never leak if you share your code.",
    learnPrompt: "Why shouldn't API keys be written directly inside source files?",
  }),
  code_components: Object.freeze({
    id: "code_components",
    category: "coding",
    title: "Small reusable modules",
    body: "Splitting code into small single-purpose files makes bugs easier to spot and lets different screens share logic.",
    learnPrompt: "Why is breaking code into small modules helpful?",
  }),
  code_diffs: Object.freeze({
    id: "code_diffs",
    category: "coding",
    title: "Reading a code diff",
    body: "Green + lines show what was added and red - lines show what was removed, so you can review exact edits fast.",
    learnPrompt: "How do I read a code diff cleanly?",
  }),
});

/**
 * Picks the next periodic hint, respecting dismissed tips and alternating
 * between app tips and coding concept tips when `includeCoding` is enabled.
 */
export function pickNextPeriodicTip({ dismissedIds = [], includeCoding = false, recentIds = [] } = {}) {
  const dismissed = new Set(Array.isArray(dismissedIds) ? dismissedIds.map(String) : []);
  const recentList = Array.isArray(recentIds) ? recentIds.map(String) : [];
  const recent = new Set(recentList);

  const eligible = Object.values(TUTOR_TIPS).filter(
    (tip) => (tip.category === "app" || (includeCoding && tip.category === "coding")) && !dismissed.has(tip.id),
  );
  if (!eligible.length) return null;

  const fresh = eligible.filter((tip) => !recent.has(tip.id));
  let pool = fresh.length ? fresh : eligible;

  if (includeCoding && recentList.length) {
    const lastTip = TUTOR_TIPS[recentList[recentList.length - 1]];
    if (lastTip) {
      const wantCategory = lastTip.category === "app" ? "coding" : "app";
      const alt = pool.filter((tip) => tip.category === wantCategory);
      if (alt.length) pool = alt;
    }
  }
  return pool[0] || null;
}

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

const BUBBLE_SIZE = { width: 248, height: 158 };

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
