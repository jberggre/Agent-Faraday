/* The Custom theme builder: markup and pointer wiring.
 *
 * The shade pool is a plain element with two CSS gradients; dragging on it
 * changes saturation and brightness for the chosen colour while the hue slider
 * picks the hue. While dragging, only the parts that changed are updated in
 * place, so the pointer is never lost to a full re-render.
 */
import { escapeAttr, escapeHtml } from "../ui.js";
import {
  DEFAULT_CUSTOM, SLOTS, buildCustomVars, contrastReport, hexToHsv, hsvToHex, normalizeHex, sanitizeCustom,
} from "./theme-builder.js";

function styleOf(vars) {
  return Object.entries(vars).map(([k, v]) => `${k}:${v}`).join(";");
}

export function builderState(state = {}) {
  const saved = sanitizeCustom(state.customTheme || DEFAULT_CUSTOM);
  const draft = sanitizeCustom(state.customDraft || saved);
  const slot = SLOTS.some((s) => s.id === state.customSlot) ? state.customSlot : "primary";
  return { saved, draft, slot };
}

function checksHtml(draft) {
  const report = contrastReport(draft);
  const rows = report
    .map((row) => `<li class="fa-cb-check${row.ok ? " is-ok" : " is-low"}"><span>${escapeHtml(row.label)}</span><strong>${row.ratio.toFixed(1)}:1</strong></li>`)
    .join("");
  const warnings = report
    .filter((row) => !row.ok)
    .map((row) => `<p class="fa-cb-warning" role="alert">${escapeHtml(row.message)}</p>`)
    .join("");
  return `<ul class="fa-cb-checks" aria-label="Text contrast">${rows}</ul>${warnings}`;
}

function previewHtml(draft) {
  return `<div class="fa-cb-preview" data-cb-preview style="${escapeAttr(styleOf(buildCustomVars(draft)))}" aria-label="Live preview">
    <div class="fa-cb-pv-side"><span class="fa-cb-pv-brand">Faraday</span><span class="fa-cb-pv-item is-active">New chat</span><span class="fa-cb-pv-item">Projects</span></div>
    <div class="fa-cb-pv-main">
      <p class="fa-cb-pv-bubble">Here is how text, buttons and links will look.</p>
      <p class="fa-cb-pv-muted">Secondary text sits here, <span class="fa-cb-pv-link">a link</span>, and a <span class="fa-cb-pv-tag">tag</span>.</p>
      <span class="fa-cb-pv-button">Send</span>
    </div>
  </div>`;
}

export function renderThemeBuilder(state = {}) {
  const { draft, slot } = builderState(state);
  const hsv = state.customHsv && state.customHsvSlot === slot ? state.customHsv : hexToHsv(draft[slot]);
  const slots = SLOTS.map((item) => `<button type="button" class="fa-cb-slot${item.id === slot ? " is-active" : ""}" data-slot="${item.id}" aria-pressed="${item.id === slot}">
      <span class="fa-cb-swatch" data-cb-swatch="${item.id}" style="background:${escapeAttr(draft[item.id])}"></span>
      <span class="fa-cb-slot-copy"><strong>${item.label}</strong><small>${escapeHtml(item.hint)}</small></span>
      <code data-cb-hex-label="${item.id}">${escapeHtml(draft[item.id])}</code>
    </button>`).join("");
  const label = SLOTS.find((item) => item.id === slot).label;
  return `<section class="fa-settings-group fa-cb" data-theme-builder>
    <h3>Custom theme</h3>
    <p class="fa-cb-intro">Pick three colours. Faraday works out the rest and checks that text stays readable.</p>
    <div class="fa-cb-slots" role="group" aria-label="Theme colours">${slots}</div>
    <div class="fa-cb-editor">
      <div class="fa-cb-pool" data-cb-pool tabindex="0" role="application" aria-label="Shade pool for ${escapeAttr(label)}: drag, or use the arrow keys" style="--cb-hue:${Math.round(hsv.h)}">
        <span class="fa-cb-thumb" data-cb-thumb style="left:${(hsv.s * 100).toFixed(1)}%;top:${((1 - hsv.v) * 100).toFixed(1)}%"></span>
      </div>
      <div class="fa-cb-controls">
        <label>Hue <input type="range" class="fa-cb-hue" data-cb-hue min="0" max="359" value="${Math.round(hsv.h)}" aria-label="Hue for ${escapeAttr(label)}"></label>
        <label>Hex <input type="text" class="fa-cb-hex" data-cb-hex value="${escapeAttr(draft[slot])}" maxlength="7" spellcheck="false" autocomplete="off" aria-label="Hex colour for ${escapeAttr(label)}"></label>
      </div>
    </div>
    ${previewHtml(draft)}
    <div class="fa-cb-report" data-cb-report>${checksHtml(draft)}</div>
    <div class="fa-cb-actions">
      <button type="button" class="fa-app-primary" data-action="theme-builder-save">Save custom theme</button>
      <button type="button" class="fa-app-secondary" data-action="theme-builder-reset">Reset to defaults</button>
    </div>
  </section>`;
}

