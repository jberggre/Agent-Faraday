/** Add-ons page in the App: curated connectors, skills, plugins and accounts in plain words. Built with text nodes only. */

const FRESH_MS = 15_000;
const ENABLE_TIMEOUT_MS = 270_000;
const REMOTE = "It is a service on the internet. Every use still asks you.";
const FOLDER = /_(ROOT|DIR|FOLDER|PATH)$/;
const OUTSIDE = "Its program runs on this computer, outside the sandbox. Every use still asks you.";

export const GROUP_LABELS = {
  email: "Email and calendar",
  code: "Code",
  design: "Design",
  files: "Files and notes",
  home: "Home",
  faraday: "Part of Faraday",
  yours: "Made by me",
};

const STATE_INFO = {
  on: { label: "On", mark: "\u2713", button: "Manage" },
  needs_you: { label: "Needs you", mark: "!", button: "Set up" },
  built_in: { label: "Built in", mark: "\u2022", button: "About" },
  off: { label: "Off", mark: "\u25cb", button: "Turn on" },
};

function whereFromText(item) {
  switch (item?.label) {
    case "checked":
      return item?.checked_at ? `Checked by Faraday on ${item.checked_at}` : "Not started by Faraday yet";
    case "not_started":
      return "Not started by Faraday yet";
    case "yours":
      return "Yours";
    case "faraday":
      return "Part of Faraday";
    default:
      return String(item?.label || "");
  }
}

function connectorId(item) {
  return String(item?.id || "").replace(/^connector:/, "");
}

function isActionableConnector(item) {
  return item?.kind === "connector" && Boolean(String(item?.details?.command || "").trim());
}

function runsWhere(item) {
  return /^https:/i.test(String(item?.details?.command || "").trim()) ? REMOTE : OUTSIDE;
}

function formatSource(source) {
  const words = String(source || "Add-ons").replace(/_/g, " ").trim();
  return words ? words[0].toUpperCase() + words.slice(1) : "Add-ons";
}

export function matches(item, words) {
  const tokens = String(words ?? "").trim().toLowerCase().split(/\s+/).filter(Boolean);
  if (!tokens.length) return true;
  if (!item || typeof item !== "object") return false;
  const canText = Array.isArray(item.can) ? item.can.join(" ") : String(item.can ?? "");
  const haystack = [
    item.name ?? "",
    item.summary ?? "",
    item.publisher ?? "",
    GROUP_LABELS[item.group] ?? "",
    item.group ?? "",
    canText,
  ].join(" ").toLowerCase();
  return tokens.every((word) => haystack.includes(word));
}

export class AddonsView {
  constructor({ document, api, confirm = (text) => globalThis.confirm(text), clock = () => performance.now() }) {
    this.document = document;
    this.api = api;
    this.confirm = confirm;
    this.clock = clock;

    this.items = [];
    this.foundSkills = 0;
    this.gone = [];
    this.changed = [];
    this.problems = [];
    this.loadError = "";
    this.query = "";
    this.openIds = new Set();
    this.entries = [];
    this.actionButtons = [];
    this.loadedAt = -Infinity;
    this.loadSeq = 0;
    this.busy = false;

    this.root = this.node("div", "fa-app-addons");
    this.buildShell();
  }

  node(tag, className = "", text = "") {
    const made = this.document.createElement(tag);
    if (className) made.className = className;
    if (text) made.textContent = text;
    return made;
  }

  buildShell() {
    const heading = this.node("h2", "fa-app-addon-heading", "Add-ons");

    const searchLabel = this.node("label", "fa-app-addon-search");
    const searchTitle = this.node("span", "fa-app-addon-search-label", "What do you want Faraday to do?");
    this.searchInput = this.node("input", "fa-app-addon-search-input");
    this.searchInput.type = "search";
    this.searchInput.id = "addon-search";
    this.searchInput.addEventListener("input", () => {
      this.query = this.searchInput.value;
      this.filter();
    });
    searchLabel.append(searchTitle, this.searchInput);

    this.statusEl = this.node("p", "fa-app-addon-status");
    this.statusEl.setAttribute("role", "status");
    this.statusEl.hidden = true;

    this.noticesEl = this.node("div", "fa-app-addon-notices");
    this.groupsEl = this.node("div", "fa-app-addon-groups");
    this.emptyEl = this.node("div", "fa-app-addon-empty");
    this.emptyEl.hidden = true;

    this.setStatus("Loading your add-ons\u2026");
    this.loadingFirst = true;
    this.root.append(heading, searchLabel, this.statusEl, this.noticesEl, this.groupsEl, this.emptyEl);
  }

