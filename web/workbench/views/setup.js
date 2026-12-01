/** Guided setup panel for an add-on: one step at a time, text nodes only. */

const TEST_TIMEOUT_MS = 290_000;

function connectorId(item) {
  return String(item?.id || "").replace(/^connector:/, "");
}

function isValidSetupPayload(payload) {
  if (!payload || typeof payload !== "object") return false;
  if (!Array.isArray(payload.steps) || payload.steps.length === 0) return false;
  return payload.steps.every(
    (step) => step && typeof step === "object" && typeof step.kind === "string" && step.kind.trim() !== "",
  );
}

function pickInitialStep(steps) {
  const hasSavedInput = steps.some(
    (step) => (step.kind === "key" || step.kind === "folder" || step.kind === "value") && Boolean(step.done),
  );
  if (!hasSavedInput && steps[0]?.kind === "about") return 0;
  const index = steps.findIndex((step) => step.kind !== "about" && !step.done);
  return index >= 0 ? index : Math.max(0, steps.length - 1);
}

function containsNode(root, target) {
  for (let node = target; node; node = node.parentNode) {
    if (node === root) return true;
  }
  return false;
}

function findEnabledButton(root, label) {
  for (const child of root.children || []) {
    if (child.tagName === "BUTTON" && !child.disabled && child.textContent === label) {
      return child;
    }
    const nested = findEnabledButton(child, label);
    if (nested) return nested;
  }
  return null;
}

export class SetupPanel {
  constructor({ document, api, item, onDone = () => {}, runsWhere = null, openLink = null, isBusy = null, onBusy = null }) {
    this.document = document;
    this.api = api;
    this.item = item || {};
    this.onDone = onDone;
    this.runsWhere = runsWhere;
    this.openLink = openLink;
    this.isBusy = isBusy;
    this.onBusy = onBusy;

    this.id = String(this.item?.id || "");
    this.name = String(this.item?.name || connectorId(this.item) || "");
    this.steps = [];
    this.index = -1;
    this.busy = false;
    this.loading = false;
    this.loadError = "";
    this.startSeq = 0;
    this.folderSeq = 0;
    this.inputGen = 0;
    this.folderListing = null;
    this.folderLoading = false;
    this.folderError = "";
    this.lastFolderPath = "";
    this.testResult = null;
    this.currentInput = null;
    this.titleEl = null;
    this.upBtn = null;
    this.chooseBtn = null;
    this.retryBtn = null;
    this.testBtn = null;
    this.syncControls = () => {};

    this.root = this.node("section", "fa-app-setup-panel");
    this.root.setAttribute("aria-label", `Set up ${this.name}`);
    this.bodyEl = this.node("div", "fa-app-setup-body");
    this.statusEl = this.node("p", "fa-app-setup-status");
    this.statusEl.setAttribute("role", "status");
    this.statusEl.hidden = true;
    this.root.append(this.bodyEl, this.statusEl);
  }

  node(tag, className = "", text = "") {
    const made = this.document.createElement(tag);
    if (className) made.className = className;
    if (text) made.textContent = text;
    return made;
  }

  setStatus(text) {
    this.statusEl.textContent = text;
    this.statusEl.hidden = !text;
  }

  isLocked() {
    return this.busy || Boolean(this.isBusy?.());
  }

  setBusy(flag) {
    this.busy = flag;
    this.syncControls();
    this.onBusy?.(flag);
  }

  clearInput() {
    this.inputGen += 1;
    if (this.currentInput) this.currentInput.value = "";
  }

  hasFocus() {
    return Boolean(this.document.activeElement && containsNode(this.root, this.document.activeElement));
  }

  hasTypedValue() {
    return Boolean(this.currentInput && String(this.currentInput.value || "") !== "");
  }

