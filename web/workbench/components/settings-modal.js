import { escapeAttr, escapeHtml, fmtTime, icon } from "../ui.js";
import { renderMascotPreview } from "./mascot-tutor.js";
import { renderThemeBuilder } from "./theme-builder-ui.js";
import { sanitizeCustom } from "./theme-builder.js";
import { renderUsageHub } from "../views/usage-hub.js";
import { renderStandingGrants } from "./approval.js";

/** Available visual themes for the Faraday workbench. */
export const THEMES = [
  {
    id: "nebula-dark",
    label: "Nebula Dark",
    subtitle: "Deep midnight navy with ember orange & gold",
    swatches: ["#000c23", "#e97425", "#f0d23b"],
  },
  {
    id: "nebula-light",
    label: "Nebula Light",
    subtitle: "Clean alabaster with cobalt & orange",
    swatches: ["#f8f9fb", "#0284c7", "#d95d16"],
  },
  {
    id: "obsidian",
    label: "Warm Obsidian",
    subtitle: "Charcoal warmth inspired by Claude",
    swatches: ["#191918", "#d97757", "#6bb5ff"],
  },
  {
    id: "slate",
    label: "Cool Slate",
    subtitle: "Crisp neutral zinc inspired by Freebuff",
    swatches: ["#0f1115", "#7dd3fc", "#fb923c"],
  },
  {
    id: "custom",
    label: "Custom",
    subtitle: "Your own three colours, set below",
    swatches: ["#000c23", "#e97425", "#f0d23b"],
  },
];

/** Navigation tabs shown inside the Settings modal. */
export const SETTINGS_TABS = [
  ["general", "General"],
  ["team", "Team"],
  ["appearance", "Appearance"],
  ["tutor", "Mascot tutor"],
  ["usage", "Usage & Activity"],
  ["safety", "Safety & System"],
];

const EXPERIENCE_LEVELS = [
  {
    id: "never_coded",
    label: "Never coded",
    description: "Plain English, step-by-step guidance, and zero jargon.",
  },
  {
    id: "know_a_little",
    label: "Know a little",
    description: "Friendly explanations with helpful control over files and previews.",
  },
  {
    id: "developer",
    label: "Developer",
    description: "Full technical details, diffs, commands, and model routing.",
  },
];

const WALLPAPERS = [
  { id: "off", label: "Off", description: "Solid theme background" },
  { id: "nebula", label: "Nebula", description: "Soft cosmic backdrop" },
];

const MASCOT_CHOICES = [
  {
    id: "nebula",
    name: "Nebula",
    tagline: "Calm cosmic guide who keeps every step clear.",
    mark: '<circle cx="16" cy="16" r="11" fill="#5cc8ff" fill-opacity="0.18" stroke="#5cc8ff" stroke-width="1.6"/><circle cx="16" cy="16" r="4.5" fill="#5cc8ff"/><path d="M6 19c4 3.5 16-3 20-7" stroke="#ff8c42" stroke-width="1.5" stroke-linecap="round"/>',
  },
  {
    id: "sparky",
    name: "Sparky",
    tagline: "Upbeat builder who celebrates quick wins and prototypes.",
    mark: '<path d="M17.5 4L9.5 17h6l-1.5 11L23 15h-6z" fill="#ff8c42" fill-opacity="0.22" stroke="#ff8c42" stroke-width="1.6" stroke-linejoin="round"/>',
  },
  {
    id: "vesper",
    name: "Vesper",
    tagline: "Thoughtful owl who explains the why behind every choice.",
    mark: '<rect x="7" y="7" width="18" height="18" rx="7" fill="#a78bfa" fill-opacity="0.18" stroke="#a78bfa" stroke-width="1.6"/><circle cx="12.5" cy="15" r="1.8" fill="#a78bfa"/><circle cx="19.5" cy="15" r="1.8" fill="#a78bfa"/><path d="M14.5 19.5l1.5 1.5 1.5-1.5" stroke="#a78bfa" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/>',
  },
];

const SECRET_KEY = /secret|token|password|passwd|credential|api_?key|private/i;

function clampPct(value) {
  const num = Number(value);
  if (!Number.isFinite(num)) return null;
  return Math.max(0, Math.min(100, Math.round(num)));
}

function renderToggleRow({ action, label, description = "", checked = false }) {
  return `<div class="fa-settings-row">
    <div class="fa-settings-row-copy">
      <strong>${escapeHtml(label)}</strong>
      ${description ? `<small>${escapeHtml(description)}</small>` : ""}
    </div>
    <button type="button" role="switch" aria-checked="${Boolean(checked)}" class="fa-switch${checked ? " is-on" : ""}" data-action="${escapeAttr(action)}">
      <span class="fa-switch-knob" aria-hidden="true"></span>
      <span>${checked ? "On" : "Off"}</span>
    </button>
  </div>`;
}

function renderGeneralTab(state) {
  const selectedLevel = EXPERIENCE_LEVELS.some((c) => c.id === state.experienceLevel)
    ? state.experienceLevel
    : EXPERIENCE_LEVELS.some((c) => c.id === state.setup?.experience_level)
      ? state.setup.experience_level
      : "know_a_little";
  const showTech = Boolean(state.showTechnical ?? state.showTech ?? state.show_technical);
  const experienceErr = state.experienceError
    ? `<p class="fa-app-experience-error" role="alert">${escapeHtml(state.experienceError)}</p>`
    : "";

  const levelCards = EXPERIENCE_LEVELS.map((choice) => {
    const active = choice.id === selectedLevel;
    return `<button type="button" role="radio" aria-checked="${active}" class="fa-choice-card${active ? " is-active" : ""}" data-action="set-experience" data-level="${escapeAttr(choice.id)}">
      <strong>${escapeHtml(choice.label)}</strong>
      <span>${escapeHtml(choice.description)}</span>
    </button>`;
  }).join("");

  return `<div id="fa-settings-panel-general" class="fa-settings-panel" role="tabpanel" aria-label="General" aria-labelledby="fa-settings-tab-general">
    <section class="fa-settings-group">
      <h3>Experience level</h3>
      <p class="fa-settings-help">Choose how much technical detail Faraday shows while you build.</p>
      <div class="fa-choice-grid" role="radiogroup" aria-label="Experience level">${levelCards}</div>
      ${experienceErr}
    </section>
    <section class="fa-settings-group">
      <h3>Interface detail</h3>
      ${renderToggleRow({
        action: "toggle-show-tech",
        label: "Show technical details everywhere",
        description: "Reveal raw file paths, command output, and model routing controls even in beginner mode.",
        checked: showTech,
      })}
    </section>
    <section class="fa-settings-group">
      <h3>Welcome guide</h3>
      <div class="fa-settings-row">
        <div class="fa-settings-row-copy">
          <strong>Need a fresh tour?</strong>
          <small>Re-run the 3-step setup to pick a mascot, review AI connections, or start a guided project.</small>
        </div>
        <button type="button" class="fa-app-secondary" data-action="wizard-reopen">Run Welcome Setup again</button>
      </div>
    </section>
  </div>`;
}