  attach(mount) {
    if (!mount) return;
    if (this.root.parentNode !== mount) mount.append(this.root);
    if (this.busy || this.hasTypedKey() || this.clock() - this.loadedAt < FRESH_MS) return;
    this.loadedAt = this.clock();
    void this.load();
  }

  hasTypedKey() {
    return this.entries.some((entry) => entry.passwordInputs.some((input) => String(input.value || "") !== ""));
  }

  setStatus(text) {
    this.statusEl.textContent = text;
    this.statusEl.hidden = !text;
  }

  setBusy(flag) {
    this.busy = flag;
    for (const btn of this.actionButtons) btn.disabled = flag;
  }

  async load() {
    const seq = ++this.loadSeq;
    try {
      const payload = await this.api.get("/addons");
      if (seq !== this.loadSeq) return;
      // Drawing it would wipe what is being typed; the next quiet moment loads again.
      if (this.hasTypedKey()) return void (this.loadedAt = -Infinity);
      if (payload?.ok === false) throw new Error(payload.reason || "Could not read add-ons.");
      this.items = Array.isArray(payload?.items) ? [...payload.items] : [];
      this.foundSkills = Number(payload?.found_skills) || 0;
      this.gone = Array.isArray(payload?.gone) ? [...payload.gone] : [];
      this.changed = Array.isArray(payload?.changed) ? [...payload.changed] : [];
      this.problems = Array.isArray(payload?.problems) ? [...payload.problems] : [];
      this.loadError = "";
    } catch (error) {
      if (seq !== this.loadSeq) return;
      this.loadError = error?.message || "Could not read add-ons.";
    }
    this.render();
  }

  render() {
    const focused = this.document.activeElement?.id || "";
    if (this.loadingFirst) this.setStatus("");
    this.loadingFirst = false;
    this.renderNotices();
    this.entries = [];
    this.actionButtons = [];

    if (this.loadError && !this.items.length) {
      this.groupsEl.replaceChildren();
      this.emptyEl.replaceChildren();
      this.emptyEl.hidden = true;
      return;
    }

    for (const item of this.items) {
      this.entries.push(this.createCardEntry(item));
    }
    this.filter();
    if (focused.startsWith("addon-")) this.document.getElementById?.(focused)?.focus();
  }

  renderNotices() {
    const children = [];

    if (this.loadError) {
      const box = this.node("div", "fa-app-addon-notice fa-app-addon-notice--error");
      box.append(this.node("p", "fa-app-addon-notice-text", "Add-ons could not be read."));
      const retry = this.node("button", "fa-app-addon-btn fa-app-addon-btn--secondary", "Try again");
      retry.type = "button";
      retry.addEventListener("click", () => {
        if (this.busy) return;
        this.loadedAt = this.clock();
        void this.load();
      });
      box.append(retry, this.detailsBlock({ errorText: this.loadError }));
      children.push(box);
    }

    for (const id of this.gone) {
      const box = this.node("div", "fa-app-addon-notice fa-app-addon-notice--warn");
      box.append(this.node("p", "fa-app-addon-notice-text", `${String(id)} is no longer offered and is off.`));
      children.push(box);
    }

    for (const id of this.changed) {
      const name = this.items.find((item) => connectorId(item) === id)?.name || id;
      const box = this.node("div", "fa-app-addon-notice fa-app-addon-notice--warn");
      box.append(this.node("p", "fa-app-addon-notice-text", `${String(name)} changed and is off until you turn it on again.`));
      children.push(box);
    }

    for (const problem of this.problems) {
      const box = this.node("div", "fa-app-addon-notice fa-app-addon-notice--warn");
      box.append(this.node("p", "fa-app-addon-notice-text", `${formatSource(problem?.source)} could not be read.`));
      if (problem?.reason) box.append(this.detailsBlock({ errorText: String(problem.reason) }));
      children.push(box);
    }

    if (this.foundSkills > 0) {
      const row = this.node("div", "fa-app-addon-found");
      const noun = this.foundSkills === 1 ? "skill" : "skills";
      row.append(this.node("p", "fa-app-addon-found-text", `${this.foundSkills} ${noun} found on this computer. They are under Advanced, below.`));
      children.push(row);
    }

    this.noticesEl.replaceChildren(...children);
    this.noticesEl.hidden = children.length === 0;
  }