/** Update only what changed, in place. */
function refreshLive(root, state) {
  const { draft, slot } = builderState(state);
  const set = (selector, fn) => { const el = root.querySelector(selector); if (el) fn(el); };
  const hsv = state.customHsv;
  for (const item of SLOTS) {
    set(`[data-cb-swatch="${item.id}"]`, (el) => { el.style.background = draft[item.id]; });
    set(`[data-cb-hex-label="${item.id}"]`, (el) => { el.textContent = draft[item.id]; });
  }
  set("[data-cb-pool]", (el) => el.style.setProperty("--cb-hue", String(Math.round(hsv.h))));
  set("[data-cb-thumb]", (el) => { el.style.left = `${(hsv.s * 100).toFixed(1)}%`; el.style.top = `${((1 - hsv.v) * 100).toFixed(1)}%`; });
  set("[data-cb-hue]", (el) => { el.value = String(Math.round(hsv.h)); });
  set("[data-cb-hex]", (el) => { if (el.ownerDocument.activeElement !== el) el.value = draft[slot]; });
  set("[data-cb-preview]", (el) => el.setAttribute("style", styleOf(buildCustomVars(draft))));
  set("[data-cb-report]", (el) => { el.innerHTML = checksHtml(draft); });
}

/**
 * @param {{ root: Element, state: object, render: () => void, save: () => void }} wiring
 */
export function bindThemeBuilder({ root, state, render, save }) {
  if (!root) return;
  function setSlotHsv(hsv) {
    const { draft, slot } = builderState(state);
    state.customHsv = hsv;
    state.customHsvSlot = slot;
    state.customDraft = { ...draft, [slot]: hsvToHex(hsv) };
    refreshLive(root, state);
  }

  function fromPointer(event, pool) {
    const rect = pool.getBoundingClientRect();
    const s = Math.min(1, Math.max(0, (event.clientX - rect.left) / (rect.width || 1)));
    const v = 1 - Math.min(1, Math.max(0, (event.clientY - rect.top) / (rect.height || 1)));
    const { draft, slot } = builderState(state);
    const base = state.customHsv && state.customHsvSlot === slot ? state.customHsv : hexToHsv(draft[slot]);
    setSlotHsv({ h: base.h, s, v });
  }

  let dragging = null;
  root.addEventListener("pointerdown", (event) => {
    const pool = event.target?.closest?.("[data-cb-pool]");
    if (!pool) return;
    event.preventDefault();
    dragging = pool;
    pool.setPointerCapture?.(event.pointerId);
    pool.focus?.();
    fromPointer(event, pool);
  });
  root.addEventListener("pointermove", (event) => {
    if (dragging) fromPointer(event, dragging);
  });
  const stop = (event) => {
    if (!dragging) return;
    dragging.releasePointerCapture?.(event.pointerId);
    dragging = null;
  };
  root.addEventListener("pointerup", stop);
  root.addEventListener("pointercancel", stop);

  root.addEventListener("keydown", (event) => {
    const pool = event.target?.closest?.("[data-cb-pool]");
    if (!pool) return;
    const step = event.shiftKey ? 0.1 : 0.02;
    const move = { ArrowLeft: [-step, 0], ArrowRight: [step, 0], ArrowUp: [0, step], ArrowDown: [0, -step] }[event.key];
    if (!move) return;
    event.preventDefault();
    const { draft, slot } = builderState(state);
    const base = state.customHsv && state.customHsvSlot === slot ? state.customHsv : hexToHsv(draft[slot]);
    setSlotHsv({ h: base.h, s: Math.min(1, Math.max(0, base.s + move[0])), v: Math.min(1, Math.max(0, base.v + move[1])) });
  });

  root.addEventListener("input", (event) => {
    const target = event.target;
    if (target?.matches?.("[data-cb-hue]")) {
      const { draft, slot } = builderState(state);
      const base = state.customHsv && state.customHsvSlot === slot ? state.customHsv : hexToHsv(draft[slot]);
      setSlotHsv({ h: Number(target.value) || 0, s: base.s || 0.6, v: base.v || 0.8 });
    } else if (target?.matches?.("[data-cb-hex]")) {
      const raw = String(target.value ?? "").trim().toLowerCase();
      if (/^#?[0-9a-f]{6}$/.test(raw)) {
        const hex = raw.startsWith("#") ? raw : `#${raw}`;
        setSlotHsv(hexToHsv(hex));
      }
    }
  });

  function commitHexInput(target) {
    if (!target?.matches?.("[data-cb-hex]")) return;
    const hex = normalizeHex(target.value);
    if (!hex) return;
    target.value = hex;
    setSlotHsv(hexToHsv(hex));
  }
  root.addEventListener("change", (event) => commitHexInput(event.target));
  root.addEventListener("blur", (event) => commitHexInput(event.target), true);

  root.addEventListener("click", (event) => {
    const slotButton = event.target?.closest?.(".fa-cb-slot");
    if (slotButton) {
      state.customDraft = builderState(state).draft;
      state.customSlot = slotButton.dataset.slot;
      state.customHsv = null;
      render();
      return;
    }
    const action = event.target?.closest?.("[data-action='theme-builder-save'], [data-action='theme-builder-reset']")?.dataset.action;
    if (action === "theme-builder-save") {
      state.customTheme = builderState(state).draft;
      state.theme = "custom";
      save();
      render();
    } else if (action === "theme-builder-reset") {
      state.customDraft = { ...DEFAULT_CUSTOM };
      state.customHsv = null;
      render();
    }
  });
}
