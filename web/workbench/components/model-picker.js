import { escapeHtml, escapeAttr } from "../ui.js";
import { describeModel } from "./model-name.js";

export const ROUTE_OPTIONS = [
  ["auto", "Auto", "Faraday picks the best fit for this message."],
  ["deep", "Deep think", "Takes more time to think through bigger changes."],
  ["fast", "Fast", "Uses a quicker answer for simple requests."],
  ["private", "Private", "Nothing leaves this computer."],
];

function providerBadge(id) {
  const s = String(id || "p").toLowerCase();
  if (s.includes("ollama") || s.includes("local")) return "⌘";
  if (s.includes("claude") || s.includes("anthropic")) return "✳";
  if (s.includes("opencode")) return "◎";
  if (s.includes("qwen")) return "◈";
  if (s.includes("copilot")) return "◇";
  if (s.includes("antigravity")) return "▲";
  return s.slice(0, 1).toUpperCase();
}

/**
 * Render DeepAI Code-style composer routing mode pill + Select model popover,
 * preserving provider toggles and project model selection controls.
 */
export function renderModelPickerPopover({
  models = [],
  modelsError = "",
  selectedModel = "",
  selectedProvider = "",
  providerChoice = [],
  routingMode = "auto",
  favorites = [],
  search = "",
  open = false,
  activeRail = "favorites",
  routeMenuOpen = false,
  routeLocked = false,
  showRoute = true,
} = {}) {
  const catalogue = Array.isArray(models) ? models : [];
  const favSet = new Set(Array.isArray(favorites) ? favorites : []);
  const enabledProviders = new Set(Array.isArray(providerChoice) ? providerChoice.map(String) : []);
  const providerOn = (id) => enabledProviders.size === 0 || enabledProviders.has(String(id));
  const routeEntry = ROUTE_OPTIONS.find((r) => r[0] === routingMode) || ROUTE_OPTIONS[0];

  const flatModels = [];
  const railProviders = [];
  for (const p of catalogue) {
    const pid = String(p?.id || "local");
    const plabel = String(p?.label || pid);
    const hosted = Boolean(p?.hosted);
    const pAvail = p?.available !== false;
    const pModels = Array.isArray(p?.models) ? p.models : [];
    railProviders.push({ id: pid, label: plabel, hosted, available: pAvail, reason: String(p?.reason || "") });
    for (const m of pModels) {
      const mid = String(m?.id || m?.model || "");
      if (!mid) continue;
      flatModels.push({
        id: mid,
        label: String(m?.label || m?.model || mid),
        providerId: pid,
        providerLabel: plabel,
        hosted,
        available: pAvail && m?.available !== false && providerOn(pid),
        reason: String(m?.reason || p?.reason || ""),
        tier: hosted ? "Cloud" : "Local · Free",
      });
    }
  }

  const currentObj = flatModels.find((m) => m.id === selectedModel);
  const triggerLabel = currentObj
    ? describeModel(currentObj.id).text || currentObj.label
    : selectedModel
      ? describeModel(selectedModel).text || selectedModel
      : "Select model";
  const triggerSub = selectedModel ? "chosen for this project" : "Automatic (best match)";

  const q = String(search || "").trim().toLowerCase();
  const visibleModels = flatModels.filter((m) => {
    if (!q) return true;
    return (
      m.label.toLowerCase().includes(q)
      || m.id.toLowerCase().includes(q)
      || m.providerLabel.toLowerCase().includes(q)
    );
  });

  let popoverHtml = "";
  if (open) {
    const rowHtml = (m, shortcut = "") => {
      const isFav = favSet.has(m.id);
      const isSel = m.id === selectedModel && (!selectedProvider || selectedProvider === m.providerId);
      const named = describeModel(m.id);
      const name = named.text || m.label;
      return `<div class="fa-mp-row${isSel ? " is-selected" : ""}${m.available ? "" : " is-disabled is-off"}">
        <button type="button" class="fa-mp-pick" data-action="pick-composer-model" data-model="${escapeAttr(m.id)}" data-provider="${escapeAttr(m.providerId)}"${m.available ? "" : " disabled"}>
          <span class="fa-mp-name">${escapeHtml(name)}</span>
          <span class="fa-mp-meta">${escapeHtml(m.providerLabel)}</span>
        </button>
        ${shortcut}
        <button type="button" class="fa-mp-star${isFav ? " is-fav" : ""}" data-action="toggle-model-fav" data-model="${escapeAttr(m.id)}" aria-label="${isFav ? "Remove favorite" : "Favorite model"}">${isFav ? "★" : "☆"}</button>
      </div>`;
    };
    const group = (title, rows, note = "") => rows.length
      ? `<section class="fa-mp-group"><h3 class="fa-mp-group-title">${escapeHtml(title)}</h3>${note ? `<p class="fa-mp-group-note">${escapeHtml(note)}</p>` : ""}${rows.join("")}</section>`
      : "";

    const rail = ["all", "favorites", "local", "cloud"].includes(String(activeRail || "").toLowerCase())
      ? String(activeRail).toLowerCase()
      : "all";
    const showLocal = rail === "all" || rail === "favorites" || rail === "local";
    const showCloud = rail === "all" || rail === "favorites" || rail === "cloud";

    const searching = Boolean(q);
    const favoriteRows = searching
      ? []
      : flatModels.filter((m) => favSet.has(m.id) && (rail === "local" ? !m.hosted : rail === "cloud" ? m.hosted : true));
    let favIndex = 0;
    const favoriteHtml = favoriteRows.map((m) => {
      favIndex += 1;
      return rowHtml(m, favIndex <= 4 ? `<kbd class="fa-mp-kbd">Ctrl+${favIndex}</kbd>` : "");
    });
    const shown = new Set(favoriteRows.map((m) => m.id));
    const rest = visibleModels.filter((m) => !shown.has(m.id));
    const localRows = showLocal ? rest.filter((m) => !m.hosted).map((m) => rowHtml(m)) : [];
    const cloudGroups = showCloud
      ? railProviders
          .filter((p) => p.hosted)
          .map((p) => {
            const rows = rest.filter((m) => m.providerId === p.id);
            return group(p.label, rows.map((m) => rowHtml(m)), p.available ? "" : p.reason || "Unavailable");
          })
          .join("")
      : "";

    const providerToggles = railProviders.length
      ? `<details class="fa-mp-providers"><summary>Providers to use</summary><div class="fa-app-model-providers">${railProviders.map((p) =>
          `<label class="fa-app-model-provider"><input type="checkbox" data-action="toggle-provider" data-provider="${escapeAttr(p.id)}"${providerOn(p.id) ? " checked" : ""}> <span>${escapeHtml(p.label)}</span></label>`,
        ).join("")}</div></details>`
      : "";

    const autoRow = `<div class="fa-mp-row fa-mp-auto${selectedModel ? "" : " is-selected"}">
      <button type="button" class="fa-mp-pick" data-action="pick-composer-model" data-model="" data-provider="">
        <span class="fa-mp-name">Auto</span><span class="fa-mp-meta">Faraday picks for each message</span>
      </button>
    </div>`;

    const body = [
      group("Favorites", favoriteHtml),
      showLocal ? group("On this computer", localRows) : "",
      showCloud ? cloudGroups : "",
    ].join("");
    const empty = body
      ? ""
      : `<p class="fa-mp-empty">${modelsError ? escapeHtml(modelsError) : searching ? "No models match that search." : "No models are set up yet."}</p>`;

    popoverHtml = `<div class="fa-mp-popover fa-app-model-menu" role="dialog" aria-label="Select model">
      <div class="fa-mp-head">
        <input type="search" class="fa-mp-search" data-action="model-picker-search" placeholder="Search models" aria-label="Search models" value="${escapeAttr(search)}" autocomplete="off" spellcheck="false">
        <button type="button" class="fa-mp-close" data-action="toggle-model-picker" aria-label="Close model picker">×</button>
      </div>
      <div class="fa-mp-list">${searching ? "" : autoRow}${body}${empty}</div>
      ${providerToggles}
    </div>`;
  }

  const routeMenuItems = ROUTE_OPTIONS.map(([id, label, hint]) =>
    `<button type="button" role="option" data-action="pick-route" data-route="${escapeAttr(id)}" aria-selected="${routingMode === id}">${escapeHtml(label)}<span>${escapeHtml(hint)}</span></button>`
  ).join("");

  return `<div class="fa-composer-controls">
    ${showRoute ? `<div class="fa-route-anchor">
      <button type="button" class="fa-composer-pill" data-action="composer-route-mode" aria-haspopup="listbox" aria-expanded="${routeMenuOpen}" title="${escapeAttr(routeEntry[2])}"${routeLocked ? " disabled" : ""}>
        <span>${escapeHtml(routeEntry[1])}</span>
        <span aria-hidden="true">▾</span>
      </button>
      ${routeMenuOpen ? `<div class="fa-mp-popover fa-route-menu" role="listbox" aria-label="How Faraday should answer">${routeMenuItems}</div>` : ""}
    </div>` : ""}
    <div class="fa-mp-anchor">
      <button type="button" class="fa-composer-pill fa-mp-trigger${selectedModel ? " has-model" : ""}" data-action="model-box" aria-haspopup="dialog" aria-expanded="${open}" title="Choose provider and model for this chat">
        <span>${escapeHtml(triggerLabel)}</span>
        <span class="fa-app-model-sub">${escapeHtml(triggerSub)}</span>
        <span aria-hidden="true">▾</span>
      </button>
      ${popoverHtml}
    </div>
  </div>`;
}
