/** Add-ons page in the App: curated connectors, skills, plugins and accounts in plain words. Built with text nodes only. */

import { SetupPanel } from "./setup.js";

const FRESH_MS = 15_000;
const ENABLE_TIMEOUT_MS = 270_000;
const REMOTE = "It is a service on the internet. Every use still asks you.";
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

function connectorFailure(reply, fallback) {
  const err = new Error(reply.detail || reply.reason || reply.words || fallback);
  if (reply.words) {
    err.words = String(reply.words);
    err.detail = String(reply.detail || reply.reason || "");
  }
  return err;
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

function downloadsProgram(item) {
  return runsWhere(item) === OUTSIDE && /^(npx|uvx|pipx|bunx)\b/i.test(String(item?.details?.command || "").trim());
}

function formatSource(source) {
  const words = String(source || "Add-ons").replace(/_/g, " ").trim();
  return words ? words[0].toUpperCase() + words.slice(1) : "Add-ons";
}

function joinNames(names) {
  if (!names.length) return "";
  if (names.length === 1) return names[0];
  if (names.length === 2) return `${names[0]} and ${names[1]}`;
  return `${names.slice(0, -1).join(", ")}, and ${names[names.length - 1]}`;
}

function formatShareResults(results, supportTools) {
  const namesById = new Map(
    (Array.isArray(supportTools) ? supportTools : []).map((row) => [
      String(row?.tool || ""),
      String(row?.name || row?.tool || ""),
    ]),
  );
  const nameOf = (toolId) => namesById.get(String(toolId || "")) || String(toolId || "");
  const shared = [];
  const failed = [];
  const notTried = [];
  for (const row of results) {
    if (!row || typeof row !== "object") continue;
    const name = nameOf(row.tool);
    if (row.state === "shared" || row.state === "unchanged") {
      shared.push(name);
    } else if (row.state === "not tried") {
      notTried.push(name);
    } else {
      const reason = String(row.reason || "could not be shared").replace(/\.$/, "");
      failed.push(`${name}: ${reason}.`);
    }
  }
  const parts = [];
  if (shared.length) parts.push(`Shared with ${joinNames(shared)}.`);
  parts.push(...failed);
  if (notTried.length) parts.push(`Not tried: ${joinNames(notTried)}.`);
  return parts.join(" ");
}

function canShareWithTools(item) {
  return (item?.kind === "connector" || item?.kind === "skill") && item?.state === "on";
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
  constructor({ document, api, confirm = (text) => globalThis.confirm(text), clock = () => performance.now(), openLink = null }) {
    this.document = document;
    this.api = api;
    this.confirm = confirm;
    this.clock = clock;
    this.openLink = openLink;

    this.items = [];
    this.foundSkills = 0;
    this.gone = [];
    this.changed = [];
    this.problems = [];
    this.leftBehind = [];
    this.loadError = "";
    this.query = "";
    this.openIds = new Set();
    this.viewFilter = "catalog";
    this.setupById = new Map();
    this.supportById = new Map();
    this.supportSeqById = new Map();
    this.tickedToolsById = new Map();
    this.shareMessages = new Map();
    this.turnedOffShared = new Map();
    this.entries = [];
    this.actionButtons = [];
    this.retryBtn = null;
    this.loadedAt = -Infinity;
    this.loadSeq = 0;
    this.loading = false;
    this.busy = false;

    this.root = this.node("div", "fa-app-addons");
    this.buildShell();
  }

  setViewFilter(value) {
    if (value === "installed" || value === "catalog") {
      this.viewFilter = value;
    } else {
      this.viewFilter = "catalog";
    }
    this.filter();
  }

  /** Opens one add-on's card (the featured card's Manage, Advanced and Turn on buttons). False when there is no such add-on. */
  focusItem(id, mode = "manage") {
    const itemId = String(id || "");
    const entry = this.entries.find((candidate) => String(candidate.item?.id || "") === itemId);
    if (!entry) return false;
    const installed = entry.item?.state === "on" || entry.item?.state === "built_in";
    if (this.viewFilter === "installed" && !installed) {
      this.setViewFilter("catalog");
      this.onShowCatalog?.("catalog");
    }
    entry.open?.();
    if (mode === "advanced" && entry.detailsEl) entry.detailsEl.open = true;
    if (mode === "turn-on" && isActionableConnector(entry.item) && entry.item.state === "off") {
      void this.handleTurnOn(entry);
    }
    entry.card.scrollIntoView?.({ block: "center" });
    return true;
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
    if (this.isBusy() || this.loading || this.hasTypedKey() || this.clock() - this.loadedAt < FRESH_MS) return;
    this.loadedAt = this.clock();
    void this.load();
  }

  hasTypedKey() {
    for (const panel of this.setupById.values()) {
      if (panel.hasTypedValue()) return true;
    }
    return false;
  }

  setStatus(text) {
    this.statusEl.textContent = text;
    this.statusEl.hidden = !text;
  }

  isBusy() {
    if (this.busy) return true;
    for (const panel of this.setupById.values()) {
      if (panel.busy) return true;
    }
    return false;
  }

  syncDisabled() {
    const busy = this.isBusy();
    for (const btn of this.actionButtons) btn.disabled = busy;
    if (this.retryBtn) this.retryBtn.disabled = busy || this.loading;
    for (const panel of this.setupById.values()) panel.syncControls();
  }

  setBusy(flag) {
    this.busy = flag;
    this.syncDisabled();
  }

  invalidateSupport(itemId) {
    this.supportById.delete(itemId);
    this.supportSeqById.set(itemId, (this.supportSeqById.get(itemId) || 0) + 1);
  }

  async load() {
    const seq = ++this.loadSeq;
    this.loading = true;
    if (this.retryBtn) this.retryBtn.disabled = true;
    try {
      const payload = await this.api.get("/addons");
      if (seq !== this.loadSeq) return;
      if (payload?.ok === false) throw new Error(payload.reason || "Could not read add-ons.");
      this.items = Array.isArray(payload?.items) ? [...payload.items] : [];
      this.foundSkills = Number(payload?.found_skills) || 0;
      this.gone = Array.isArray(payload?.gone) ? [...payload.gone] : [];
      this.changed = Array.isArray(payload?.changed) ? [...payload.changed] : [];
      this.problems = Array.isArray(payload?.problems) ? [...payload.problems] : [];
      this.leftBehind = Array.isArray(payload?.left_behind) ? [...payload.left_behind] : [];
      this.loadError = "";
    } catch (error) {
      if (seq !== this.loadSeq) return;
      this.loadError = error?.message || "Could not read add-ons.";
    }
    this.loading = false;
    this.render();
  }

  render() {
    const focused = this.document.activeElement?.id || "";
    if (this.loadingFirst) this.setStatus("");
    this.loadingFirst = false;
    // A card where a key is being typed is kept as it is; the others are drawn again.
    const typing = new Map(
      this.entries
        .filter((entry) => this.setupById.get(String(entry.item?.id || ""))?.hasTypedValue())
        .map((entry) => [entry.item?.id, entry]),
    );
    this.actionButtons = [];
    this.renderNotices();
    this.entries = [];

    if (this.loadError && !this.items.length) {
      this.groupsEl.replaceChildren();
      this.emptyEl.replaceChildren();
      this.emptyEl.hidden = true;
      return;
    }

    const keep = new Set(); // a setup under way stays until the add-on is on, also once its last key is saved
    for (const item of this.items) {
      const itemId = String(item?.id || "");
      if (typing.has(item?.id) || (isActionableConnector(item) && (item?.state === "needs_you" || item?.state === "off"))) {
        keep.add(itemId);
      }
      const kept = typing.get(item?.id);
      if (kept) {
        this.actionButtons.push(...(kept.cardButtons || []), ...(kept.panelButtons || []), ...(kept.supportButtons || []));
        this.entries.push(kept);
      } else {
        this.entries.push(this.createCardEntry(item));
      }
    }
    for (const itemId of [...this.setupById.keys()]) {
      if (!keep.has(itemId)) this.setupById.delete(itemId);
    }
    this.filter();
    if (focused.startsWith("addon-")) this.document.getElementById?.(focused)?.focus();
  }

  renderNotices() {
    const children = [];
    this.retryBtn = null;

    if (this.loadError) {
      const box = this.node("div", "fa-app-addon-notice fa-app-addon-notice--error");
      box.append(this.node("p", "fa-app-addon-notice-text", "Add-ons could not be read."));
      const retry = this.node("button", "fa-app-addon-btn fa-app-addon-btn--secondary", "Try again");
      retry.type = "button";
      retry.disabled = this.isBusy() || this.loading;
      this.retryBtn = retry;
      retry.addEventListener("click", () => {
        if (this.isBusy() || this.loading) return;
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

    for (const leftover of this.leftBehind) {
      const id = String(leftover?.id || "");
      const name = String(leftover?.name || id);
      const tools = Array.isArray(leftover?.tools) ? leftover.tools.filter(Boolean).map(String) : [];
      const where = tools.length ? joinNames(tools) : "other tools";
      const box = this.node("div", "fa-app-addon-notice fa-app-addon-notice--warn");
      box.append(this.node("p", "fa-app-addon-notice-text", `${name} is still in ${where}.`));
      const removeBtn = this.node("button", "fa-app-addon-btn fa-app-addon-btn--secondary", "Remove from other tools");
      removeBtn.type = "button";
      removeBtn.setAttribute("aria-label", `Remove ${name} from other tools`);
      removeBtn.disabled = this.isBusy();
      this.actionButtons.push(removeBtn);
      removeBtn.addEventListener("click", () => void this.handleUnshare(id, name, tools));
      box.append(removeBtn);
      children.push(box);
    }

    if (this.foundSkills > 0) {
      const row = this.node("div", "fa-app-addon-found");
      const noun = this.foundSkills === 1 ? "skill" : "skills";
      row.append(this.node("p", "fa-app-addon-found-text", `${this.foundSkills} ${noun} found on this computer. They are under Advanced & Skills.`));
      const openAdv = this.node("button", "fa-app-addon-btn fa-app-addon-btn--secondary", "Open Advanced & Skills");
      openAdv.type = "button";
      openAdv.setAttribute("data-action", "open-advanced-skills");
      row.append(openAdv);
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
      if (this.viewFilter === "installed" && entry.item?.state !== "on" && entry.item?.state !== "built_in") continue;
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
      if (this.viewFilter === "installed" && !this.query.trim()) {
        const msg = this.node("p", "fa-app-addon-empty-text", "Nothing is installed yet. Turn something on from the catalog.");
        const showCatalog = this.node("button", "fa-app-addon-btn fa-app-addon-btn--secondary", "Show the catalog");
        showCatalog.type = "button";
        showCatalog.addEventListener("click", () => {
          this.setViewFilter("catalog");
          this.onShowCatalog?.("catalog");
        });
        this.emptyEl.replaceChildren(msg, showCatalog);
        this.emptyEl.hidden = false;
      } else {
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
      }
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
    const entry = { item, card, detailsEl: null, errorLine: null, supportEl: null, cardButtons: [], panelButtons: [], supportButtons: [] };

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
      on.disabled = this.isBusy();
      entry.cardButtons.push(on);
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
        entry.supportEl = null;
        this.dropButtons(entry.panelButtons);
        entry.panelButtons = [];
        this.dropButtons(entry.supportButtons);
        entry.supportButtons = [];
        openPanel.replaceChildren();
        this.setupById.get(itemId)?.clearInput?.();
      }
      openPanel.hidden = !isOpen;
    };
    syncOpen();
    entry.open = () => {
      if (this.openIds.has(itemId)) return;
      this.openIds.add(itemId);
      syncOpen();
    };
    btn.addEventListener("click", () => {
      if (this.openIds.has(itemId)) this.openIds.delete(itemId);
      else this.openIds.add(itemId);
      syncOpen();
    });
    actions.append(btn);
    card.append(actions, openPanel);

    const sharedWith = Array.isArray(item?.shared_with) ? item.shared_with.filter(Boolean).map(String) : [];
    const stillSharedNames = item?.state !== "on" && sharedWith.length
      ? sharedWith
      : this.turnedOffShared.get(itemId) || [];
    if (stillSharedNames.length) {
      const stillBox = this.node("div", "fa-app-addon-still-shared");
      const verb = stillSharedNames.length === 1 ? "has" : "have";
      stillBox.append(this.node("p", "fa-app-addon-still-shared-text", `${joinNames(stillSharedNames)} still ${verb} it.`));
      const rmBtn = this.node("button", "fa-app-addon-btn fa-app-addon-btn--secondary", "Remove from other tools");
      rmBtn.type = "button";
      rmBtn.setAttribute("aria-label", `Remove ${name} from other tools`);
      rmBtn.disabled = this.isBusy();
      entry.cardButtons.push(rmBtn);
      this.actionButtons.push(rmBtn);
      rmBtn.addEventListener("click", () => void this.handleUnshare(itemId, name, stillSharedNames, entry));
      stillBox.append(rmBtn);
      card.append(stillBox);
    }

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
      if (!reason) return;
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
    const itemId = String(item?.id || "");
    this.dropButtons(entry.panelButtons);
    entry.panelButtons = [];
    if (isActionableConnector(item) && (item?.state === "needs_you" || (item?.state === "off" && this.setupById.has(itemId)))) {
      entry.supportEl = null;
      this.dropButtons(entry.supportButtons);
      entry.supportButtons = [];
      let setup = this.setupById.get(itemId);
      if (!setup) {
        setup = new SetupPanel({
          document: this.document,
          api: this.api,
          item,
          runsWhere,
          openLink: this.openLink,
          isBusy: () => this.busy,
          onBusy: () => this.syncDisabled(),
          onDone: async () => {
            this.invalidateSupport(itemId);
            this.turnedOffShared.delete(itemId);
            this.shareMessages.delete(itemId);
            this.setBusy(true);
            try {
              await this.load();
            } finally {
              this.setBusy(false);
            }
          },
        });
        this.setupById.set(itemId, setup);
        void setup.start();
      } else {
        setup.item = item;
      }
      panel.replaceChildren(setup.root);
      return;
    }

    const children = [];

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

    if (item?.state === "on" && isActionableConnector(item)) {
      const offBtn = this.node("button", "fa-app-addon-btn fa-app-addon-btn--secondary", "Turn off");
      offBtn.type = "button";
      offBtn.setAttribute("aria-label", `Turn off ${String(item?.name || connectorId(item))}`);
      offBtn.disabled = this.isBusy();
      entry.panelButtons.push(offBtn);
      this.actionButtons.push(offBtn);
      offBtn.addEventListener("click", () => void this.handleTurnOff(entry));
      children.push(offBtn);
    }

    if (canShareWithTools(item)) {
      const supportEl = this.node("div", "fa-app-addon-works-in");
      entry.supportEl = supportEl;
      this.renderSupportSection(supportEl, entry);
      children.push(supportEl);
    } else {
      entry.supportEl = null;
      this.dropButtons(entry.supportButtons);
      entry.supportButtons = [];
    }

    panel.replaceChildren(...children);
  }

  dropButtons(buttons) {
    if (!buttons?.length) return;
    const doomed = new Set(buttons);
    this.actionButtons = this.actionButtons.filter((btn) => !doomed.has(btn));
  }

  renderSupportSection(container, entry) {
    this.dropButtons(entry.supportButtons);
    entry.supportButtons = [];
    const item = entry.item;
    const itemId = String(item?.id || "");
    const itemName = String(item?.name || connectorId(item) || itemId);
    const children = [this.node("p", "fa-app-addon-panel-label", "Works in")];
    const cached = this.supportById.get(itemId);

    if (!cached) {
      this.supportById.set(itemId, { loading: true, tools: [], error: "" });
      children.push(this.node("p", "fa-app-addon-fact", "Checking tools\u2026"));
      container.replaceChildren(...children);
      void this.loadSupport(itemId, entry);
      return;
    }

    if (cached.loading) {
      children.push(this.node("p", "fa-app-addon-fact", "Checking tools\u2026"));
    } else if (cached.error) {
      children.push(this.node("p", "fa-app-addon-detail-error", cached.error));
      const sharedNames = Array.isArray(item?.shared_with) ? item.shared_with.filter(Boolean).map(String) : [];
      if (sharedNames.length) {
        const rmBtn = this.node("button", "fa-app-addon-btn fa-app-addon-btn--secondary", "Remove from other tools");
        rmBtn.type = "button";
        rmBtn.setAttribute("aria-label", `Remove ${itemName} from other tools`);
        rmBtn.disabled = this.isBusy();
        entry.supportButtons.push(rmBtn);
        this.actionButtons.push(rmBtn);
        rmBtn.addEventListener("click", () => void this.handleUnshare(itemId, itemName, sharedNames, entry));
        children.push(rmBtn);
      }
    } else {
      const installedTools = cached.tools.filter((row) => row && row.installed);
      if (!installedTools.length) {
        children.push(this.node("p", "fa-app-addon-fact", "No other supported tools found on this computer."));
      } else {
        const list = this.node("div", "fa-app-addon-tool-list");
        let ticked = this.tickedToolsById.get(itemId);
        if (!ticked) {
          ticked = new Set();
          this.tickedToolsById.set(itemId, ticked);
        }
        const safeId = itemId.replace(/[^a-zA-Z0-9_-]/g, "-");
        for (const row of installedTools) {
          const toolId = String(row.tool || "");
          const toolName = String(row.name || toolId);
          const isShared = Boolean(row.shared);
          const canShare = (row.level === "Works" || row.level === "Partly") && !isShared;
          const rowEl = this.node("div", "fa-app-addon-tool-row");

          if (canShare) {
            const box = this.node("input", "fa-app-addon-tool-check");
            box.type = "checkbox";
            box.id = `addon-share-${safeId}-${toolId.replace(/[^a-zA-Z0-9_-]/g, "-")}`;
            box.setAttribute("aria-label", `Share ${itemName} with ${toolName}`);
            box.checked = ticked.has(toolId);
            box.addEventListener("change", () => {
              if (box.checked) ticked.add(toolId);
              else ticked.delete(toolId);
            });
            rowEl.append(box);
          }

          rowEl.append(this.node("span", "fa-app-addon-tool-name", toolName));
          const levelText = isShared ? "Has it" : String(row.level || "");
          const levelMod = isShared
            ? "shared"
            : row.level === "Works"
              ? "works"
              : row.level === "Partly"
                ? "partly"
                : "none";
          rowEl.append(this.node("span", `fa-app-addon-tool-level fa-app-addon-tool-level--${levelMod}`, levelText));
          if (row.why) rowEl.append(this.node("span", "fa-app-addon-tool-why", String(row.why)));
          list.append(rowEl);
        }
        children.push(list);
      }

      const shareable = installedTools.some((r) => !r.shared && (r.level === "Works" || r.level === "Partly"));
      const sharedFromRows = installedTools.filter((r) => r.shared).map((r) => String(r.name || r.tool));
      const sharedFromItem = Array.isArray(item?.shared_with) ? item.shared_with.filter(Boolean).map(String) : [];
      const sharedNames = sharedFromRows.length ? sharedFromRows : sharedFromItem;
      if (shareable || sharedNames.length) {
        const btnRow = this.node("div", "fa-app-addon-tool-actions");
        if (shareable) {
          const shareBtn = this.node("button", "fa-app-addon-btn fa-app-addon-btn--primary", "Share with ticked tools");
          shareBtn.type = "button";
          shareBtn.setAttribute("aria-label", `Share ${itemName} with ticked tools`);
          shareBtn.disabled = this.isBusy();
          entry.supportButtons.push(shareBtn);
          this.actionButtons.push(shareBtn);
          shareBtn.addEventListener("click", () => void this.handleShare(entry));
          btnRow.append(shareBtn);
        }
        if (sharedNames.length) {
          const rmBtn = this.node("button", "fa-app-addon-btn fa-app-addon-btn--secondary", "Remove from other tools");
          rmBtn.type = "button";
          rmBtn.setAttribute("aria-label", `Remove ${itemName} from other tools`);
          rmBtn.disabled = this.isBusy();
          entry.supportButtons.push(rmBtn);
          this.actionButtons.push(rmBtn);
          rmBtn.addEventListener("click", () => void this.handleUnshare(itemId, itemName, sharedNames, entry));
          btnRow.append(rmBtn);
        }
        children.push(btnRow);
      }
    }

    const msg = this.shareMessages.get(itemId);
    if (msg) {
      const msgEl = this.node("p", "fa-app-addon-share-result", msg);
      msgEl.setAttribute("role", "status");
      children.push(msgEl);
    }

    container.replaceChildren(...children);
  }

  async loadSupport(itemId, entry) {
    const seq = (this.supportSeqById.get(itemId) || 0) + 1;
    this.supportSeqById.set(itemId, seq);
    try {
      const payload = await this.api.get("/addons/support", { id: itemId });
      if (seq !== this.supportSeqById.get(itemId)) return;
      const tools = Array.isArray(payload?.tools) ? payload.tools : [];
      this.supportById.set(itemId, { loading: false, tools, error: "" });
    } catch (error) {
      if (seq !== this.supportSeqById.get(itemId)) return;
      this.supportById.set(itemId, {
        loading: false,
        tools: [],
        error: error?.message || "Could not check other tools.",
      });
    }
    if (!this.openIds.has(itemId)) return;
    const current = this.entries.find((e) => String(e.item?.id || "") === itemId) || entry;
    if (current?.supportEl) this.renderSupportSection(current.supportEl, current);
  }

  async handleShare(entry) {
    if (this.isBusy()) return;
    const item = entry.item;
    const itemId = String(item?.id || "");
    const itemName = String(item?.name || connectorId(item) || itemId);
    const supportTools = this.supportById.get(itemId)?.tools || [];
    const ticked = this.tickedToolsById.get(itemId);
    if (!ticked || ticked.size === 0) return this.setStatus("Tick a tool first.");

    const selected = supportTools.filter(
      (row) => row && row.installed && (row.level === "Works" || row.level === "Partly") && !row.shared && ticked.has(row.tool),
    );
    if (!selected.length) return this.setStatus("Tick a tool first.");

    const pathLines = selected.map((row) => (row.where ? `${row.name}: ${row.where}` : String(row.name || row.tool)));
    if (!this.confirm(`Share ${itemName} with:\n${pathLines.join("\n")}`)) return;

    this.setBusy(true);
    try {
      const reply = await this.api.post("/addons/share", {
        id: itemId,
        tools: selected.map((row) => row.tool),
      });
      const results = Array.isArray(reply?.results) ? reply.results : [];
      if (reply?.ok === false && !results.length) {
        throw new Error(reply.reason || "Could not share.");
      }
      const text = formatShareResults(results, supportTools);
      this.shareMessages.set(itemId, text);
      this.setStatus(text || `Shared ${itemName}.`);
      for (const r of results) {
        if (r && (r.state === "shared" || r.state === "unchanged")) ticked.delete(r.tool);
      }
      if (ticked.size === 0) this.tickedToolsById.delete(itemId);
      this.invalidateSupport(itemId);
      this.setCardError(entry, "");
      await this.load();
      this.setBusy(false);
    } catch (error) {
      const reason = error?.message || "Could not share.";
      this.shareMessages.set(itemId, reason);
      this.setCardError(entry, reason);
      this.setStatus(`${itemName} could not be shared.`);
      this.setBusy(false);
      if (entry?.supportEl) this.renderSupportSection(entry.supportEl, entry);
    }
  }

  async handleUnshare(itemId, itemName, sharedNames, entry = null) {
    if (this.isBusy()) return;
    const where = sharedNames.length ? joinNames(sharedNames) : "other tools";
    if (!this.confirm(`Remove ${itemName} from ${where}?`)) return;
    this.setBusy(true);
    try {
      const reply = await this.api.post("/addons/unshare", { id: itemId });
      const results = Array.isArray(reply?.results) ? reply.results : [];
      if (reply?.ok === false && !results.length) {
        throw new Error(reply.reason || "Could not remove from other tools.");
      }
      const supportTools = this.supportById.get(itemId)?.tools || [];
      const namesById = new Map(supportTools.map((r) => [String(r?.tool || ""), String(r?.name || r?.tool || "")]));
      const failed = results.filter((r) => r && r.state !== "removed" && r.state !== "missing");
      if (failed.length) {
        const msg = failed
          .map((r) => `${namesById.get(String(r.tool || "")) || r.tool}: ${String(r.reason || "could not be removed").replace(/\.$/, "")}.`)
          .join(" ");
        this.shareMessages.set(itemId, msg);
        this.setStatus(`${itemName}: ${msg}`);
      } else {
        this.turnedOffShared.delete(itemId);
        this.shareMessages.set(itemId, `Removed from ${where}.`);
        this.setStatus(`Removed ${itemName} from ${where}.`);
      }
      this.invalidateSupport(itemId);
      this.tickedToolsById.delete(itemId);
      if (entry) this.setCardError(entry, "");
      await this.load();
      this.setBusy(false);
    } catch (error) {
      const reason = error?.message || "Could not remove from other tools.";
      if (entry) this.setCardError(entry, reason);
      this.setStatus(`${itemName} could not be removed from other tools.`);
      this.setBusy(false);
      if (entry?.supportEl) this.renderSupportSection(entry.supportEl, entry);
    }
  }

  async handleTurnOn(entry) {
    if (this.isBusy()) return;
    const item = entry.item;
    const id = connectorId(item);
    const name = String(item?.name || id);
    const publisher = String(item?.publisher || "Unknown");
    const command = String(item?.details?.command || "");
    const leaves = (Array.isArray(item?.leaves_computer) ? item.leaves_computer : []).join(", ");
    const message = `Turn on ${name} by ${publisher}?\nThis runs: ${command}\n${runsWhere(item)}\nLeaves this computer: ${leaves || "not stated"}${downloadsProgram(item) ? "\nIt downloads that program from the internet the first time." : ""}`;
    if (!this.confirm(message)) return;

    this.setBusy(true);
    this.setStatus(`Starting ${name}. This can take a few minutes the first time.`);
    try {
      const enabled = await this.api.post("/addons/setup/test", { id: `connector:${id}` }, { timeoutMs: ENABLE_TIMEOUT_MS });
      if (!enabled || typeof enabled !== "object") throw new Error("Could not start.");
      // Only an explicit yes counts: a reply that does not say ok is not "on".
      if (enabled.ok !== true) throw connectorFailure(enabled, "Could not start.");

      const count = Array.isArray(enabled?.tools) ? enabled.tools.length : 0;
      const toolWords = count === 1 ? "1 tool" : `${count} tools`;
      const itemId = String(item?.id || "");
      this.invalidateSupport(itemId);
      this.turnedOffShared.delete(itemId);
      this.shareMessages.delete(itemId);
      this.setCardError(entry, "");
      this.setStatus(`${name} is on. It offers ${toolWords}.`);
      await this.load();
      this.setBusy(false);
    } catch (error) {
      const words = error?.words ? String(error.words) : "";
      this.setCardError(entry, words ? String(error.detail || "") : error?.message || "Could not start.");
      this.setCardNote(entry, words || "Did not start, so it is still off. The reason is under Details.");
      this.setStatus(`${name} did not start, so it is still off.`);
      this.setBusy(false);
    }
  }

  async handleTurnOff(entry) {
    if (this.isBusy()) return;
    const item = entry.item;
    const itemId = String(item?.id || "");
    const id = connectorId(item);
    const name = String(item?.name || id);
    const supportTools = this.supportById.get(itemId)?.tools || [];
    const sharedFromSupport = supportTools.filter((r) => r?.shared).map((r) => String(r.name || r.tool));
    const sharedWith = Array.isArray(item?.shared_with) && item.shared_with.length
      ? item.shared_with.filter(Boolean).map(String)
      : sharedFromSupport;
    this.setBusy(true);
    try {
      const reply = await this.api.post("/connectors/disable", { id });
      if (reply?.ok === false) throw new Error(reply.reason || "Could not turn off.");
      this.setCardError(entry, "");
      this.invalidateSupport(itemId);
      this.tickedToolsById.delete(itemId);
      this.shareMessages.delete(itemId);
      if (sharedWith.length) this.turnedOffShared.set(itemId, sharedWith);
      else this.turnedOffShared.delete(itemId);
      this.setStatus(`${name} is off.`);
      await this.load();
      this.setBusy(false);
    } catch (error) {
      this.setCardError(entry, error?.message || "Could not turn off.");
      this.setStatus(`${name} could not be turned off.`);
      this.setBusy(false);
    }
  }
}