function renderAppearanceTab(state) {
  const currentTheme = THEMES.some((t) => t.id === state.theme) ? state.theme : "nebula-dark";
  const reducedMotion = Boolean(state.reducedMotion);
  const currentWallpaper = WALLPAPERS.some((w) => w.id === state.wallpaper) ? state.wallpaper : "off";

  const customColors = sanitizeCustom(state.customTheme);
  const themeCards = THEMES.map((theme) => {
    const active = theme.id === currentTheme;
    const swatchList = theme.id === "custom" ? [customColors.primary, customColors.secondary, customColors.tertiary] : theme.swatches;
    const swatches = swatchList
      .map((hex) => `<span class="fa-theme-swatch" style="background:${escapeAttr(hex)}" aria-hidden="true"></span>`)
      .join("");
    return `<button type="button" aria-pressed="${active}" class="fa-theme-card${active ? " is-active" : ""}" data-action="pick-theme" data-theme="${escapeAttr(theme.id)}">
      <div class="fa-theme-swatches">${swatches}</div>
      <div class="fa-theme-copy">
        <strong>${escapeHtml(theme.label)}</strong>
        <small>${escapeHtml(theme.subtitle)}</small>
      </div>
    </button>`;
  }).join("");

  const wallpaperButtons = WALLPAPERS.map((wp) => {
    const active = wp.id === currentWallpaper;
    return `<button type="button" role="radio" aria-checked="${active}" class="fa-choice-card${active ? " is-active" : ""}" data-action="pick-wallpaper" data-wallpaper="${escapeAttr(wp.id)}">
      <strong>${escapeHtml(wp.label)}</strong>
      <span>${escapeHtml(wp.description)}</span>
    </button>`;
  }).join("");

  return `<div id="fa-settings-panel-appearance" class="fa-settings-panel" role="tabpanel" aria-label="Appearance" aria-labelledby="fa-settings-tab-appearance">
    <section class="fa-settings-group">
      <h3>Color theme</h3>
      <div class="fa-theme-grid">${themeCards}</div>
    </section>
    ${renderThemeBuilder(state)}
    <section class="fa-settings-group">
      <h3>Wallpaper &amp; backdrop</h3>
      <div class="fa-choice-grid" role="radiogroup" aria-label="Wallpaper backdrop">${wallpaperButtons}</div>
    </section>
    <section class="fa-settings-group">
      <h3>Motion</h3>
      ${renderToggleRow({
        action: "toggle-reduced-motion",
        label: "Reduced Motion",
        description: "Pause animated backdrops and keep transitions minimal.",
        checked: reducedMotion,
      })}
    </section>
  </div>`;
}

function renderTutorTab(state) {
  const mascotVisible = state.mascotVisible !== false;
  const tutorEnabled = Boolean(state.tutorEnabled ?? state.tutor?.enabled);
  const tutorCodingTips = Boolean(state.tutorCodingTips ?? state.tutor?.codingTips);
  const selectedMascot = MASCOT_CHOICES.some((m) => m.id === (state.tutorMascot || state.tutor?.mascot))
    ? (state.tutorMascot || state.tutor?.mascot)
    : "nebula";

  const mascotCards = MASCOT_CHOICES.map((mascot) => {
    const active = mascot.id === selectedMascot;
    return `<button type="button" role="radio" aria-checked="${active}" class="fa-mascot-card${active ? " is-active" : ""}" data-action="pick-tutor-mascot" data-mascot="${escapeAttr(mascot.id)}">
      ${renderMascotPreview(mascot)}
      <span class="fa-mascot-copy">
        <strong>${escapeHtml(mascot.name)}</strong>
        <small>${escapeHtml(mascot.tagline)}</small>
      </span>
    </button>`;
  }).join("");

  return `<div id="fa-settings-panel-tutor" class="fa-settings-panel" role="tabpanel" aria-label="Mascot tutor" aria-labelledby="fa-settings-tab-tutor">
    <section class="fa-settings-group">
      <h3>Floating mascot &amp; tips</h3>
      ${renderToggleRow({
        action: "toggle-mascot",
        label: "Show floating mascot",
        description: "Keep your cosmic mascot floating softly in the side wings.",
        checked: mascotVisible,
      })}
      ${renderToggleRow({
        action: "toggle-tutor",
        label: "Learn as you go hints",
        description: "Show gentle tips from your mascot companion as you explore new panels.",
        checked: tutorEnabled,
      })}
      ${renderToggleRow({
        action: "toggle-tutor-coding",
        label: "Include coding concept tips",
        description: "Mix short explanations of how code, Git, APIs, and tests work into periodic hints.",
        checked: tutorCodingTips,
      })}
    </section>
    <section class="fa-settings-group">
      <h3>Choose your mascot</h3>
      <div class="fa-mascot-grid" role="radiogroup" aria-label="Mascot companion">${mascotCards}</div>
    </section>
    <section class="fa-settings-group">
      <h3>Dismissed tips</h3>
      <div class="fa-settings-row">
        <div class="fa-settings-row-copy">
          <strong>Bring back hidden hints</strong>
          <small>Show every contextual tip again from the beginning.</small>
        </div>
        <button type="button" class="fa-app-secondary" data-action="reset-tutor-tips">Reset dismissed tips</button>
      </div>
    </section>
  </div>`;
}

function renderQuotaBar(label, detail, pct, tone = "accent") {
  const barMarkup = pct === null
    ? ""
    : `<div class="fa-quota-track" role="progressbar" aria-valuenow="${pct}" aria-valuemin="0" aria-valuemax="100" aria-label="${escapeAttr(label)}">
        <div class="fa-quota-fill fa-quota-fill--${escapeAttr(tone)}" style="width:${pct}%"></div>
      </div>`;
  return `<div class="fa-quota-row">
    <div class="fa-quota-meta">
      <strong>${escapeHtml(label)}</strong>
      <span>${escapeHtml(detail)}</span>
    </div>
    ${barMarkup}
  </div>`;
}

