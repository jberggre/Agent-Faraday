/** Asks once whether a folder's own instructions should be followed. Text nodes only. */
export class TrustCard {
  constructor({ document, api }) {
    this.document = document;
    this.api = api;
    this.answers = new Map();
    this.currentProject = "";
    this.root = document.createElement("div");
  }

  node(tag, className = "", text = "") {
    const made = this.document.createElement(tag);
    if (className) made.className = className;
    if (text) made.textContent = text;
    return made;
  }

  attach(mount, project) {
    if (!mount) return;
    if (this.root.parentNode !== mount) mount.append(this.root);
    const target = String(project || "");
    this.currentProject = target;
    if (!target) return this.root.replaceChildren();
    if (this.answers.has(target)) return this.show(target);
    this.root.replaceChildren();
    this.answers.set(target, null);
    void this.load(target);
  }

  async load(project) {
    try {
      this.answers.set(project, await this.api.get("/workbench/projects/instructions", { project }));
    } catch {
      // Not knowing is the safe side: until it is trusted, nothing in the folder is followed.
      this.answers.delete(project);
      return;
    }
    if (this.currentProject === project) this.show(project);
  }

  show(project) {
    if (this.currentProject !== project) return;
    const about = this.answers.get(project);
    if (!about || about.trusted || !(about.files || []).length) return this.root.replaceChildren();
    const card = this.node("section", "fa-app-approval fa-app-trust-card");
    card.append(
      this.node("p", "fa-app-approval-question", "Follow this folder's own instructions?"),
      this.node("p", "fa-app-trust-why", "It came with the files below. Until you say yes they are only information. Say yes only if you know where the folder is from."),
    );
    for (const file of about.files) {
      const detail = this.node("details");
      detail.append(this.node("summary", "", file.name), this.node("pre", "fa-app-approval-detail", file.text));
      card.append(detail);
    }
    const actions = this.node("div", "fa-app-approval-actions");
    const yes = this.node("button", "fa-app-primary", "Yes, follow them");
    const no = this.node("button", "fa-app-secondary", "Not now");
    yes.type = no.type = "button";
    yes.addEventListener("click", async () => {
      yes.disabled = true;
      try {
        this.answers.set(project, await this.api.post("/workbench/projects/trust", { project, digest: about.digest }));
        this.show(project);
      } catch (error) {
        this.answers.delete(project);
        card.append(this.node("p", "fa-app-error", error?.message || "That did not work."));
        yes.disabled = false;
      }
    });
    no.addEventListener("click", () => {
      this.answers.set(project, { ...about, files: [] });
      this.show(project);
    });
    actions.append(yes, no);
    card.append(actions);
    this.root.replaceChildren(card);
  }
}
