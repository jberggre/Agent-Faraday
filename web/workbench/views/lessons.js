/** What Faraday learned from past runs, shown on the Dashboard Overview. Built with text nodes only. */

const FRESH_MS = 30_000;

const VERDICTS = {
  helped: "Helped",
  no_effect: "Made no difference",
  hurt: "Made it worse",
};

const OUTCOMES = {
  kept: "You kept it",
  undone: "You undid it",
  refused: "You said never",
};

function folderName(project) {
  const parts = String(project || "").split(/[\\/]+/).filter(Boolean);
  return parts.length ? parts[parts.length - 1] : "";
}

function resultSentence(lesson) {
  const verdict = VERDICTS[lesson?.verdict] || String(lesson?.verdict || "");
  const parts = [];
  if (verdict) parts.push(verdict);
  if (
    typeof lesson?.before === "number" && Number.isFinite(lesson.before)
    && typeof lesson?.after === "number" && Number.isFinite(lesson.after)
  ) {
    parts.push(`(${lesson.before} to ${lesson.after})`);
  }
  if (lesson?.verdict !== "helped" && lesson?.reason) {
    parts.push(`(${String(lesson.reason)})`);
  }
  return parts.join(" ");
}

export class LessonsView {
  constructor({ document, api, clock = () => performance.now() }) {
    this.document = document;
    this.api = api;
    this.clock = clock;
    this.lessons = [];
    this.loadError = "";
    this.armed = null;
    this.armedButton = null;
    this.loadedAt = -Infinity;
    this.loadSeq = 0;
    this.root = this.node("div", "fa-app-lessons");
  }

  node(tag, className = "", text = "") {
    const made = this.document.createElement(tag);
    if (className) made.className = className;
    if (text) made.textContent = text;
    return made;
  }

  attach(mount) {
    if (!mount) return;
    if (this.root.parentNode === mount) return;
    // The App redraws often: keep what is shown, and never swap it under a half-pressed Forget.
    mount.append(this.root);
    if (this.armed && this.clock() - this.armedAt >= FRESH_MS) this.disarm();
    if (this.armed || this.clock() - this.loadedAt < FRESH_MS) return;
    this.loadedAt = this.clock();
    void this.load();
  }

  async load() {
    const seq = ++this.loadSeq;
    try {
      const payload = await this.api.get("/improve/lessons");
      if (seq !== this.loadSeq) return;
      if (payload?.ok === false) throw new Error(payload.reason || payload.error || "Could not read lessons.");
      this.lessons = Array.isArray(payload?.lessons) ? [...payload.lessons] : [];
      this.loadError = "";
    } catch (error) {
      if (seq !== this.loadSeq) return;
      this.lessons = [];
      this.loadError = error?.message || "Could not read lessons.";
    }
    this.show();
  }

  disarm() {
    if (this.armedButton) this.armedButton.textContent = "Forget";
    this.armed = null;
    this.armedButton = null;
  }

  show() {
    this.disarm();
    if (!this.lessons.length) return this.root.replaceChildren();
    const list = this.node("div", "fa-app-lesson-list");
    for (const lesson of this.lessons) list.append(this.card(lesson));
    this.root.replaceChildren(this.node("h2", "fa-app-lesson-heading", "What Faraday learned"), list);
  }

  card(lesson) {
    const box = this.node("article", "fa-app-lesson");
    box.append(this.node("p", "fa-app-lesson-tried", String(lesson?.tried || "")));
    const result = resultSentence(lesson);
    if (result) box.append(this.node("p", "fa-app-lesson-result", result));
    const times = Number(lesson?.times);
    const meta = [
      OUTCOMES[lesson?.outcome] || "",
      folderName(lesson?.project),
      String(lesson?.last_at || "").slice(0, 10),
      Number.isFinite(times) && times > 1 ? `${times} times` : "",
    ].filter(Boolean).join(" · ");
    if (meta) box.append(this.node("p", "fa-app-lesson-meta", meta));

    const actions = this.node("div", "fa-app-lesson-actions");
    const forget = this.node("button", "fa-app-secondary fa-app-lesson-forget", "Forget");
    forget.type = "button";
    let errorLine = null;
    forget.addEventListener("click", async () => {
      if (this.armed !== lesson) {
        this.disarm();
        this.armed = lesson;
        this.armedAt = this.clock();
        this.armedButton = forget;
        forget.textContent = "Press again to forget";
        return;
      }
      forget.disabled = true;
      try {
        const reply = await this.api.post("/improve/lessons/forget", { id: lesson?.id });
        if (reply?.ok === false) throw new Error(reply.reason || "Could not forget this lesson.");
        this.lessons = this.lessons.filter((item) => item !== lesson);
        this.show();
      } catch (error) {
        const message = error?.message || "Could not forget this lesson.";
        if (errorLine) errorLine.textContent = message;
        else {
          errorLine = this.node("p", "fa-app-error", message);
          box.append(errorLine);
        }
        forget.disabled = false;
      }
    });
    actions.append(forget);
    box.append(actions);
    return box;
  }
}
