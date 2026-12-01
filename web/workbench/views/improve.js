import { SETTLE_MS, trustedSendGesture } from "./outbox.js";

function node(document, tag, className = "", text = "") {
  const element = document.createElement(tag);
  if (className) element.className = className;
  element.textContent = String(text);
  return element;
}

export function trustedImproveGesture(event, button, pressed = null) {
  return trustedSendGesture(event, button, pressed);
}

export class ImproveView {
  constructor({ document, root, api, onError = () => {}, clock = () => performance.now() }) {
    this.document = document;
    this.root = root;
    this.api = api;
    this.onError = onError;
    this.clock = clock;
    this.cards = new Map();
    this.shown = "";
    this.movedAt = -Infinity;
    this.pressed = null;
    this.busy = new Set();
    this.root.addEventListener("pointerdown", (event) => this.onPointerDown(event));
    this.root.addEventListener("pointerup", (event) => this.onPress(event));
    this.root.addEventListener("keydown", (event) => this.onPress(event));
  }

  async load() {
    try {
      const payload = await this.api.get("/improve/cards");
      this.render(Array.isArray(payload?.cards) ? payload.cards : []);
      return true;
    } catch (error) {
      this.onError(error?.message || "Improvement cards could not be loaded.");
      return false;
    }
  }

  render(cards) {
    const visible = cards.filter((card) => ["ready", "applied"].includes(card?.state));
    const signature = JSON.stringify(visible);
    if (signature === this.shown && this.cards.size === visible.length) return;
    this.shown = signature;
    this.movedAt = this.clock();
    this.cards.clear();
    const articles = visible.map((card) => this.renderCard(card));
    this.root.hidden = articles.length === 0;
    this.root.replaceChildren(...articles);
  }

  renderCard(card) {
    const id = String(card.id || "");
    const article = node(this.document, "article", "improve-card");
    article.dataset.improveId = id;
    article.append(node(this.document, "h2", "", card.what || "Improvement"));
    article.append(node(this.document, "p", "", card.why || ""));
    article.append(
      node(this.document, "p", "", `Before: ${card.before}; after: ${card.after}`),
    );
    article.append(node(this.document, "p", "", `Measure: ${(card.measure || []).join(" ")}`));
    article.append(node(this.document, "p", "", `Files: ${(card.files || []).join(", ")}`));
    article.append(node(this.document, "p", "live-warning", `Risk: ${card.risk || "Not recorded"}`));
    const checks = node(this.document, "ul", "improve-checks");
    for (const check of card.checks || []) {
      checks.append(node(this.document, "li", "", Array.isArray(check) ? check.join(" ") : JSON.stringify(check)));
    }
    article.append(checks);
    const diff = node(this.document, "pre", "live-diff", card.diff || "");
    diff.setAttribute("aria-label", "Complete proposed diff");
    article.append(diff);

    const actions = node(this.document, "div", "live-actions");
    const button = (label, action) => {
      const control = node(this.document, "button", "", label);
      control.type = "button";
      control.dataset.improveAction = action;
      control.dataset.improveId = id;
      control.disabled = this.busy.has(id);
      actions.append(control);
    };
    if (card.state === "ready") {
      button("Apply", "apply");
      button("Not now", "decline");
      button("Never", "never");
    } else {
      button("Undo", "undo");
    }
    article.append(actions);
    this.cards.set(id, card);
    return article;
  }

  onPointerDown(event) {
    const button = event.target;
    this.pressed =
      event.isTrusted &&
      event.button === 0 &&
      button?.dataset?.improveAction
        ? { button, pointerId: event.pointerId }
        : null;
  }

  onPress(event) {
    const button = event.target;
    const pressed = this.pressed;
    if (event.type === "pointerup") this.pressed = null;
    if (
      !button?.dataset?.improveAction ||
      !trustedImproveGesture(event, button, pressed) ||
      this.clock() - this.movedAt < SETTLE_MS
    ) return;
    const id = String(button.dataset.improveId || "");
    const card = this.cards.get(id);
    if (!card || this.busy.has(id)) return;
    const action = button.dataset.improveAction;
    const allowed =
      (card.state === "ready" && ["apply", "decline", "never"].includes(action)) ||
      (card.state === "applied" && action === "undo");
    if (!allowed) return;
    event.preventDefault?.();
    void this.perform(id, action, card.digest);
  }

  async perform(id, action, digest) {
    this.busy.add(id);
    const paths = {
      apply: "/improve/apply",
      undo: "/improve/undo",
      decline: "/improve/decline",
      never: "/improve/never",
    };
    try {
      await this.api.post(paths[action], { id, digest });
      this.cards.delete(id);
      await this.load();
    } catch (error) {
      this.onError(error?.message || "The improvement card could not be updated.");
    } finally {
      this.busy.delete(id);
      this.shown = "";
      this.render([...this.cards.values()]);
    }
  }
}