  async start() {
    if (this.isLocked()) return;
    const seq = ++this.startSeq;
    this.loading = true;
    this.loadError = "";
    this.steps = [];
    this.index = -1;
    this.currentInput = null;
    this.folderListing = null;
    this.folderError = "";
    this.testResult = null;
    this.setStatus("Loading setup\u2026");
    this.bodyEl.replaceChildren();

    try {
      const payload = await this.api.get("/addons/setup", { id: this.id });
      if (seq !== this.startSeq) return;
      if (payload && typeof payload === "object" && payload.ok === false) {
        throw new Error(String(payload.words || payload.reason || payload.detail || "The steps could not be read."));
      }
      if (!isValidSetupPayload(payload)) {
        this.loading = false;
        this.loadError = "The steps could not be read.";
        this.setStatus(this.loadError);
        this.renderLoadError();
        return;
      }
      if (payload.id) this.id = String(payload.id);
      if (payload.name) {
        this.name = String(payload.name);
        this.root.setAttribute("aria-label", `Set up ${this.name}`);
      }
      this.steps = payload.steps.map((step) => ({ ...step }));
      this.loading = false;
      this.setStatus("");
      this.goTo(pickInitialStep(this.steps), { focus: false });
    } catch (error) {
      if (seq !== this.startSeq) return;
      this.loading = false;
      this.loadError = String(error?.message || "The steps could not be read.");
      this.setStatus(this.loadError);
      this.renderLoadError();
    }
  }

  renderLoadError() {
    this.currentInput = null;
    this.titleEl = null;
    this.upBtn = null;
    this.chooseBtn = null;
    this.retryBtn = null;
    this.testBtn = null;
    const retry = this.node("button", "fa-app-addon-btn fa-app-addon-btn--secondary", "Try again");
    retry.type = "button";
    retry.setAttribute("aria-label", `Try again for ${this.name}`);
    retry.disabled = this.isLocked() || this.loading;
    retry.addEventListener("click", () => void this.start());
    this.syncControls = () => {
      retry.disabled = this.isLocked() || this.loading;
    };
    this.bodyEl.replaceChildren(retry);
  }

  advanceStep() {
    if (this.index + 1 < this.steps.length) this.goTo(this.index + 1);
    else this.renderStep();
  }

  goTo(nextIndex, { focus = true } = {}) {
    if (!this.steps.length) return;
    const clamped = Math.max(0, Math.min(this.steps.length - 1, nextIndex));
    const changed = this.index !== clamped;
    this.index = clamped;
    this.testResult = null;
    this.setStatus("");
    this.renderStep();
    if (focus && changed) this.titleEl?.focus?.();
    if (this.steps[this.index]?.kind === "folder" && !this.folderListing) {
      void this.loadFolders("");
    }
  }

  renderStep({ focusTest = false } = {}) {
    const step = this.steps[this.index];
    if (!step) return;
    const active = this.document.activeElement;
    const bodyHadFocus = Boolean(active && containsNode(this.bodyEl, active));
    const wasTest = active === this.testBtn;
    const wasUp = active === this.upBtn;
    const wasChoose = active === this.chooseBtn;
    const wasRetry = active === this.retryBtn;
    const wasInput = active === this.currentInput;
    const activeText = active?.tagName === "BUTTON" ? String(active.textContent || "") : "";

    this.currentInput = null;
    this.upBtn = null;
    this.chooseBtn = null;
    this.retryBtn = null;
    this.testBtn = null;

    const children = [];
    children.push(this.node("p", "fa-app-setup-progress", `Step ${this.index + 1} of ${this.steps.length}`));

    const titleEl = this.node("h4", "fa-app-setup-title", String(step.title || ""));
    titleEl.tabIndex = -1;
    titleEl.setAttribute("tabindex", "-1");
    this.titleEl = titleEl;
    children.push(titleEl);

    if (step.text) {
      children.push(this.node("p", "fa-app-setup-text", String(step.text)));
    }

    const syncs = [];
    if (step.kind === "about") {
      this.renderAboutStep(children);
    } else if (step.kind === "key" || step.kind === "value") {
      syncs.push(this.renderSecretStep(children, step));
    } else if (step.kind === "folder") {
      syncs.push(this.renderFolderStep(children, step));
    } else if (step.kind === "test") {
      syncs.push(this.renderTestStep(children, step));
    }

    const nav = this.node("div", "fa-app-setup-nav");
    const backBtn = this.node("button", "fa-app-addon-btn fa-app-addon-btn--secondary", "Back");
    backBtn.type = "button";
    backBtn.addEventListener("click", () => {
      if (this.isLocked() || this.index <= 0) return;
      this.goTo(this.index - 1);
    });

    const nextBtn = this.node("button", "fa-app-addon-btn fa-app-addon-btn--secondary", "Next");
    nextBtn.type = "button";
    nextBtn.addEventListener("click", () => {
      if (this.isLocked() || this.isNextDisabled(step)) return;
      this.goTo(this.index + 1);
    });

    nav.append(backBtn, nextBtn);
    children.push(nav);

    this.syncControls = () => {
      const locked = this.isLocked();
      backBtn.disabled = locked || this.index <= 0;
      nextBtn.disabled = locked || this.isNextDisabled(step);
      for (const fn of syncs) fn();
    };
    this.syncControls();

    this.bodyEl.replaceChildren(...children);

    if (focusTest && this.testBtn && !this.testBtn.disabled) {
      this.testBtn.focus?.();
    } else if (bodyHadFocus) {
      if (wasTest && this.testBtn && !this.testBtn.disabled) this.testBtn.focus?.();
      else if (wasUp && this.upBtn && !this.upBtn.disabled) this.upBtn.focus?.();
      else if (wasChoose && this.chooseBtn && !this.chooseBtn.disabled) this.chooseBtn.focus?.();
      else if (wasRetry && this.retryBtn && !this.retryBtn.disabled) this.retryBtn.focus?.();
      else if (wasInput && this.currentInput && !this.currentInput.disabled) this.currentInput.focus?.();
      else {
        const match = activeText ? findEnabledButton(this.bodyEl, activeText) : null;
        if (match) match.focus?.();
        else this.titleEl?.focus?.();
      }
    }
  }