function renderQuotaRows(quotas) {
  if (!quotas || quotas.ok === false) return [];
  const bars = [];

  const gpuLeft = Number(quotas.gpu?.remaining_minutes);
  if (Number.isFinite(gpuLeft)) {
    const total = Number(quotas.gpu?.total_minutes ?? quotas.gpu?.limit_minutes ?? quotas.gpu?.daily_limit_minutes);
    const pct = Number.isFinite(total) && total > 0
      ? clampPct((gpuLeft / total) * 100)
      : clampPct(quotas.gpu?.remaining_pct);
    const tone = pct !== null && pct < 15 ? "warn" : "ok";
    bars.push(renderQuotaBar("Computer time", `${Math.round(gpuLeft)} min left today`, pct, tone));
  }

  const spend = quotas.spend;
  if (spend && Number(spend.cap) > 0) {
    const usd = Number(spend.usd || 0);
    const cap = Number(spend.cap);
    const pct = clampPct((usd / cap) * 100);
    const tone = pct !== null && pct >= 85 ? "warn" : "accent";
    bars.push(
      renderQuotaBar(
        "Monthly spend",
        `$${usd.toFixed(2)} of $${cap.toFixed(2)} this month`,
        pct,
        tone,
      ),
    );
  }

  for (const pool of Array.isArray(quotas.pools) ? quotas.pools : []) {
    if (!pool?.measured || !Number.isFinite(Number(pool.remaining_pct))) continue;
    const label = String(pool.label || pool.id || "Pool").split("_").join(" ");
    const pct = clampPct(pool.remaining_pct);
    const tone = pct !== null && pct < 15 ? "warn" : "accent";
    bars.push(renderQuotaBar(label, `${pct}% left`, pct, tone));
  }

  const allowanceRows = quotas.allowance?.ok && Array.isArray(quotas.allowance.rows)
    ? quotas.allowance.rows
    : [];
  for (const row of allowanceRows) {
    const name = String(row?.name || row?.id || "Allowance");
    if (row?.problem) {
      bars.push(renderQuotaBar(name, String(row.problem), null, "warn"));
      continue;
    }
    if (typeof row?.used_percent !== "number") {
      const text = row?.unlimited ? "no limit" : "not known";
      bars.push(renderQuotaBar(name, text, null, "accent"));
      continue;
    }
    const pct = clampPct(row.used_percent);
    const when = row.resets_at ? `, resets ${String(row.resets_at).slice(0, 10)}` : "";
    const win = row.window ? ` (${String(row.window)})` : "";
    const old = row.old ? ", older reading" : "";
    const tone = pct !== null && pct >= 85 ? "warn" : "accent";
    bars.push(renderQuotaBar(name, `${pct}% used${win}${when}${old}`, pct, tone));
  }

  return bars;
}

export function renderUsageTab(state) {
  const quotaBars = renderQuotaRows(state.quotas);
  const quotasHtml = quotaBars.length
    ? `<div class="fa-quota-list">${quotaBars.join("")}</div>`
    : '<p class="fa-app-dash-empty">No measured quotas yet.</p>';

  const counts = state.dashboardData?.bootstrap?.counts || state.counts || {};
  const runsCount = Number(counts.runs) || 0;
  const convCount = Number(counts.conversations) || 0;

  const recentRuns = Array.isArray(state.dashboardData?.bootstrap?.recent_runs)
    ? state.dashboardData.bootstrap.recent_runs
    : Array.isArray(state.recentRuns)
      ? state.recentRuns
      : [];
  const runRows = recentRuns.slice(0, 8).map((run) => {
    const st = String(run?.status || "unknown");
    const tone = st === "succeeded" ? "ok" : st === "failed" ? "bad" : st === "waiting" ? "warn" : "muted";
    const statusLabel = st === "succeeded" ? "Finished" : st === "waiting" ? "Waiting" : st;
    const label = String(run?.prompt || run?.workspace || run?.id || "Run").slice(0, 56);
    const ws = String(run?.workspace || "");
    const openBtn = ws
      ? `<button type="button" class="fa-app-dash-open" data-project-path="${escapeAttr(ws)}">Open</button>`
      : "";
    return `<div class="fa-app-dash-run">
      <span class="fa-app-pill fa-app-pill--${escapeAttr(tone)}">${escapeHtml(statusLabel)}</span>
      <span class="fa-app-dash-run-text">${escapeHtml(label)}</span>
      ${openBtn}
    </div>`;
  }).join("");

  return `<div class="fa-settings-panel" role="tabpanel" aria-label="Usage and Activity">
    <section class="fa-settings-group">
      <div class="fa-settings-group-head">
        <h3>Quotas &amp; computer time</h3>
        <button type="button" class="fa-app-secondary" data-action="build-extend">Add 30 min</button>
      </div>
      ${quotasHtml}
    </section>
    <section class="fa-settings-group">
      <h3>Provider usage</h3>
      ${state.usageHub ? renderUsageHub(state.usageHub, { busy: state.usageHubBusy, error: state.usageHubError }) : ''}
    </section>
    <section class="fa-settings-group">
      <h3>Activity</h3>
      <p class="fa-settings-summary">${escapeHtml(runsCount)} runs · ${escapeHtml(convCount)} conversations</p>
      ${runRows ? `<div class="fa-app-dash-runs">${runRows}</div>` : '<p class="fa-app-dash-empty">No recent runs yet.</p>'}
    </section>
    <section class="fa-settings-group">
      <div id="fa-app-lessons"></div>
    </section>
  </div>`;
}