  filter() {
    if (this.loadError && !this.items.length) return;

    const grouped = new Map();
    for (const key of Object.keys(GROUP_LABELS)) grouped.set(key, []);
    const extraKeys = [];

    let visibleCount = 0;
    for (const entry of this.entries) {
      if (!matches(entry.item, this.query)) continue;
      visibleCount += 1;
      const groupKey = String(entry.item?.group || "");
      if (!grouped.has(groupKey)) {
        grouped.set(groupKey, []);
        extraKeys.push(groupKey);
      }
      grouped.get(groupKey).push(entry.card);
    }

    const groupNodes = [];
    for (const key of [...Object.keys(GROUP_LABELS), ...extraKeys]) {
      const cards = grouped.get(key) || [];
      if (!cards.length) continue;
      const section = this.node("section", "fa-app-addon-group");
      section.append(this.node("h3", "fa-app-addon-group-heading", GROUP_LABELS[key] || formatSource(key)));
      const grid = this.node("div", "fa-app-addon-grid");
      grid.append(...cards);
      section.append(grid);
      groupNodes.push(section);
    }
    this.groupsEl.replaceChildren(...groupNodes);

    if (this.items.length > 0 && visibleCount === 0) {
      const msg = this.node("p", "fa-app-addon-empty-text", "Nothing matches that search.");
      const clear = this.node("button", "fa-app-addon-btn fa-app-addon-btn--secondary", "Clear search");
      clear.type = "button";
      clear.addEventListener("click", () => {
        this.query = "";
        this.searchInput.value = "";
        this.filter();
        this.searchInput.focus();
      });
      this.emptyEl.replaceChildren(msg, clear);
      this.emptyEl.hidden = false;
    } else {
      this.emptyEl.replaceChildren();
      this.emptyEl.hidden = true;
    }
  }

  detailsBlock({ command = "", needs = [], errorText = "" } = {}) {
    const details = this.node("details", "fa-app-addon-details");
    details.append(this.node("summary", "fa-app-addon-details-summary", "Details"));
    if (command) details.append(this.node("p", "fa-app-addon-detail-line", `Command: ${command}`));
    if (needs.length) details.append(this.node("p", "fa-app-addon-detail-line", `Variables: ${needs.join(", ")}`));
    const errorLine = this.node("p", "fa-app-addon-detail-error", errorText);
    errorLine.hidden = !errorText;
    details.append(errorLine);
    return details;
  }

  createCardEntry(item) {
    const card = this.node("article", "fa-app-addon-card");
    const entry = { item, card, passwordInputs: [], detailsEl: null, errorLine: null };

    const stateKey = STATE_INFO[item?.state] ? item.state : "off";
    const stateMeta = STATE_INFO[stateKey];
    const name = String(item?.name || connectorId(item) || "");

    const head = this.node("div", "fa-app-addon-card-head");
    head.append(this.node("h4", "fa-app-addon-name", name));

    const stateBadge = this.node("span", `fa-app-addon-state fa-app-addon-state--${stateKey}`);
    const mark = this.node("span", "fa-app-addon-state-mark", stateMeta.mark);
    mark.setAttribute("aria-hidden", "true");
    stateBadge.append(mark, this.node("span", "fa-app-addon-state-word", stateMeta.label));
    head.append(stateBadge);
    card.append(head);

    if (item?.summary) card.append(this.node("p", "fa-app-addon-summary", String(item.summary)));

    const meta = this.node("div", "fa-app-addon-meta");
    if (item?.publisher) meta.append(this.node("span", "fa-app-addon-publisher", String(item.publisher)));
    const where = whereFromText(item);
    if (where) meta.append(this.node("span", "fa-app-addon-where", where));
    if (meta.children.length) card.append(meta);

    const openPanel = this.node("div", "fa-app-addon-panel");
    openPanel.hidden = true;

    const actions = this.node("div", "fa-app-addon-actions");
    if (isActionableConnector(item) && stateKey === "off") {
      const on = this.node("button", "fa-app-addon-btn fa-app-addon-btn--primary", stateMeta.button);
      on.type = "button";
      on.setAttribute("aria-label", `${stateMeta.button} ${name}`);
      on.disabled = this.busy;
      this.actionButtons.push(on);
      on.addEventListener("click", () => void this.handleTurnOn(entry));
      actions.append(on);
    }
    const toggles = isActionableConnector(item) && stateKey !== "off" ? stateMeta.button : "About";
    const btn = this.node("button", "fa-app-addon-btn fa-app-addon-btn--secondary", toggles);
    btn.type = "button";
    btn.id = `addon-open-${String(item?.id || "").replace(/[^a-zA-Z0-9_-]/g, "-")}`;
    btn.setAttribute("aria-label", `${toggles} ${name}`);
    const itemId = String(item?.id || "");
    const syncOpen = () => {
      const isOpen = this.openIds.has(itemId);
      btn.setAttribute("aria-expanded", isOpen ? "true" : "false");
      if (isOpen) {
        this.populateOpenPanel(openPanel, entry);
      } else {
        entry.passwordInputs = [];
        openPanel.replaceChildren();
      }
      openPanel.hidden = !isOpen;
    };
    syncOpen();
    btn.addEventListener("click", () => {
      if (this.openIds.has(itemId)) this.openIds.delete(itemId);
      else this.openIds.add(itemId);
      syncOpen();
    });
    actions.append(btn);
    card.append(actions, openPanel);

    const command = String(item?.details?.command || "").trim();
    const needs = Array.isArray(item?.needs) ? item.needs.filter(Boolean).map(String) : [];
    if (command || needs.length) {
      const details = this.detailsBlock({ command, needs });
      entry.detailsEl = details;
      entry.errorLine = details.children[details.children.length - 1];
      card.append(details);
    }

    return entry;
  }

