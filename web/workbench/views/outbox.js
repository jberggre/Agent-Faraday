function textNode(document, tag, className = "", text = "") {
  const node = document.createElement(tag);
  if (className) node.className = className;
  node.textContent = String(text);
  return node;
}

/** The address, and where it is really delivered when that is written differently. */
function displayedAddress(address, delivered = {}) {
  const ascii = Object.hasOwn(delivered, address) ? String(delivered[address]) : "";
  return ascii && ascii !== String(address) ? `${address} (${ascii})` : String(address);
}

function valuesFor(draft) {
  return {
    from_address: draft.from_address || "",
    in_reply_to: draft.in_reply_to || "",
    references: draft.references || "",
    to: (draft.to || []).join(", "),
    cc: (draft.cc || []).join(", "),
    bcc: (draft.bcc || []).join(", "),
    subject: draft.subject || "",
    body: draft.body || "",
  };
}

function addresses(value) {
  return String(value || "").split(",").map((item) => item.trim()).filter(Boolean);
}

/** A press this soon after the page moved may have been meant for something else. */
export const SETTLE_MS = 800;

export function trustedSendGesture(event, button, pressed = null) {
  if (!event?.isTrusted || event.repeat || event.target !== button) return false;
  if (event.type === "pointerup") {
    return (
      event.button === 0 &&
      pressed?.button === button &&
      pressed.pointerId === event.pointerId
    );
  }
  return event.type === "keydown" && ["Enter", " ", "Spacebar"].includes(event.key);
}

const HEADINGS = {
  draft: "Mail waiting for you",
  sending: "Sending",
  failed: "Mail that was refused",
  unknown: "Mail that may have been sent",
};

export class OutboxView {
  constructor({ document, root, api, onError = () => {}, clock = () => performance.now() }) {
    this.clock = clock;
    this.shown = "";
    this.movedAt = -Infinity;
    this.document = document;
    this.root = root;
    this.api = api;
    this.onError = onError;
    this.cards = new Map();
    this.root.addEventListener("input", (event) => this.onInput(event));
    this.root.addEventListener("pointerdown", (event) => this.onPointerDown(event));
    this.root.addEventListener("pointerup", (event) => this.onSendGesture(event));
    this.root.addEventListener("keydown", (event) => this.onSendGesture(event));
    this.root.addEventListener("click", (event) => void this.onAction(event));
    this.pressedSend = null;
  }

  async load(force = false) {
    if (!force && [...this.cards.values()].some((card) => card.dirty || card.sending)) {
      return false;
    }
    try {
      const payload = await this.api.get("/outbox");
      this.render(Array.isArray(payload?.drafts) ? payload.drafts : []);
      return true;
    } catch (error) {
      this.onError(error?.message || "Drafts could not be loaded.");
      return false;
    }
  }

  render(drafts) {
    const visible = drafts.filter((draft) => draft.state !== "sent" && draft.state !== "deleted");
    // Nothing new: leave the page, and whatever the owner is pressing or reading, alone.
    const shown = JSON.stringify(visible);
    if (shown === this.shown && this.cards.size === visible.length) return;
    this.shown = shown;
    this.movedAt = this.clock();
    const articles = visible.map((draft) => this.renderDraft(draft));
    this.root.hidden = articles.length === 0;
    this.root.replaceChildren(...articles);
  }

  renderDraft(draft) {
    const article = textNode(this.document, "article", "outbox-draft");
    article.dataset.outboxDraft = String(draft.id);
    article.append(textNode(this.document, "h2", "", HEADINGS[draft.state] || "Mail"));
    article.append(textNode(this.document, "p", "", `Account: ${draft.account}`));
    const old = this.cards.get(String(draft.id));
    const values = old?.dirty ? old.values : valuesFor(draft);
    const fields = {};
    for (const [field, label, multiline] of [
      ["from_address", "From", false],
      ["to", "To", false],
      ["cc", "Cc", false],
      ["bcc", "Bcc", false],
      ["subject", "Subject", false],
      ["in_reply_to", "In-Reply-To", false],
      ["references", "References", false],
      ["body", "Body", true],
    ]) {
      const row = textNode(this.document, "label", "outbox-field");
      row.append(textNode(this.document, "span", "", label));
      const input = this.document.createElement(multiline ? "textarea" : "input");
      input.value = values[field];
      input.dataset.outboxField = field;
      input.disabled = draft.state !== "draft";
      row.append(input);
      // Set by a reply; an empty one is only clutter.
      row.hidden = !values[field] && (field === "in_reply_to" || field === "references");
      fields[field] = input;
      article.append(row);
    }

    const newAddresses = new Set((draft.new_recipients || []).map((item) => String(item).toLowerCase()));
    const recipientLines = [];
    for (const field of ["to", "cc", "bcc"]) {
      for (const address of draft[field] || []) {
        const marked = newAddresses.has(String(address).toLowerCase()) ? " - new recipient" : "";
        recipientLines.push(`${field.toUpperCase()}: ${displayedAddress(address, draft.delivered)}${marked}`);
      }
    }
    if (recipientLines.length) {
      const recipients = textNode(this.document, "p", "outbox-recipient-marks");
      recipients.textContent = recipientLines.join("\n");
      article.append(recipients);
    }
    if (draft.state === "unknown") {
      article.append(textNode(this.document, "p", "live-warning", "Delivery is unknown. Look in the Sent folder; this draft will not be sent again."));
    } else if (draft.state === "failed") {
      article.append(textNode(this.document, "p", "live-warning", String(draft.detail || "Sending was refused.")));
    }

    const actions = textNode(this.document, "div", "live-actions");
    const send = this.button("Send", "send", draft.id);
    send.disabled = draft.state !== "draft" || Boolean(old?.sending);
    const save = this.button("Save", "save", draft.id);
    save.disabled = draft.state !== "draft";
    const remove = this.button("Delete", "delete", draft.id);
    remove.disabled = draft.state === "sending";
    actions.append(send, save, remove);
    article.append(actions);

    if (draft.state === "failed") {
      const reopen = this.button("Reopen", "reopen", draft.id);
      actions.append(reopen);
    }
    this.cards.set(String(draft.id), {
      draft,
      fields,
      values,
      dirty: Boolean(old?.dirty),
      sending: false,
    });
    const card = this.cards.get(String(draft.id));
    send.disabled = draft.state !== "draft" || card.dirty || card.sending;
    save.disabled = draft.state !== "draft" || !card.dirty;
    return article;
  }