function renderUsageSummaryTab(state) {
  const quotaBars = renderQuotaRows(state.quotas);
  const quotasHtml = quotaBars.length
    ? `<div class="fa-quota-list">${quotaBars.join("")}</div>`
    : '<p class="fa-app-dash-empty">No measured quotas yet.</p>';

  const counts = state.dashboardData?.bootstrap?.counts || state.counts || {};
  const runsCount = Number(counts.runs) || 0;
  const convCount = Number(counts.conversations) || 0;

  return `<div id="fa-settings-panel-usage" class="fa-settings-panel" role="tabpanel" aria-label="Usage and Activity" aria-labelledby="fa-settings-tab-usage">
    <section class="fa-settings-group">
      <div class="fa-settings-group-head">
        <h3>Quotas &amp; computer time</h3>
        <button type="button" class="fa-app-secondary" data-action="build-extend">Add 30 min</button>
      </div>
      ${quotasHtml}
    </section>
    <section class="fa-settings-group">
      <h3>Activity &amp; Full Quotas</h3>
      <p class="fa-settings-summary">${escapeHtml(runsCount)} runs · ${escapeHtml(convCount)} conversations</p>
      <p class="fa-settings-help">Inspect per-provider usage checks, recent runs, and learning lessons in the Usage dashboard.</p>
      <div class="fa-form-actions">
        <button type="button" class="fa-app-primary" data-action="dashboard-section" data-section="usage">Open full Usage &amp; Quotas →</button>
      </div>
    </section>
  </div>`;
}

function teamPrimaryStatus(treeHelpers, rosterAgents) {
  if (treeHelpers.length) {
    const ready = treeHelpers.filter((h) => h?.state === "ready").length;
    if (ready === treeHelpers.length) return "All helpers ready";
    if (ready > 0) return `${ready} of ${treeHelpers.length} helpers ready`;
    if (treeHelpers.some((h) => h?.state === "needs_sign_in")) return "Needs sign-in";
    if (treeHelpers.some((h) => h?.state === "resting")) return "Paused";
    return "Not ready";
  }
  if (rosterAgents.length) {
    const active = rosterAgents.filter((a) => ["ready", "resident", "active"].includes(String(a?.status || "").toLowerCase())).length;
    if (active === rosterAgents.length) return "All roles ready";
    if (active > 0) return `${active} of ${rosterAgents.length} roles ready`;
    const first = String(rosterAgents[0]?.status || "").trim();
    if (first.toLowerCase() === "resting") return "Paused";
    return first ? first[0].toUpperCase() + first.slice(1) : "Configured";
  }
  return "Not loaded yet";
}

function renderTeamTab(state) {
  const roster = state.roster && typeof state.roster === "object" ? state.roster : null;
  const tree = state.teamTree && typeof state.teamTree === "object" ? state.teamTree : null;
  const busy = Boolean(state.rosterBusy);
  const errorText = String(state.rosterError || state.teamError || "").trim();
  const error = errorText
    ? `<p class="fa-form-error" role="alert">${escapeHtml(errorText)}</p>`
    : "";
  const treeHelpers = Array.isArray(tree?.helpers) ? tree.helpers : [];
  const treePositions = Array.isArray(tree?.positions) ? tree.positions : [];
  const rosterAgents = Array.isArray(roster?.agents) ? roster.agents : [];
  const helperCount = treeHelpers.length || rosterAgents.length;
  const roleCount = treePositions.length || rosterAgents.length;
  const loaded = Boolean(tree || roster);

  let summaryLine = "Team details have not loaded yet.";
  if (busy && !loaded) {
    summaryLine = "Reading the team…";
  } else if (loaded) {
    const countLabel = treeHelpers.length
      ? `${treeHelpers.length} helper${treeHelpers.length === 1 ? "" : "s"} configured`
      : `${helperCount} helper${helperCount === 1 ? "" : "s"} configured`;
    const roleLabel = roleCount && treeHelpers.length ? ` across ${roleCount} role${roleCount === 1 ? "" : "s"}` : "";
    const statusLabel = teamPrimaryStatus(treeHelpers, rosterAgents);
    summaryLine = `${countLabel}${roleLabel} · Status: ${statusLabel}`;
  }

  return `<div id="fa-settings-panel-team" class="fa-settings-panel" role="tabpanel" aria-label="Team" aria-labelledby="fa-settings-tab-team">
    <section class="fa-settings-group">
      <h3>Team Summary</h3>
      <p class="fa-settings-help">Manage which AI model answers for each role, reporting lines, and helper fallbacks in the Team Editor.</p>
      <p class="fa-settings-summary">${escapeHtml(summaryLine)}</p>
      ${error}
      <div class="fa-form-actions">
        <button type="button" class="fa-app-primary" data-action="dashboard-section" data-section="team">Open Team Editor →</button>
        ${error || !loaded ? `<button type="button" class="fa-app-secondary" data-action="team-reload"${busy ? " disabled" : ""}>${error ? "Retry" : "Refresh summary"}</button>` : ""}
      </div>
    </section>
  </div>`;
}

function readSettingPath(obj, dotPath) {
  let cur = obj;
  for (const part of String(dotPath || "").split(".")) {
    if (!cur || typeof cur !== "object") return undefined;
    cur = cur[part];
  }
  return cur;
}

const SETTING_INFO_FALLBACKS = {
  "models.local_ollama_host": "Web address where your local Ollama model server is listening.",
  "models.roster.dispatcher.model": "Fast model that reads your prompt first and picks the right specialist.",
  "models.roster.architect.model": "High-reasoning model that plans architecture and reviews complex changes.",
  "models.roster.builder.model": "Main coding model that writes files and runs edits.",
  "models.roster.embedder.model": "Vector embedding model used for local search and memory.",
  "retention.auto_prune.enabled": "Off by default. Safely deletes untouched, inactive project folders after expiration. Never touches running websites or active projects.",
};

function renderInfoIcon(description, path = "") {
  const tip = String(description || SETTING_INFO_FALLBACKS[path] || "").trim();
  if (!tip) return "";
  return `<span class="fa-info-tip" tabindex="0" role="note" aria-label="${escapeAttr(tip)}" title="${escapeAttr(tip)}">ⓘ<span class="fa-info-bubble">${escapeHtml(tip)}</span></span>`;
}