  setCardError(entry, reason) {
    if (!entry.detailsEl) {
      const details = this.detailsBlock({ errorText: reason });
      entry.detailsEl = details;
      entry.errorLine = details.children[details.children.length - 1];
      entry.card.append(details);
      return;
    }
    entry.errorLine.textContent = reason;
    entry.errorLine.hidden = !reason;
  }

  setCardNote(entry, text) {
    if (!entry.noteEl) {
      entry.noteEl = this.node("p", "fa-app-addon-note");
      entry.noteEl.setAttribute("role", "alert");
      entry.card.append(entry.noteEl);
    }
    entry.noteEl.textContent = text;
  }

  populateOpenPanel(panel, entry) {
    const item = entry.item;
    const children = [];
    entry.passwordInputs = [];

    const canList = Array.isArray(item?.can) ? item.can.filter(Boolean) : [];
    if (canList.length) {
      const sec = this.node("div", "fa-app-addon-panel-section");
      sec.append(this.node("p", "fa-app-addon-panel-label", "What it can do"));
      const ul = this.node("ul", "fa-app-addon-list");
      for (const line of canList) ul.append(this.node("li", "", String(line)));
      sec.append(ul);
      children.push(sec);
    }

    const leavesList = Array.isArray(item?.leaves_computer) ? item.leaves_computer.filter(Boolean) : [];
    if (leavesList.length) {
      const sec = this.node("div", "fa-app-addon-panel-section");
      sec.append(this.node("p", "fa-app-addon-panel-label", "What leaves this computer"));
      const ul = this.node("ul", "fa-app-addon-list");
      for (const line of leavesList) ul.append(this.node("li", "", String(line)));
      sec.append(ul);
      children.push(sec);
    }

    if (isActionableConnector(item)) children.push(this.node("p", "fa-app-addon-sandbox", runsWhere(item)));

    if (item?.source) children.push(this.node("p", "fa-app-addon-fact", `Source: ${String(item.source)}`));
    if (item?.details?.license) children.push(this.node("p", "fa-app-addon-fact", `License: ${String(item.details.license)}`));

    if (item?.state === "needs_you") {
      const needs = Array.isArray(item?.needs) ? item.needs.filter(Boolean).map(String) : [];
      needs.forEach((envName, index) => {
        const field = this.node("label", "fa-app-addon-key-field");
        const folder = FOLDER.test(envName);
        const labelText = folder ? "Folder on this computer" : needs.length > 1 ? `Key ${index + 1}` : "Key";
        field.append(this.node("span", "fa-app-addon-key-label", labelText));

        const row = this.node("div", "fa-app-addon-key-row");
        const input = this.node("input", "fa-app-addon-key-input");
        input.type = folder ? "text" : "password";
        input.autocomplete = "off";
        input.id = `addon-key-${connectorId(item)}-${index}`;
        entry.passwordInputs.push(input);

        const saveBtn = this.node("button", "fa-app-addon-btn fa-app-addon-btn--primary", folder ? "Save folder" : "Save key");
        saveBtn.setAttribute("aria-label", `${folder ? "Save folder" : "Save key"} for ${String(item?.name || connectorId(item))}`);
        saveBtn.type = "button";
        saveBtn.disabled = this.busy;
        this.actionButtons.push(saveBtn);
        saveBtn.addEventListener("click", () => void this.handleSaveKey(entry, envName, input));

        row.append(input, saveBtn);
        field.append(row);
        children.push(field);
      });
    } else if (item?.state === "on" && isActionableConnector(item)) {
      const offBtn = this.node("button", "fa-app-addon-btn fa-app-addon-btn--secondary", "Turn off");
      offBtn.type = "button";
      offBtn.setAttribute("aria-label", `Turn off ${String(item?.name || connectorId(item))}`);
      offBtn.disabled = this.busy;
      this.actionButtons.push(offBtn);
      offBtn.addEventListener("click", () => void this.handleTurnOff(entry));
      children.push(offBtn);
    }

    panel.replaceChildren(...children);
  }