  isNextDisabled(step) {
    if (this.index >= this.steps.length - 1) return true;
    if ((step.kind === "key" || step.kind === "value" || step.kind === "folder") && !step.done) return true;
    return false;
  }

  renderAboutStep(children) {
    const canList = Array.isArray(this.item?.can) ? this.item.can.filter(Boolean) : [];
    if (canList.length) {
      const sec = this.node("div", "fa-app-addon-panel-section");
      sec.append(this.node("p", "fa-app-addon-panel-label", "What it can do"));
      const ul = this.node("ul", "fa-app-addon-list");
      for (const line of canList) ul.append(this.node("li", "", String(line)));
      sec.append(ul);
      children.push(sec);
    }

    const leavesList = Array.isArray(this.item?.leaves_computer) ? this.item.leaves_computer.filter(Boolean) : [];
    if (leavesList.length) {
      const sec = this.node("div", "fa-app-addon-panel-section");
      sec.append(this.node("p", "fa-app-addon-panel-label", "What leaves this computer"));
      const ul = this.node("ul", "fa-app-addon-list");
      for (const line of leavesList) ul.append(this.node("li", "", String(line)));
      sec.append(ul);
      children.push(sec);
    }

    const where = typeof this.runsWhere === "function" ? String(this.runsWhere(this.item) || "") : "";
    if (where) children.push(this.node("p", "fa-app-addon-sandbox", where));

    const publisher = String(this.item?.publisher || "").trim();
    if (publisher) children.push(this.node("p", "fa-app-addon-fact", `By ${publisher}`));

    const command = String(this.item?.details?.command || "").trim();
    if (command) children.push(this.node("p", "fa-app-addon-fact", `It runs: ${command}`));
  }

  renderSecretStep(children, step) {
    const link = typeof step.link === "string" ? step.link : "";
    if (link.startsWith("https://")) {
      const a = this.node("a", "fa-app-setup-link", "Where to get it");
      a.href = link;
      a.setAttribute("href", link);
      a.target = "_blank";
      a.setAttribute("target", "_blank");
      a.rel = "noopener noreferrer";
      a.setAttribute("rel", "noopener noreferrer");
      if (typeof this.openLink === "function") {
        a.addEventListener("click", (event) => {
          event.preventDefault?.();
          this.openLink(link);
        });
      }
      children.push(a);
    }

    if (step.done) {
      children.push(this.node("p", "fa-app-setup-hint", "Saved. Leave it empty to keep it."));
    }

    const field = this.node("label", "fa-app-addon-key-field");
    const defaultLabel = step.kind === "value" ? "Value" : "Key";
    const labelName = String(step.title || defaultLabel);
    field.append(this.node("span", "fa-app-addon-key-label", `${labelName} for ${this.name}`));

    const row = this.node("div", "fa-app-addon-key-row");
    const input = this.node("input", "fa-app-addon-key-input");
    input.type = step.kind === "value" ? "text" : "password";
    input.autocomplete = "off";
    input.setAttribute("autocomplete", "off");
    input.spellcheck = false;
    input.setAttribute("spellcheck", "false");
    const safeId = this.id.replace(/[^a-zA-Z0-9_-]/g, "-");
    input.id = `addon-setup-${safeId}-${this.index}`;
    input.setAttribute("aria-label", `${labelName} for ${this.name}`);
    this.currentInput = input;

    const saveBtn = this.node("button", "fa-app-addon-btn fa-app-addon-btn--primary", "Save and go on");
    saveBtn.type = "button";
    saveBtn.setAttribute("aria-label", `Save and go on for ${this.name}`);
    saveBtn.addEventListener("click", () => void this.handleSaveSecret(step, input));

    row.append(input, saveBtn);
    field.append(row);
    children.push(field);

    return () => {
      saveBtn.disabled = this.isLocked();
    };
  }