function buildSettingModelSelect(path, attrs, value, models = []) {
  const catalogue = Array.isArray(models) ? models : [];
  const current = String(value ?? "");
  let seenCurrent = false;
  const groups = catalogue.map((provider) => {
    const provLabel = String(provider?.label || provider?.id || "Provider");
    const rows = (Array.isArray(provider?.models) ? provider.models : [])
      .filter((m) => m?.id || m?.model)
      .map((m) => {
        const id = String(m.id || m.model);
        const label = String(m.label || m.model || id);
        const isCurrent = id === current;
        if (isCurrent) seenCurrent = true;
        const usable = provider.available !== false && m.available !== false;
        return `<option value="${escapeAttr(id)}"${isCurrent ? " selected" : ""}${usable || isCurrent ? "" : " disabled"}>${escapeHtml(label)}${usable ? "" : " (unavailable)"}</option>`;
      })
      .join("");
    return rows ? `<optgroup label="${escapeAttr(provLabel)}">${rows}</optgroup>` : "";
  }).filter(Boolean).join("");
  const customOpt = current && !seenCurrent
    ? `<option value="${escapeAttr(current)}" selected>${escapeHtml(current)} (current)</option>`
    : "";
  const emptyOpt = !current ? `<option value="" selected>Choose a model…</option>` : "";
  return `<div class="fa-setting-model-row">
    <select ${attrs}>${emptyOpt}${customOpt}${groups}</select>
    <button type="button" class="fa-app-secondary fa-setting-shop-btn" data-action="open-model-shop" data-target-setting="${escapeAttr(path)}" title="Browse connected providers and models">Browse</button>
  </div>`;
}

function renderModelShopPanel(state, targetPath) {
  if (!targetPath) return "";
  const catalogue = Array.isArray(state.models) ? state.models : [];
  const groups = catalogue.map((provider) => {
    const provName = String(provider?.label || provider?.id || "Provider");
    const usableProv = provider?.available !== false;
    const cards = (Array.isArray(provider?.models) ? provider.models : []).map((m) => {
      const id = String(m.id || m.model || "");
      if (!id) return "";
      const usable = usableProv && m.available !== false;
      const tier = provider?.hosted ? "Cloud" : "Local";
      return `<button type="button" class="fa-shop-model-card" data-action="pick-shop-model" data-target-setting="${escapeAttr(targetPath)}" data-model="${escapeAttr(id)}"${usable ? "" : " disabled"}>
        <strong>${escapeHtml(String(m.label || m.model || id))}</strong>
        <small>${escapeHtml(tier)} · ${escapeHtml(usable ? "Ready" : String(m.reason || "Unavailable"))}</small>
      </button>`;
    }).filter(Boolean).join("");
    if (!cards) return "";
    return `<div class="fa-shop-group">
      <h4>${escapeHtml(provName)}</h4>
      <div class="fa-shop-grid">${cards}</div>
    </div>`;
  }).filter(Boolean).join("");

  return `<div class="fa-shop-drawer" role="region" aria-label="Choose a model for ${escapeAttr(targetPath)}">
    <div class="fa-shop-head">
      <div>
        <strong>Connected Provider Models</strong>
        <small>${escapeHtml(targetPath)}</small>
      </div>
      <button type="button" class="fa-app-secondary" data-action="close-model-shop">Close</button>
    </div>
    ${groups || '<p class="fa-app-dash-empty">No connected models found yet. Open Connections to add providers.</p>'}
  </div>`;
}

function renderSettingControl(field, value, state = {}) {
  const path = String(field?.path || "");
  if (!path || SECRET_KEY.test(path)) return "";
  const kind = String(field?.type || field?.kind || "string");
  const label = escapeHtml(field?.label || path);
  const rawDesc = String(field?.description || SETTING_INFO_FALLBACKS[path] || "");
  const infoIcon = renderInfoIcon(rawDesc, path);
  const desc = rawDesc ? `<small class="fa-setting-desc">${escapeHtml(rawDesc)}</small>` : "";
  const shown = value === undefined || value === null ? "" : String(value);
  const attrs = `data-dash-setting="${escapeAttr(path)}" data-dash-kind="${escapeAttr(kind)}" data-dash-was="${escapeAttr(shown)}"`;
  if (kind === "boolean") {
    return `<label class="fa-app-dash-field fa-app-dash-check">
      <input type="checkbox" ${attrs}${value === true ? " checked" : ""}>
      <span class="fa-setting-copy"><span class="fa-setting-label-row"><strong>${label}</strong>${infoIcon}</span>${desc}</span>
    </label>`;
  }
  if (kind === "enum") {
    const opts = (Array.isArray(field?.options) ? field.options : []).map((opt) =>
      `<option value="${escapeAttr(opt)}"${String(value ?? "") === String(opt) ? " selected" : ""}>${escapeHtml(opt)}</option>`,
    ).join("");
    return `<label class="fa-app-dash-field">
      <span class="fa-setting-copy"><span class="fa-setting-label-row"><strong>${label}</strong>${infoIcon}</span>${desc}</span>
      <select ${attrs}>${opts}</select>
    </label>`;
  }
  if (kind === "list") {
    const items = Array.isArray(value)
      ? value.map((item) => String(item))
      : typeof value === "string" && value.trim()
        ? value.split("\n").map((item) => item.trim()).filter(Boolean)
        : [];
    const text = items.join("\n");
    const listAttrs = `data-dash-setting="${escapeAttr(path)}" data-dash-kind="list" data-dash-was="${escapeAttr(text)}"`;
    return `<label class="fa-app-dash-field">
      <span class="fa-setting-copy"><span class="fa-setting-label-row"><strong>${label}</strong>${infoIcon}</span>${desc}</span>
      <textarea ${listAttrs} rows="3" spellcheck="false">${escapeHtml(text)}</textarea>
    </label>`;
  }
  if (path.endsWith(".model")) {
    return `<div class="fa-app-dash-field">
      <span class="fa-setting-copy"><span class="fa-setting-label-row"><strong>${label}</strong>${infoIcon}</span>${desc}</span>
      ${buildSettingModelSelect(path, attrs, value, state.models)}
    </div>`;
  }
  const inputType = kind === "integer" || kind === "number" ? "number" : "text";
  return `<label class="fa-app-dash-field">
    <span class="fa-setting-copy"><span class="fa-setting-label-row"><strong>${label}</strong>${infoIcon}</span>${desc}</span>
    <input type="${escapeAttr(inputType)}" ${attrs}${kind === "number" ? ' step="any"' : ""} value="${escapeAttr(value ?? "")}">
  </label>`;
}

const ADVANCED_SCHEMA_SECTIONS = new Set(["models", "hud"]);

