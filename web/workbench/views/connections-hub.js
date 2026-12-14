/** Connections Hub view: AI assistants, memory sharing, tools, and optional developer/MCP panels. */

import { escapeAttr, escapeHtml } from "../ui.js";
import { renderMarket } from "./market.js";
import { renderApiKeys } from "./api-keys.js";

/**
 * Catalog of AI coding assistants and local/free model providers surfaced in Connections.
 * @type {ReadonlyArray<Readonly<{
 *   id: string,
 *   name: string,
 *   summary: string,
 *   addonId?: string,
 *   freeTier: boolean,
 *   backendGap?: boolean,
 *   gapBadge?: string,
 *   setupPrompt?: string,
 *   helpers?: string[],
 *   localModels?: boolean,
 * }>>}
 */
export const AI_ASSISTANTS = Object.freeze([
  Object.freeze({
    id: "claude",
    helpers: ["claude"],
    name: "Claude Code",
    summary: "CLI & plugin sync",
    addonId: "connector:claude",
    freeTier: false,
  }),
  Object.freeze({
    id: "antigravity",
    helpers: ["antigravity", "antigravity-hydrogen", "antigravity-sonnet", "antigravity-opus", "antigravity-gpt"],
    name: "Antigravity",
    summary: "Google's agent CLI (replaces Gemini CLI) via Google AI Pro",
    addonId: "connector:antigravity",
    freeTier: false,
    setupPrompt: "Help me check and set up Antigravity so I can use free multi-model capacity.",
  }),
  Object.freeze({
    id: "opencode",
    helpers: ["opencode-zen", "opencode-mimo", "opencode"],
    name: "OpenCode Free",
    summary: "Zero-cost cloud models (Zen / MiMo)",
    addonId: "connector:opencode",
    freeTier: true,
    setupPrompt: "Help me set up OpenCode Free with zero-cost cloud models.",
  }),
  Object.freeze({
    id: "copilot",
    helpers: ["copilot", "copilot-review"],
    name: "GitHub Copilot",
    summary: "GitHub coding assistant",
    addonId: "connector:copilot",
    freeTier: false,
  }),
  Object.freeze({
    id: "qwen",
    helpers: ["qwen"],
    name: "Qwen Code",
    summary: "OpenRouter free tier",
    addonId: "connector:qwen",
    freeTier: true,
    setupPrompt: "Help me set up Qwen Code using the OpenRouter free tier.",
  }),
  Object.freeze({
    id: "hermes",
    helpers: ["hermes"],
    name: "Hermes Agent",
    summary: "Local fallback skill agent",
    addonId: "connector:hermes",
    freeTier: true,
    setupPrompt: "Help me check and configure Hermes Agent as a local fallback skill agent.",
  }),
  Object.freeze({
    id: "ollama",
    localModels: true,
    name: "Ollama Local",
    summary: "Private models on your GPU",
    addonId: "local",
    freeTier: true,
    setupPrompt: "Help me set up Ollama Local so I can run private models on my GPU.",
  }),
  Object.freeze({
    id: "codex",
    name: "OpenAI Codex",
    summary: "Opt-in Codex App Server adapter & AGENTS.md memory export",
    freeTier: false,
    optIn: true,
    gapBadge: "Opt-in (CLI)",
  }),
  Object.freeze({
    id: "grok",
    name: "Grok",
    summary: "Opt-in stateless xAI Grok provider (requires XAI_API_KEY)",
    freeTier: false,
    optIn: true,
    gapBadge: "Opt-in (API key)",
  }),
]);

/**
 * Tab definitions for the Connections Hub navigation bar.
 * @type {ReadonlyArray<readonly [string, string]>}
 */
export const CONNECTIONS_TABS = Object.freeze([
  ["assistants", "AI Assistants"],
  ["tools", "Apps & Tools"],
  ["developer", "Developer & MCP"],
]);