  async handleSaveSecret(step, input) {
    if (this.isLocked()) return;
    const raw = String(input.value || "");
    if (!raw.trim()) {
      input.value = "";
      if (step.done) {
        this.goTo(this.index + 1);
      } else {
        this.setStatus(step.kind === "value" ? "Type the value first." : "Paste the key first.");
      }
      return;
    }

    const gen = this.inputGen;
    input.value = "";
    this.setBusy(true);
    const envName = String(step.env || "");
    try {
      const reply = await this.api.post("/workbench/connectors/secret", {
        env: envName,
        env_name: envName,
        value: raw,
      });
      if (reply?.ok === false) {
        throw new Error(String(reply.words || reply.reason || "Could not save."));
      }
      step.done = true;
      this.setBusy(false);
      this.setStatus("");
      this.advanceStep();
    } catch (error) {
      if (gen === this.inputGen && this.currentInput === input && !input.value) input.value = raw;
      const trimmed = raw.trim();
      let msg = String(error?.message || "Could not save.");
      if (trimmed.length >= 4 && msg.includes(trimmed)) msg = "Could not save.";
      this.setBusy(false);
      this.setStatus(msg || "Could not save.");
    }
  }

  async loadFolders(path) {
    const seq = ++this.folderSeq;
    const target = String(path || "");
    this.lastFolderPath = target;
    this.folderLoading = true;
    this.folderError = "";
    if (this.steps[this.index]?.kind === "folder") this.renderStep();

    try {
      const reply = await this.api.get("/addons/folders", { path: target });
      if (seq !== this.folderSeq) return;
      if (reply && typeof reply === "object" && reply.ok === false) {
        throw new Error(String(reply.words || reply.reason || "Could not list folders."));
      }
      this.folderListing = {
        path: typeof reply?.path === "string" ? reply.path : "",
        parent: typeof reply?.parent === "string" ? reply.parent : "",
        folders: Array.isArray(reply?.folders) ? reply.folders : [],
        ok_to_choose: Boolean(reply?.ok_to_choose),
      };
      this.folderLoading = false;
      this.folderError = "";
      if (this.steps[this.index]?.kind === "folder") {
        this.setStatus("");
        this.renderStep();
      }
    } catch (error) {
      if (seq !== this.folderSeq) return;
      this.folderLoading = false;
      this.folderError = String(error?.message || "Could not list folders.");
      if (this.steps[this.index]?.kind === "folder") {
        this.setStatus(this.folderError);
        this.renderStep();
      }
    }
  }

  renderFolderStep(children, step) {
    const listing = this.folderListing;
    const buttons = [];

    if (this.folderLoading && !listing) {
      children.push(this.node("p", "fa-app-setup-hint", "Loading folders\u2026"));
    }

    if (listing) {
      children.push(this.node("p", "fa-app-setup-path", listing.path));

      const folderList = this.node("div", "fa-app-setup-folders");
      for (const folder of listing.folders) {
        if (!folder || typeof folder !== "object") continue;
        const folderPath = String(folder.path || "");
        const folderName = String(folder.name || folderPath);
        const btn = this.node(
          "button",
          "fa-app-addon-btn fa-app-addon-btn--secondary fa-app-setup-folder-btn",
          folderName,
        );
        btn.type = "button";
        btn.addEventListener("click", () => {
          if (this.isLocked()) return;
          void this.loadFolders(folderPath);
        });
        buttons.push(btn);
        folderList.append(btn);
      }
      if (folderList.children.length) children.push(folderList);
    }

    const actions = this.node("div", "fa-app-setup-folder-actions");
    const upBtn = this.node("button", "fa-app-addon-btn fa-app-addon-btn--secondary", "Up");
    upBtn.type = "button";
    this.upBtn = upBtn;
    upBtn.addEventListener("click", () => {
      if (this.isLocked() || !this.folderListing?.parent || this.folderListing.parent === this.folderListing.path) return;
      void this.loadFolders(this.folderListing.parent);
    });

    const chooseBtn = this.node("button", "fa-app-addon-btn fa-app-addon-btn--primary", "Use this folder");
    chooseBtn.type = "button";
    chooseBtn.setAttribute("aria-label", `Use this folder for ${this.name}`);
    this.chooseBtn = chooseBtn;
    chooseBtn.addEventListener("click", () => void this.handleChooseFolder(step));

    actions.append(upBtn, chooseBtn);

    let retryBtn = null;
    if (this.folderError && !listing) {
      retryBtn = this.node("button", "fa-app-addon-btn fa-app-addon-btn--secondary", "Try again");
      retryBtn.type = "button";
      this.retryBtn = retryBtn;
      retryBtn.addEventListener("click", () => {
        if (this.isLocked()) return;
        void this.loadFolders(this.lastFolderPath);
      });
      actions.append(retryBtn);
    }

    children.push(actions);

    return () => {
      const locked = this.isLocked();
      for (const btn of buttons) btn.disabled = locked;
      upBtn.disabled = locked || !listing?.parent || listing.parent === listing.path;
      chooseBtn.disabled = locked || !listing?.ok_to_choose;
      if (retryBtn) retryBtn.disabled = locked;
    };
  }