  /** On the message itself: the page's own line is often scrolled away. */
  tell(id, why) {
    this.onError(why);
    const article = Array.from(this.root.children).find((node) => node.dataset?.outboxDraft === String(id));
    if (!article) return;
    for (const old of Array.from(article.children || []).filter((node) => Boolean(node.dataset?.outboxProblem))) {
      if (typeof old.remove === "function") old.remove();
      else article.removeChild?.(old);
    }
    // The buttons stay last: they are found by their place.
    const actions = Array.from(article.children).at(-1);
    const line = textNode(this.document, "p", "live-warning", why);
    line.dataset.outboxProblem = "true";
    article.insertBefore?.(line, actions);
  }

  button(label, action, id) {
    const button = textNode(this.document, "button", "", label);
    button.type = "button";
    button.dataset.outboxAction = action;
    button.dataset.outboxId = String(id);
    return button;
  }

  onInput(event) {
    const field = event.target?.dataset?.outboxField;
    let article = event.target?.closest?.("[data-outbox-draft]") || null;
    if (!article) {
      let cur = event.target?.parentNode;
      while (cur) {
        if (cur.dataset?.outboxDraft !== undefined) {
          article = cur;
          break;
        }
        cur = cur.parentNode;
      }
    }
    const id = article?.dataset?.outboxDraft;
    const card = this.cards.get(String(id || ""));
    if (!card || !field || !Object.hasOwn(card.fields, field)) return;
    card.values[field] = event.target.value;
    card.dirty = Object.keys(card.fields).some(
      (key) => card.values[key] !== valuesFor(card.draft)[key],
    );
    const actionRow = Array.from(article.children).at(-1);
    const send = actionRow?.children?.[0];
    const save = actionRow?.children?.[1];
    if (send) send.disabled = card.dirty || card.sending;
    if (save) save.disabled = !card.dirty;
  }

  onSendGesture(event) {
    const button = event.target;
    const pressed = this.pressedSend;
    if (
      button?.dataset?.outboxAction !== "send" ||
      !trustedSendGesture(event, button, pressed)
    ) return;
    if (event.type === "pointerup") {
      this.pressedSend = null;
    }
    const card = this.cards.get(String(button.dataset.outboxId));
    if (!card || card.dirty || card.sending || card.draft.state !== "draft") return;
    if (this.clock() - this.movedAt < SETTLE_MS) return;
    event.preventDefault?.();
    void this.#send(button.dataset.outboxId);
  }

  onPointerDown(event) {
    const button = event.target;
    this.pressedSend =
      event.isTrusted &&
      event.button === 0 &&
      button?.dataset?.outboxAction === "send"
        ? { button, pointerId: event.pointerId }
        : null;
  }

  async onAction(event) {
    const button = event.target;
    const action = button?.dataset?.outboxAction;
    if (!action || action === "send" || !event.isTrusted) return;
    const id = button.dataset.outboxId;
    try {
      const card = this.cards.get(String(id));
      if (action === "save" && card?.dirty) {
        const changes = {
          ...card.values,
          to: addresses(card.values.to),
          cc: addresses(card.values.cc),
          bcc: addresses(card.values.bcc),
        };
        await this.api.post("/outbox/edit", {
          id,
          digest: card.draft.digest,
          changes,
        });
      } else if (action === "delete") {
        await this.api.post("/outbox/delete", { id });
      } else if (action === "reopen") {
        await this.api.post("/outbox/reopen", { id });
      } else {
        return;
      }
      this.cards.delete(String(id));
      await this.load();
    } catch (error) {
      this.tell(id, error?.message || "The draft could not be updated.");
    }
  }

  async #send(id) {
    const card = this.cards.get(String(id));
    if (!card || card.dirty || card.sending || card.draft.state !== "draft") return;
    card.sending = true;
    const article = Array.from(this.root.children).find((node) => node.dataset?.outboxDraft === String(id));
    const actions = Array.from(article?.children || []).at(-1);
    for (const field of Object.values(card.fields)) field.disabled = true;
    for (const button of Array.from(actions?.children || [])) button.disabled = true;
    try {
      await this.api.post("/outbox/send", { id, digest: card.draft.digest });
      this.cards.delete(String(id));
      await this.load(true);
    } catch (error) {
      const why = error?.message || "Send did not return an answer. Check the Sent folder.";
      this.shown = "";
      const refreshed = await this.load(true);
      this.tell(id, why);
      if (!refreshed) card.sending = true;
    }
  }
}