const STATUS_TONES = Object.freeze({
  Connected: "ok",
  Ready: "ok",
  Paused: "warn",
  "Needs sign-in": "warn",
  "Not installed": "muted",
  "Not running": "muted",
  Unavailable: "muted",
  "Checking": "muted",
  "Opt-in": "muted",
  "Coming soon": "muted",
  "Not set up": "muted",
});

// Best first: one ready helper makes the card ready.
const HELPER_ORDER = ["ready", "resting", "needs_sign_in", "not_installed", "not_scriptable", "blocked"];
const HELPER_STATUS = Object.freeze({
  ready: "Ready",
  resting: "Paused",
  needs_sign_in: "Needs sign-in",
  not_installed: "Not installed",
  not_scriptable: "Unavailable",
  blocked: "Unavailable",
});

function cardState(status, detail = "") {
  return { status, tone: STATUS_TONES[status], detail: String(detail || "") };
}

/** The measured state of a catalogued assistant by id, or null when it has nothing to measure. */
export function measuredAssistantState(id, setup) {
  const assistant = AI_ASSISTANTS.find((item) => item.id === id);
  if (!assistant || !(assistant.helpers || assistant.localModels)) return null;
  return measuredState(assistant, setup);
}

// What Faraday measured: the helpers' states and the local models Ollama answers with.
function measuredState(assistant, setup) {
  if (!setup || typeof setup !== "object") return cardState("Checking");
  if (assistant.localModels) {
    const count = Number(setup.local_models) || 0;
    return count > 0
      ? cardState("Ready", `${count} local model${count === 1 ? "" : "s"}`)
      : cardState("Not running", "Ollama is not answering on this computer.");
  }
  const rows = asArray(setup.helpers).filter((row) => assistant.helpers.includes(String(row?.name || "")));
  if (!rows.length) return cardState("Not set up");
  rows.sort((a, b) => HELPER_ORDER.indexOf(a.state) - HELPER_ORDER.indexOf(b.state));
  const best = rows[0];
  const status = HELPER_STATUS[best.state] || "Unavailable";
  return cardState(status, status === "Ready" ? "" : best.reason);
}

function asArray(value) {
  return Array.isArray(value) ? value : [];
}