function renderSettingsRevisionsDetails(revisions, busy) {
  if (!revisions || typeof revisions !== "object") return "";
  const list = Array.isArray(revisions.revisions) ? revisions.revisions : [];
  const confirmWord = String(revisions.confirm || "REVERT SETTINGS");
  const rows = list.map((rev) => {
    const id = String(rev?.id || "");
    return `<tr>
      <td><code>${escapeHtml(id || "—")}</code></td>
      <td>${escapeHtml(rev?.section || "—")}</td>
      <td>${rev?.created_at ? escapeHtml(fmtTime(rev.created_at)) : "—"}</td>
      <td>${rev?.applied ? "applied" : "not applied"}</td>
      <td><button type="button" class="fa-app-secondary" data-action="dash-revert-settings" data-revision="${escapeAttr(id)}"${busy || !id ? " disabled" : ""}>Revert</button></td>
    </tr>`;
  }).join("");
  const body = rows
    ? `<table class="fa-dash-table"><thead><tr><th>Revision</th><th>Section</th><th>Created</th><th>State</th><th>Action</th></tr></thead><tbody>${rows}</tbody></table>`
    : '<p class="fa-app-dash-empty">No settings revisions yet. Every apply stores the previous config before writing.</p>';
  return `<section class="fa-settings-group">
    <details class="fa-settings-details">
      <summary>Config Revisions &amp; Revert</summary>
      <div class="fa-settings-details-body">
        ${body}
        <p class="fa-settings-desc">Reverting requires typing <code>${escapeHtml(confirmWord)}</code> and restores the backup atomically.</p>
      </div>
    </details>
  </section>`;
}

function renderRawConfigDetails(settingsObj) {
  const rawYaml = typeof settingsObj?.raw === "string" ? settingsObj.raw : "";
  if (!rawYaml) return "";
  return `<section class="fa-settings-group">
    <details class="fa-settings-details">
      <summary>Read-only config.yaml (redacted)</summary>
      <div class="fa-settings-details-body">
        <pre class="fa-app-diff">${escapeHtml(rawYaml)}</pre>
        <p class="fa-settings-desc">Raw YAML is read-only. Use the form above so every change is validated, diffed, and revisioned.</p>
      </div>
    </details>
  </section>`;
}

const BOX_PROFILES = [
  { id: "strict", label: "Strict" },
  { id: "balanced", label: "Balanced" },
  { id: "audit", label: "Audit" },
];

function boxRungMeta(raw) {
  const key = String(raw ?? "").trim().toLowerCase().replace(/[\s-]+/g, "_");
  if (["enforced", "enforce", "shim", "sandboxed", "block"].includes(key)) {
    return { label: "Enforced", tone: "ok" };
  }
  if (["ask_first", "ask", "prompt", "confirm", "mediated"].includes(key)) {
    return { label: "Ask first", tone: "warn" };
  }
  if (["manual_setup", "manual", "setup_required", "needs_setup", "unconfigured"].includes(key)) {
    return { label: "Manual setup", tone: "warn" };
  }
  if (["off", "disabled", "none", "unprotected", ""].includes(key)) {
    return { label: "Off", tone: "muted" };
  }
  return { label: String(raw), tone: "muted" };
}

function normalizeBoxTools(box) {
  if (!box || typeof box !== "object") return [];
  const entries = [];
  const seen = new Set();
  const pushEntry = (name, raw) => {
    const id = String(name || "").trim();
    if (!id || seen.has(id)) return;
    seen.add(id);
    if (raw && typeof raw === "object") {
      const rawRung = raw.rung ?? raw.enforcement ?? raw.mode ?? raw.state ?? raw.status ?? (raw.enabled === false ? "off" : "");
      entries.push({
        name: String(raw.label || raw.name || id),
        id,
        rung: rawRung,
        detail: String(raw.detail || raw.note || raw.reason || ""),
      });
    } else {
      entries.push({ name: id, id, rung: raw, detail: "" });
    }
  };

  for (const source of [box.tools, box.rungs, box.clients]) {
    if (Array.isArray(source)) {
      for (const item of source) {
        if (item && typeof item === "object") pushEntry(item.tool || item.id || item.name, item);
        else if (typeof item === "string") pushEntry(item, "");
      }
    } else if (source && typeof source === "object") {
      for (const [k, v] of Object.entries(source)) pushEntry(k, v);
    }
  }
  return entries;
}