  async handleTurnOn(entry) {
    if (this.busy) return;
    const item = entry.item;
    const id = connectorId(item);
    const name = String(item?.name || id);
    const publisher = String(item?.publisher || "Unknown");
    const command = String(item?.details?.command || "");
    const leaves = (Array.isArray(item?.leaves_computer) ? item.leaves_computer : []).join(", ");
    const message = `Turn on ${name} by ${publisher}?\nThis runs: ${command}\n${runsWhere(item)}\nLeaves this computer: ${leaves || "not stated"}${runsWhere(item) === OUTSIDE ? "\nIt downloads that program from the internet the first time." : ""}`;
    if (!this.confirm(message)) return;

    this.setBusy(true);
    this.setStatus(`Starting ${name}. This can take a few minutes the first time.`);
    try {
      const installed = await this.api.post("/connectors/install", { id });
      if (installed?.ok === false) throw new Error(installed.reason || "Could not install.");
      const enabled = await this.api.post("/connectors/enable", { id }, { timeoutMs: ENABLE_TIMEOUT_MS });
      if (enabled?.ok === false) throw new Error(enabled.reason || "Could not start.");

      const count = Array.isArray(enabled?.tools) ? enabled.tools.length : 0;
      const toolWords = count === 1 ? "1 tool" : `${count} tools`;
      this.setCardError(entry, "");
      this.setStatus(`${name} is on. It offers ${toolWords}.`);
      this.setBusy(false);
      await this.load();
    } catch (error) {
      this.setCardError(entry, error?.message || "Could not start.");
      this.setCardNote(entry, "Did not start, so it is still off. The reason is under Details.");
      this.setStatus(`${name} did not start, so it is still off.`);
      this.setBusy(false);
    }
  }

  async handleSaveKey(entry, envName, input) {
    if (this.busy) return;
    const value = input.value;
    input.value = "";
    if (!String(value).trim()) return this.setStatus(FOLDER.test(envName) ? "Type the folder first." : "Paste the key first.");

    this.setBusy(true);
    const name = String(entry.item?.name || connectorId(entry.item));
    try {
      const reply = await this.api.post("/workbench/connectors/secret", { env: envName, env_name: envName, value });
      if (reply?.ok === false) throw new Error(reply.reason || "Could not save key.");
      this.setCardError(entry, "");
      this.setStatus(`Saved key for ${name}.`);
      this.setBusy(false);
      if (this.hasTypedKey()) this.loadedAt = -Infinity;
      else await this.load();
    } catch (error) {
      if (!input.value) input.value = value;
      this.setCardError(entry, error?.message || "Could not save key.");
      this.setStatus(`Key for ${name} could not be saved.`);
      this.setBusy(false);
    }
  }

  async handleTurnOff(entry) {
    if (this.busy) return;
    const id = connectorId(entry.item);
    const name = String(entry.item?.name || id);
    this.setBusy(true);
    try {
      const reply = await this.api.post("/connectors/disable", { id });
      if (reply?.ok === false) throw new Error(reply.reason || "Could not turn off.");
      this.setCardError(entry, "");
      this.setStatus(`${name} is off.`);
      this.setBusy(false);
      await this.load();
    } catch (error) {
      this.setCardError(entry, error?.message || "Could not turn off.");
      this.setStatus(`${name} could not be turned off.`);
      this.setBusy(false);
    }
  }
}