function escapeRegex(text) {
  return String(text || "").replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

function matchesAssistantText(text, assistant) {
  const value = String(text || "");
  if (!value) return false;
  return new RegExp(`\\b${escapeRegex(assistant.id)}\\b`, "i").test(value);
}

function findMatchingAddon(addonsItems, assistant) {
  if (!assistant.addonId) return null;
  const targetAddonId = assistant.addonId.toLowerCase();
  const targetId = assistant.id.toLowerCase();
  return asArray(addonsItems).find((item) => {
    const id = String(item?.id || "").toLowerCase();
    return Boolean(id) && (id === targetAddonId || id === targetId);
  }) || null;
}

function findMatchingEntry(entries, assistant, labelKey = "label") {
  const targetAddonId = String(assistant.addonId || "").toLowerCase();
  const targetId = assistant.id.toLowerCase();
  return asArray(entries).find((entry) => {
    const entryId = String(entry?.id || "").toLowerCase();
    const addonId = String(entry?.addon_id || entry?.addonId || "").toLowerCase();
    if (entryId && (entryId === targetId || (targetAddonId && entryId === targetAddonId))) return true;
    if (addonId && targetAddonId && addonId === targetAddonId) return true;
    return matchesAssistantText(entry?.[labelKey], assistant);
  }) || null;
}

function deriveAssistantState(assistant, addonsItems, needs, steps, setup) {
  if (assistant.optIn) {
    return {
      status: "Opt-in",
      tone: STATUS_TONES["Opt-in"],
      detail: assistant.summary || "",
    };
  }
  if (assistant.backendGap) {
    return {
      status: "Coming soon",
      tone: STATUS_TONES["Coming soon"],
      detail: "",
    };
  }

  if (assistant.helpers || assistant.localModels) return measuredState(assistant, setup);

  const addon = findMatchingAddon(addonsItems, assistant);
  const need = findMatchingEntry(needs, assistant, "label");
  const step = findMatchingEntry(steps, assistant, "label");
  const addonState = String(addon?.state || "").toLowerCase();

  if (addonState === "on" || addonState === "built_in" || addon?.connected === true || step?.done === true) {
    return {
      status: "Connected",
      tone: STATUS_TONES.Connected,
      detail: String(addon?.summary || step?.label || ""),
    };
  }

  if (addonState === "needs_you" || need) {
    return {
      status: "Needs sign-in",
      tone: STATUS_TONES["Needs sign-in"],
      detail: String(need?.how || need?.label || addon?.summary || ""),
    };
  }

  return {
    status: "Not set up",
    tone: STATUS_TONES["Not set up"],
    detail: String((!step?.done && step?.hint) || addon?.summary || ""),
  };
}

function renderMemoryCard(memorySyncNotice) {
  const noticeText = typeof memorySyncNotice === "string"
    ? memorySyncNotice.trim()
    : String(memorySyncNotice?.message || memorySyncNotice?.text || "").trim();
  const noticeHtml = noticeText
    ? `<p class="fa-connections-sync-status" role="status">${escapeHtml(noticeText)}</p>`
    : "";

  return `<article class="fa-connections-memory-card">
    <div class="fa-connections-memory-copy">
      <h2>Memory &amp; style sharing</h2>
      <p>Copies your <code>USER.md</code> and <code>MEMORY.md</code> preferences to assistants that read them, without overwriting their own notes. Nothing is shared until you run <code>faraday memory --export claude-home</code> (or <code>codex-home</code>) in a terminal.</p>
      ${noticeHtml}
    </div>
    <div class="fa-connections-memory-actions">
      <button type="button" class="fa-connections-btn fa-connections-btn--primary" data-action="sync-memory-export">Show me how</button>
    </div>
  </article>`;
}

function renderAssistantActions(assistant, status) {
  if (assistant.optIn || assistant.backendGap) {
    const badge = assistant.gapBadge || (assistant.optIn ? "Opt-in" : "Planned");
    return `<span class="fa-connections-gap-badge">${escapeHtml(badge)}</span>`;
  }

  const addonAttr = assistant.addonId ? ` data-addon-id="${escapeAttr(assistant.addonId)}"` : "";
  const isConnected = status === "Connected" || status === "Ready";
  const primaryLabel = isConnected ? "Manage" : "Connect";
  const primaryClass = isConnected ? "fa-connections-btn" : "fa-connections-btn fa-connections-btn--primary";
  // Assistants Faraday can measure sign in through their own program (components/helper-signin.js).
  const primaryButton = assistant.helpers || assistant.localModels
    ? `<button type="button" class="${primaryClass}" data-action="signin-open" data-assistant="${escapeAttr(assistant.id)}">${primaryLabel}</button>`
    : `<button type="button" class="${primaryClass}" data-action="open-addon-tab"${addonAttr}>${primaryLabel}</button>`;

  if (!isConnected && assistant.freeTier && assistant.setupPrompt) {
    return `${primaryButton}<button type="button" class="fa-connections-btn fa-connections-btn--quiet" data-action="starter-prompt" data-prompt="${escapeAttr(assistant.setupPrompt)}">Ask Faraday</button>`;
  }

  return primaryButton;
}

function renderAssistantCard(assistant, addonsItems, needs, steps, setup) {
  const { status, tone, detail } = deriveAssistantState(assistant, addonsItems, needs, steps, setup);
  const freeBadge = assistant.freeTier
    ? '<span class="fa-connections-tier-badge">Free tier</span>'
    : "";
  const detailHtml = detail && detail !== assistant.summary
    ? `<p class="fa-connections-card-detail">${escapeHtml(detail)}</p>`
    : "";

  return `<article class="fa-connections-card" data-assistant-id="${escapeAttr(assistant.id)}">
    <div class="fa-connections-card-head">
      <div class="fa-connections-card-title">
        <h3>${escapeHtml(assistant.name)}</h3>
        ${freeBadge}
      </div>
      <span class="fa-connections-status fa-connections-status--${escapeAttr(tone)}">${escapeHtml(status)}</span>
    </div>
    <p class="fa-connections-card-summary">${escapeHtml(assistant.summary)}</p>
    ${detailHtml}
    <div class="fa-connections-card-actions">
      ${renderAssistantActions(assistant, status)}
    </div>
  </article>`;
}

function renderAssistantsPanel(state) {
  const addonsItems = asArray(state.addonsItems);
  const needs = asArray(state.setup?.needs);
  const steps = asArray(state.setup?.steps);
  const cards = AI_ASSISTANTS
    .map((assistant) => renderAssistantCard(assistant, addonsItems, needs, steps, state.setup))
    .join("");

  return `<div class="fa-connections-assistants">
    <div class="fa-connections-assistants-head">
      <button type="button" class="fa-connections-btn fa-connections-btn--primary" data-action="signin-open">Add an assistant</button>
    </div>
    ${renderMemoryCard(state.memorySyncNotice)}
    <div class="fa-connections-grid">${cards}</div>
  </div>`;
}

function renderToolsPanel(addonsItems = [], marketFilter = "catalog") {
  const items = Array.isArray(addonsItems) ? addonsItems : [];
  const featured = items.find((i) => i?.id && i.state !== "built_in") || {
    id: "playwright",
    name: "Browser (Playwright)",
    summary: "Open live web pages, inspect UI flows, and verify changes automatically.",
    state: "off",
  };
  const isInstalled = featured.state === "on" || featured.state === "built_in";
  const activeFilter = marketFilter === "installed" ? "installed" : "catalog";
  return `<div class="fa-connections-tools">
    <div class="fa-market-hero-head">
      <div>
        <h2>Catalog &amp; Customizations</h2>
        <p>Browse apps, connectors, MCP servers, and local skills in one place. Faraday asks before taking action.</p>
      </div>
      <div class="fa-market-seg" role="tablist" aria-label="Catalog view">
        <button type="button" role="tab" id="fa-market-tab-catalog" class="fa-market-seg-btn${activeFilter !== "installed" ? " is-active" : ""}" data-action="market-view-filter" data-filter="catalog" aria-selected="${activeFilter !== "installed"}" aria-controls="fa-market-panel-catalog">Catalog</button>
        <button type="button" role="tab" id="fa-market-tab-installed" class="fa-market-seg-btn${activeFilter === "installed" ? " is-active" : ""}" data-action="market-view-filter" data-filter="installed" aria-selected="${activeFilter === "installed"}" aria-controls="fa-market-panel-installed">Installed</button>
      </div>
    </div>
    <div id="fa-market-panel-${activeFilter}" role="tabpanel" aria-labelledby="fa-market-tab-${activeFilter}">
    ${activeFilter === "installed" && !isInstalled ? "" : `<div class="fa-market-featured">
      <div class="fa-market-featured-art" aria-hidden="true">
        <span class="fa-market-art-tile">✦</span>
        <span class="fa-market-art-tile">⌘</span>
        <span class="fa-market-art-tile">◆</span>
      </div>
      <div class="fa-market-featured-copy">
        <span class="fa-market-badge">Featured</span>
        <h3>${escapeHtml(featured.name || "Featured Tool")}</h3>
        <p>${escapeHtml(featured.summary || "Connect external apps and workflows directly into Faraday.")}</p>
        <div class="fa-market-featured-actions">
          ${isInstalled
            ? `<button type="button" class="fa-app-primary" data-action="addon-feature" data-addon-id="${escapeAttr(featured.id)}" data-mode="manage">Manage</button>`
            : `<button type="button" class="fa-app-primary" data-action="addon-feature" data-addon-id="${escapeAttr(featured.id)}" data-mode="turn-on">Turn on</button>`}
          <button type="button" class="fa-app-secondary" data-action="addon-feature" data-addon-id="${escapeAttr(featured.id)}" data-mode="advanced">Advanced</button>
        </div>
      </div>
    </div>`}
    <div id="fa-app-addons"></div>
    </div>
  </div>`;
}

function renderDeveloperPanel(marketState) {
  return `<div class="fa-connections-developer">
    <div id="fa-app-directories"></div>
    ${renderMarket(marketState || {})}
    <div id="fa-app-services-mount"></div>
  </div>`;
}

function renderTabBar(activeTab, showDevTools, isBeginner) {
  const visibleTabs = CONNECTIONS_TABS.filter(([id]) => id !== "developer" || showDevTools);
  const tabButtons = visibleTabs.map(([id, label]) => {
    const selected = id === activeTab;
    return `<button type="button" role="tab" id="fa-connections-tab-${escapeAttr(id)}" class="fa-connections-tab${selected ? " is-active" : ""}" data-action="connections-tab" data-connections-tab="${escapeAttr(id)}" aria-selected="${selected ? "true" : "false"}" aria-controls="fa-connections-panel-${escapeAttr(id)}">${escapeHtml(label)}</button>`;
  }).join("");

  const devToggle = isBeginner
    ? `<button type="button" class="fa-connections-dev-toggle" data-action="toggle-dev-tools" aria-pressed="${showDevTools ? "true" : "false"}">${showDevTools ? "Hide developer tools" : "Show developer tools"}</button>`
    : "";

  return `<div class="fa-connections-bar">
    <div class="fa-connections-tabs" role="tablist" aria-label="Connection categories">${tabButtons}</div>
    ${devToggle}
  </div>`;
}

/**
 * Render the unified Connections Hub surface.
 * @param {object} [state]
 * @returns {string}
 */
export function renderConnectionsHub(state = {}) {
  const s = state && typeof state === "object" ? state : {};
  const showDevTools = Boolean(s.showDevTools);
  const experienceLevel = String(s.experienceLevel ?? s.setup?.experience_level ?? "know_a_little");
  const isBeginner = experienceLevel !== "developer";
  const requestedTab = String(s.activeTab || "assistants");
  const visibleIds = CONNECTIONS_TABS
    .filter(([id]) => id !== "developer" || showDevTools)
    .map(([id]) => id);
  const activeTab = visibleIds.includes(requestedTab) ? requestedTab : "assistants";

  let panel = "";
  if (activeTab === "tools") {
    panel = renderToolsPanel(s.addonsItems, s.marketViewFilter || "catalog");
  } else if (activeTab === "developer") {
    panel = renderDeveloperPanel(s.marketState);
  } else {
    panel = renderAssistantsPanel(s);
  }

  return `<section class="fa-connections-hub" aria-label="Connections">
    <header class="fa-connections-header">
      <div class="fa-connections-heading">
        <h1>Connections</h1>
        <p class="fa-connections-subtitle">Connect AI assistants, external apps, and API keys in one place.</p>
      </div>
      <button type="button" class="fa-connections-back" data-action="close-connections">Back to Build</button>
    </header>
    ${renderTabBar(activeTab, showDevTools, isBeginner)}
    <div id="fa-connections-panel-${escapeAttr(activeTab)}" class="fa-connections-body" role="tabpanel" aria-labelledby="fa-connections-tab-${escapeAttr(activeTab)}">${panel}</div>
    ${activeTab === "assistants" || activeTab === "tools" ? renderApiKeys({ keys: s.apiKeys?.keys ?? [], log: s.apiKeys?.log ?? [], error: s.keysError, editing: s.keyEditing, confirmRemove: s.keyConfirmRemove, notice: s.keysNotice, loaded: s.apiKeys !== null }) : ""}
  </section>`;
}