function renderFaradayBoxSection(state) {
  const box = state.boxStatus && typeof state.boxStatus === "object" ? state.boxStatus : null;
  const loading = Boolean(state.boxLoading);
  const errorText = String(state.boxError || "").trim();
  const busy = Boolean(state.boxBusy);
  const noticeText = String(state.boxNotice || "").trim();

  let statusLabel = "Unavailable";
  let statusTone = "bad";
  if (box && box.available !== false && box.installed !== false) {
    const enabled = box.enabled === true || box.protected === true;
    statusLabel = enabled ? "Protected" : "Off";
    statusTone = enabled ? "ok" : "muted";
  } else if (loading && !box) {
    statusLabel = "Checking";
    statusTone = "muted";
  }

  const noticeHtml = noticeText ? `<p class="fa-app-dash-notice" role="status">${escapeHtml(noticeText)}</p>` : "";
  const errorHtml = errorText
    ? `<div class="fa-app-dash-error" role="alert">${escapeHtml(errorText)} <button type="button" class="fa-app-secondary" data-action="box-refresh"${loading || busy ? " disabled" : ""}>Retry</button></div>`
    : "";

  let bodyHtml = "";
  if (loading && !box) {
    bodyHtml = '<p class="fa-app-dash-empty">Checking Faraday Box protection…</p>';
  } else if (!box) {
    bodyHtml = errorText
      ? ""
      : `<p class="fa-app-dash-empty">Faraday Box status is unavailable. <button type="button" class="fa-app-secondary" data-action="box-refresh"${busy ? " disabled" : ""}>Refresh</button></p>`;
  } else {
    const enabled = box.enabled === true || box.protected === true;
    const tools = normalizeBoxTools(box);
    const rungsHtml = tools.length
      ? `<div class="fa-box-rungs">${tools.map((t) => {
          const meta = boxRungMeta(t.rung);
          return `<div class="fa-box-rung-row">
            <span class="fa-box-tool-name"><strong>${escapeHtml(t.name)}</strong>${t.detail ? ` <small>${escapeHtml(t.detail)}</small>` : ""}</span>
            <span class="fa-app-pill fa-app-pill--${escapeAttr(meta.tone)}">${escapeHtml(meta.label)}</span>
          </div>`;
        }).join("")}</div>`
      : '<p class="fa-app-dash-empty">No connected tools detected yet.</p>';

    const currentProfile = String(box.profile || box.mode || "").trim().toLowerCase();
    const profileButtons = `<div class="fa-box-profiles" role="group" aria-label="Faraday Box profile">${BOX_PROFILES.map((p) => {
      const active = p.id === currentProfile;
      return `<button type="button" class="fa-box-profile-btn${active ? " is-active" : ""}" aria-pressed="${active}" data-action="box-set-profile" data-profile="${escapeAttr(p.id)}"${busy || loading ? " disabled" : ""}>${escapeHtml(p.label)}</button>`;
    }).join("")}</div>`;

    const notEnabledNote = !enabled
      ? `<p class="fa-settings-help">${escapeHtml(String(box.summary || box.message || "Faraday Box protection is currently off. Choose a profile to enable it."))}</p>`
      : "";

    const latencyRaw = box.shim_latency_ms ?? box.doctor?.shim_latency_ms ?? box.latency_ms;
    const latencyNum = Number(latencyRaw);
    const latencyHtml = latencyRaw !== undefined && latencyRaw !== null && latencyRaw !== ""
      ? `<p class="fa-settings-desc">Shim latency: <code>${escapeHtml(Number.isFinite(latencyNum) ? `${Math.round(latencyNum)} ms` : String(latencyRaw))}</code></p>`
      : "";

    const checksRaw = Array.isArray(box.doctor?.checks)
      ? box.doctor.checks
      : Array.isArray(box.checks)
        ? box.checks
        : [];
    const checksHtml = checksRaw.length
      ? `<ul class="fa-box-checks">${checksRaw.map((c) => {
          const name = escapeHtml(String(c?.name || c?.id || c?.check || "Check"));
          const ok = c?.ok === true || c?.status === "ok" || c?.status === "pass";
          const detail = String(c?.detail || c?.message || c?.status || "");
          return `<li><strong>${name}</strong> <span class="fa-app-pill fa-app-pill--${ok ? "ok" : "warn"}">${ok ? "OK" : "Check"}</span>${detail ? ` <small>${escapeHtml(detail)}</small>` : ""}</li>`;
        }).join("")}</ul>`
      : "";

    const receiptsRaw = Array.isArray(box.recent_receipts)
      ? box.recent_receipts
      : Array.isArray(box.receipts)
        ? box.receipts
        : [];
    const receiptsHtml = receiptsRaw.length
      ? `<div class="fa-box-receipts">${receiptsRaw.map((r) => {
          const tool = escapeHtml(String(r?.tool || r?.client || r?.action || "action"));
          const decision = escapeHtml(String(r?.decision || r?.outcome || r?.status || ""));
          const summary = escapeHtml(String(r?.summary || r?.target || r?.command || r?.path || ""));
          const when = r?.timestamp || r?.created_at || r?.at || "";
          const whenHtml = when ? `<small>${fmtTime(when)}</small>` : "";
          return `<div class="fa-box-receipt-row">
            <span><strong>${tool}</strong>${decision ? ` · ${decision}` : ""}${summary ? ` — ${summary}` : ""}</span>
            ${whenHtml}
          </div>`;
        }).join("")}</div>`
      : '<p class="fa-app-dash-empty">No recent receipts yet.</p>';

    bodyHtml = `${notEnabledNote}
      ${profileButtons}
      ${rungsHtml}
      <details class="fa-settings-details">
        <summary>Health checks &amp; recent receipts</summary>
        <div class="fa-settings-details-body">
          ${latencyHtml}
          ${checksHtml}
          ${receiptsHtml}
        </div>
      </details>`;
  }

  return `<section class="fa-settings-group fa-box-panel">
    <div class="fa-box-head">
      <div class="fa-settings-group-head">
        <h3>Faraday Box</h3>
        <span class="fa-app-pill fa-app-pill--${escapeAttr(statusTone)}">${escapeHtml(statusLabel)}</span>
      </div>
      <button type="button" class="fa-app-secondary" data-action="box-refresh"${loading || busy ? " disabled" : ""}>${loading ? "Checking…" : "Refresh"}</button>
    </div>
    <p class="fa-settings-help">Protects connected AI coding tools with a safety boundary and audit receipts.</p>
    ${noticeHtml}${errorHtml}${bodyHtml}
  </section>`;
}

