import { escapeHtml, escapeAttr } from "../ui.js";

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
    ? `${currentObj.providerLabel} · ${currentObj.label}`
    : selectedModel
      ? selectedModel
      : "Select model";
  const triggerSub = selectedModel ? "chosen for this project" : "the front desk picks";

  const q = String(search || "").trim().toLowerCase();
  const visibleModels = flatModels.filter((m) => {
    if (activeRail === "favorites" && favSet.size > 0 && !q) {
      if (!favSet.has(m.id)) return false;
    } else if (activeRail && activeRail !== "favorites" && activeRail !== "all") {
      if (m.providerId !== activeRail) return false;
    }
    if (!q) return true;
    return (
      m.label.toLowerCase().includes(q)
      || m.id.toLowerCase().includes(q)
      || m.providerLabel.toLowerCase().includes(q)
    );
  });

  let popoverHtml = "";
  if (open) {
    const railButtons = [
      `<button type="button" class="fa-mp-rail-btn${activeRail === "favorites" ? " is-active" : ""}" data-action="model-rail-pick" data-rail="favorites" title="Favorites" aria-label="Favorites" aria-pressed="${activeRail === "favorites"}">★</button>`,
      `<button type="button" class="fa-mp-rail-btn${activeRail === "all" ? " is-active" : ""}" data-action="model-rail-pick" data-rail="all" title="All providers" aria-label="All providers" aria-pressed="${activeRail === "all"}">⊞</button>`,
      `<div class="fa-mp-rail-sep" aria-hidden="true"></div>`,
      ...railProviders.map((p) => {
        const active = activeRail === p.id;
        return `<button type="button" class="fa-mp-rail-btn${active ? " is-active" : ""}${p.available ? "" : " is-dim"}" data-action="model-rail-pick" data-rail="${escapeAttr(p.id)}" title="${escapeAttr(p.label)}" aria-label="${escapeAttr(p.label)}" aria-pressed="${active}">${escapeHtml(providerBadge(p.id))}</button>`;
      }),
    ].join("");

    const providerToggles = railProviders.length
      ? `<div class="fa-app-model-providers">${railProviders.map((p) =>
          `<label class="fa-app-model-provider"><input type="checkbox" data-action="toggle-provider" data-provider="${escapeAttr(p.id)}"${providerOn(p.id) ? " checked" : ""}> <span>${escapeHtml(p.label)}</span>${!p.available && p.reason ? `<em>${escapeHtml(p.reason)}</em>` : ""}</label>`,
        ).join("")}</div>`
      : "";

    let favIndex = 0;
    const autoRow = `<label class="fa-mp-row fa-app-model-row"><input type="radio" name="build-model" data-action="pick-model" value=""${selectedModel ? "" : " checked"}> <span class="fa-mp-name">Auto</span> <em class="fa-mp-meta">the front desk / routing agent decides</em></label>`;

    const rowsHtml = visibleModels.length
      ? visibleModels.map((m) => {
          const isFav = favSet.has(m.id);
          const isSel = m.id === selectedModel && (!selectedProvider || selectedProvider === m.providerId);
          let shortcut = "";
          if (isFav && favIndex < 4) {
            favIndex += 1;
            shortcut = `<kbd class="fa-mp-kbd">Ctrl+${favIndex}</kbd>`;
          }
          return `<div class="fa-mp-row${isSel ? " is-selected" : ""}${m.available ? "" : " is-disabled is-off"}">
            <input type="radio" name="build-model" data-action="pick-model" value="${escapeAttr(m.id)}"${m.id === selectedModel ? " checked" : ""}${m.available ? "" : " disabled"}>
            <button type="button" class="fa-mp-pick" data-action="pick-composer-model" data-model="${escapeAttr(m.id)}" data-provider="${escapeAttr(m.providerId)}"${m.available ? "" : " disabled"}>
              <span class="fa-mp-name">${escapeHtml(m.label)}</span>
              <span class="fa-mp-meta">${escapeHtml(m.tier)} · ${escapeHtml(m.providerLabel)}${m.available ? "" : ` (${escapeHtml(m.reason || "unavailable")})`}</span>
            </button>
            ${shortcut}
            <button type="button" class="fa-mp-star${isFav ? " is-fav" : ""}" data-action="toggle-model-fav" data-model="${escapeAttr(m.id)}" aria-label="${isFav ? "Remove favorite" : "Favorite model"}">${isFav ? "★" : "☆"}</button>
          </div>`;
        }).join("")
      : `<p class="fa-mp-empty">${modelsError ? escapeHtml(modelsError) : `No models match this filter. ${activeRail === "favorites" && favSet.size === 0 ? "Star any model to pin it to Favorites, or click All." : ""}`}</p>`;

    popoverHtml = `<div class="fa-mp-popover fa-app-model-menu" role="dialog" aria-label="Select model">
      <div class="fa-mp-head">
        <span>Select model</span>
        <button type="button" class="fa-mp-close" data-action="toggle-model-picker" aria-label="Close model picker">×</button>
      </div>
      <div class="fa-mp-body">
        <div class="fa-mp-rail" role="tablist" aria-label="Providers">${railButtons}</div>
        <div class="fa-mp-content">
          <div class="fa-mp-search-wrap">
            <input type="search" class="fa-mp-search" data-action="model-picker-search" placeholder="Search models…" value="${escapeAttr(search)}" autocomplete="off" spellcheck="false">
          </div>
          ${providerToggles}
          <div class="fa-mp-list">${autoRow}${rowsHtml}</div>
        </div>
      </div>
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