  async handleChooseFolder(step) {
    if (this.isLocked() || !this.folderListing?.ok_to_choose) return;
    const chosenPath = String(this.folderListing.path || "");
    this.setBusy(true);
    try {
      const reply = await this.api.post("/addons/setup/folder", {
        id: this.id,
        env: String(step.env || ""),
        path: chosenPath,
      });
      if (reply?.ok === false) {
        throw new Error(String(reply.words || reply.reason || "Could not save folder."));
      }
      step.done = true;
      this.setBusy(false);
      this.setStatus("");
      this.advanceStep();
    } catch (error) {
      this.setBusy(false);
      this.setStatus(String(error?.message || "Could not save folder."));
    }
  }

  renderTestStep(children, step) {
    const failed = this.testResult?.ok === false;
    const label = failed ? "Try again" : "Try it";
    const testBtn = this.node("button", "fa-app-addon-btn fa-app-addon-btn--primary", label);
    testBtn.type = "button";
    testBtn.setAttribute("aria-label", `${label} for ${this.name}`);
    this.testBtn = testBtn;
    testBtn.addEventListener("click", () => void this.handleTest(step));
    children.push(testBtn);

    if (failed) {
      if (this.testResult.words) {
        children.push(this.node("p", "fa-app-setup-test-words", this.testResult.words));
      }
      if (this.testResult.detail) {
        const details = this.node("details", "fa-app-addon-details");
        details.open = false;
        details.append(
          this.node("summary", "fa-app-addon-details-summary", "Details"),
          this.node("p", "fa-app-addon-detail-error", this.testResult.detail),
        );
        children.push(details);
      }
    }

    return () => {
      testBtn.disabled = this.isLocked();
    };
  }

  async handleTest(step) {
    if (this.isLocked()) return;
    const hadFocus = this.hasFocus();
    this.testResult = null;
    this.setBusy(true);
    this.setStatus(`Starting ${this.name}. This can take a few minutes the first time.`);

    try {
      const reply = await this.api.post("/addons/setup/test", { id: this.id }, { timeoutMs: TEST_TIMEOUT_MS });
      if (!reply || typeof reply !== "object") {
        throw new Error("Could not test add-on.");
      }
      if (reply.ok === false) {
        this.testResult = {
          ok: false,
          words: String(reply.words || reply.reason || "Could not start."),
          detail: String(reply.detail || ""),
        };
        this.setBusy(false);
        this.setStatus("It is still off.");
        this.renderStep({ focusTest: hadFocus });
        return;
      }

      const count = Array.isArray(reply.tools) ? reply.tools.length : 0;
      const toolWords = count === 1 ? "1 tool" : `${count} tools`;
      const message = `${this.name} is on. It offers ${toolWords}.`;
      step.done = true;
      this.testResult = { ok: true, message };
      this.setBusy(false);
      this.setStatus(message);
      this.renderStep({ focusTest: hadFocus });
      await this.onDone?.();
    } catch (error) {
      this.testResult = {
        ok: false,
        words: String(error?.words || error?.message || "Could not start."),
        detail: String(error?.detail || ""),
      };
      this.setBusy(false);
      this.setStatus("It is still off.");
      this.renderStep({ focusTest: hadFocus });
    }
  }
}