function renderSafetyTab(state) {
  const boxHtml = renderFaradayBoxSection(state);
  const d = state.dashboardData && typeof state.dashboardData === "object" ? state.dashboardData : null;
  const grants = state.standingGrants ?? d?.standingGrants ?? [];
  const standingGrantsHtml = renderStandingGrants(grants);
  if (!d) {
    return `<div id="fa-settings-panel-safety" class="fa-settings-panel" role="tabpanel" aria-label="Safety and System" aria-labelledby="fa-settings-tab-safety">
      ${boxHtml}
      <section class="fa-settings-group">
        <p class="fa-app-dash-empty">Loading system settings…</p>
      </section>
      ${standingGrantsHtml}
    </div>`;
  }

  const raw = d.settings && typeof d.settings === "object"
    ? (d.settings.settings ?? d.settings.values ?? d.settings)
    : {};
  const sections = Array.isArray(d.settingsSchema?.sections)
    ? d.settingsSchema.sections
    : Array.isArray(d.settingsSchema?.schema)
      ? d.settingsSchema.schema
      : [];
  const notice = d.settingsNotice
    ? `<p class="fa-app-dash-notice" role="status">${escapeHtml(d.settingsNotice)}</p>`
    : "";
  const error = d.settingsError
    ? `<p class="fa-app-dash-error" role="alert">${escapeHtml(d.settingsError)}</p>`
    : "";

  if (d.settingsPreview) {
    const pid = String(d.settingsPreview.preview_id || "");
    const summary = String(d.settingsPreview.diff || d.settingsPreview.summary || "Ready to apply changes.");
    const word = String(d.settingsPreview.confirm || "APPLY SETTINGS");
    const warnings = (Array.isArray(d.settingsPreview.warnings) ? d.settingsPreview.warnings : [])
      .map((text) => `<p class="fa-app-dash-error" role="alert">${escapeHtml(String(text))}</p>`)
      .join("");
    return `<div id="fa-settings-panel-safety" class="fa-settings-panel" role="tabpanel" aria-label="Safety and System" aria-labelledby="fa-settings-tab-safety">
      <section class="fa-settings-group">
        <h3>Review settings changes</h3>
        ${notice}${error}${warnings}
        <pre class="fa-app-diff">${escapeHtml(summary)}</pre>
        <label class="fa-app-dash-confirm">Type <code>${escapeHtml(word)}</code> to apply
          <input id="dash-settings-confirm" autocomplete="off" spellcheck="false" value="${escapeAttr(d.settingsConfirm || "")}">
        </label>
        <div class="fa-app-dash-actions">
          <button type="button" class="fa-app-primary" data-action="dash-apply-settings" data-preview-id="${escapeAttr(pid)}"${d.settingsBusy ? " disabled" : ""}>Apply changes</button>
          <button type="button" class="fa-app-secondary" data-action="dash-cancel-settings"${d.settingsBusy ? " disabled" : ""}>Cancel</button>
        </div>
      </section>
    </div>`;
  }

  const revisionsHtml = renderSettingsRevisionsDetails(d.settingsRevisions, d.settingsBusy);
  const rawConfigHtml = renderRawConfigDetails(d.settings);

  if (!sections.length) {
    const rows = Object.entries(raw || {})
      .filter(([key, value]) => !SECRET_KEY.test(key) && ["string", "number", "boolean"].includes(typeof value))
      .slice(0, 40)
      .map(([key, value]) => `<li>${escapeHtml(key)} <small>${escapeHtml(String(value))}</small></li>`)
      .join("");
    return `<div id="fa-settings-panel-safety" class="fa-settings-panel" role="tabpanel" aria-label="Safety and System" aria-labelledby="fa-settings-tab-safety">
      ${boxHtml}
      <section class="fa-settings-group">
        <h3>Safety &amp; System</h3>
        ${notice}${error}
        ${rows ? `<ul class="fa-app-dash-list">${rows}</ul>` : '<p class="fa-app-dash-empty">No settings to show.</p>'}
      </section>
      ${revisionsHtml}
      ${rawConfigHtml}
      ${standingGrantsHtml}
    </div>`;
  }

  const primaryBlocks = [];
  const advancedBlocks = [];
  for (const sec of sections) {
    const fields = (Array.isArray(sec?.fields) ? sec.fields : [])
      .map((f) => renderSettingControl(f, Object.hasOwn(raw || {}, String(f?.path || "")) ? raw[f.path] : readSettingPath(raw, f?.path), state))
      .filter(Boolean)
      .join("");
    if (!fields) continue;
    const secTip = renderInfoIcon(sec?.description || "");
    const fieldset = `<fieldset class="fa-app-dash-fieldset"><legend>${escapeHtml(sec?.title || sec?.name || "General")} ${secTip}</legend>${fields}</fieldset>`;
    const secId = String(sec?.id || "").toLowerCase();
    const isAdvanced = ADVANCED_SCHEMA_SECTIONS.has(secId) || (!secId && /^(models|hud)/i.test(String(sec?.title || "")));
    if (isAdvanced) advancedBlocks.push(fieldset);
    else primaryBlocks.push(fieldset);
  }
  const blocks = `${primaryBlocks.join("")}${
    advancedBlocks.length
      ? `<details class="fa-settings-details"><summary>Advanced config sections</summary><div class="fa-settings-details-body">${advancedBlocks.join("")}</div></details>`
      : ""
  }`;

  const shopPanel = renderModelShopPanel(state, state.modelShopTarget || "");

  return `<div id="fa-settings-panel-safety" class="fa-settings-panel" role="tabpanel" aria-label="Safety and System" aria-labelledby="fa-settings-tab-safety">
    ${boxHtml}
    <section class="fa-settings-group">
      <h3>Safety &amp; System</h3>
      ${notice}${error}
      ${shopPanel}
      <form class="fa-app-dash-settings" data-action="dash-save-settings">${blocks}
        <div class="fa-app-dash-actions">
          <button type="submit" class="fa-app-primary"${d.settingsBusy ? " disabled" : ""}>${d.settingsBusy ? "Checking…" : "Save changes"}</button>
        </div>
      </form>
    </section>
    ${revisionsHtml}
    ${rawConfigHtml}
    ${standingGrantsHtml}
    <section class="fa-settings-group">
      <h3>Memory</h3>
      <p class="fa-settings-desc">Clear saved memory notes, graph cache, and project brain cache. Requires typing RESET MEMORY to confirm; your projects and chats on disk are untouched.</p>
      <div class="fa-app-dash-actions">
        <button type="button" class="fa-app-secondary" data-action="memory-reset">Reset memory</button>
      </div>
    </section>
  </div>`;
}

/**
 * Render the unified Settings modal with General, Appearance, Mascot tutor, Usage, and Safety tabs.
 * @param {object} [state]
 * @returns {string}
 */
export function renderSettingsModal(state = {}) {
  const activeTab = SETTINGS_TABS.some(([id]) => id === state.settingsTab) ? state.settingsTab : "general";

  const navButtons = SETTINGS_TABS.map(([id, label]) => {
    const active = id === activeTab;
    return `<button type="button" role="tab" id="fa-settings-tab-${escapeAttr(id)}" aria-selected="${active}" aria-controls="fa-settings-panel-${escapeAttr(id)}" class="fa-settings-tab${active ? " is-active" : ""}" data-action="settings-tab" data-settings-tab="${escapeAttr(id)}">${escapeHtml(label)}</button>`;
  }).join("");

  let panel = "";
  if (activeTab === "general") panel = renderGeneralTab(state);
  else if (activeTab === "team") panel = renderTeamTab(state);
  else if (activeTab === "appearance") panel = renderAppearanceTab(state);
  else if (activeTab === "tutor") panel = renderTutorTab(state);
  else if (activeTab === "usage") panel = renderUsageSummaryTab(state);
  else panel = renderSafetyTab(state);

  return `<div class="fa-modal-backdrop" role="dialog" aria-modal="true" aria-label="Settings">
    <div class="fa-modal fa-settings-modal">
      <header class="fa-modal-head">
        <h2>Settings</h2>
        <button type="button" class="fa-modal-close" data-action="close-modal" aria-label="Close settings">${icon("xmark")}</button>
      </header>
      <div class="fa-settings-body">
        <nav class="fa-settings-nav" role="tablist" aria-label="Settings sections">
          ${navButtons}
        </nav>
        <div class="fa-settings-content">
          ${panel}
        </div>
      </div>
    </div>
  </div>`;
}
