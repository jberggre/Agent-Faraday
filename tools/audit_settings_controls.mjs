#!/usr/bin/env node
// Audit every control on every Settings tab of the Faraday App: change it through the real page,
// save, reload, and record whether the value came back.
//
// Drives a headless Chrome that is already running with --remote-debugging-port. Point it at a
// PRIVATE App (a scratch FARADAY_HOME), never the owner's: the Safety & System tab writes the config
// the App serves.
//
//   node tools/audit_settings_controls.mjs --url 'http://127.0.0.1:8822/faraday/app.html?k=KEY' \
//        [--port 9822] [--out report.json]
//
// Exit code 1 when any control failed to round-trip.

import { writeFileSync } from "node:fs";

const args = new Map();
for (let i = 2; i < process.argv.length; i += 2) args.set(process.argv[i].replace(/^--/, ""), process.argv[i + 1]);
const URL_ = args.get("url");
const PORT = Number(args.get("port") || 9822);
if (!URL_) {
  console.error("usage: audit_settings_controls.mjs --url <app url with ?k=> [--port 9822] [--out file]");
  process.exit(2);
}

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

async function openTab() {
  const tab = await (await fetch(`http://127.0.0.1:${PORT}/json/new?about:blank`, { method: "PUT" })).json();
  const ws = new WebSocket(tab.webSocketDebuggerUrl);
  await new Promise((resolve) => ws.addEventListener("open", resolve));
  let id = 0;
  const pending = new Map();
  ws.addEventListener("message", (event) => {
    const message = JSON.parse(event.data);
    // The Team apply asks window.confirm(); answer yes, or the page stops until someone does.
    if (message.method === "Page.javascriptDialogOpening") {
      ws.send(JSON.stringify({ id: ++id, method: "Page.handleJavaScriptDialog", params: { accept: true } }));
    }
    if (message.id && pending.has(message.id)) {
      pending.get(message.id)(message);
      pending.delete(message.id);
    }
  });
  const send = (method, params = {}) => new Promise((resolve, reject) => {
    const n = ++id;
    const timer = setTimeout(() => reject(new Error(`no reply to ${method}: the page is not responding`)), 20000);
    pending.set(n, (message) => { clearTimeout(timer); resolve(message); });
    ws.send(JSON.stringify({ id: n, method, params }));
  });
  await send("Runtime.enable");
  await send("Page.enable");
  const ev = async (expression) => {
    const r = await send("Runtime.evaluate", { expression, awaitPromise: true, returnByValue: true });
    if (r.result?.exceptionDetails) throw new Error(JSON.stringify(r.result.exceptionDetails).slice(0, 300));
    return r.result?.result?.value;
  };
  return {
    ev,
    send,
    navigate: async (url) => { await send("Page.navigate", { url }); await sleep(3500); },
    close: async () => { ws.close(); await fetch(`http://127.0.0.1:${PORT}/json/close/${tab.id}`); },
  };
}

const results = [];
const progress = (text) => console.error(`[audit] ${text}`);
function record(tab, control, from, to, afterChange, afterReload, note = "") {
  const ok = String(afterChange) === String(to) && String(afterReload) === String(to);
  results.push({ tab, control, from, to, afterChange, afterReload, ok, note });
}
function skipped(tab, control, note) {
  results.push({ tab, control, skipped: true, ok: true, note });
}

const page = await openTab();

async function boot() {
  await page.navigate(URL_);
  await page.ev(`document.querySelector('[data-action="wizard-skip"]')?.click()`);
  await sleep(400);
}
async function openSettings(tabId) {
  await page.ev(`document.querySelector('[data-action="open-settings"]')?.click()`);
  await sleep(700);
  await page.ev(`document.querySelector('[data-settings-tab="${tabId}"]')?.click()`);
  await sleep(tabId === "safety" || tabId === "team" || tabId === "usage" ? 2500 : 600);
}
const q = (sel) => JSON.stringify(sel);

// A click the way a person makes it: on the control, through the page's own handlers.
async function click(selector) {
  return page.ev(`(() => { const e = document.querySelector(${q(selector)}); if (!e) return false; e.click(); return true; })()`);
}

// ---- Safety & System: every schema-backed field, changed together, applied once ----
progress("safety: reading fields");
await boot();
await openSettings("safety");
const fields = await page.ev(`[...document.querySelectorAll('[data-dash-setting]')].map((e) => ({
  path: e.dataset.dashSetting, kind: e.dataset.dashKind, tag: e.tagName, type: e.type || '',
  value: e.type === 'checkbox' ? e.checked : e.value,
  min: e.min || '', max: e.max || '',
  options: e.tagName === 'SELECT' ? [...e.options].map((o) => o.value).filter(Boolean) : [],
}))`);

function nextValue(f) {
  if (f.kind === "boolean") return !f.value;
  if (f.tag === "SELECT") {
    const others = f.options.filter((o) => o !== f.value && !/unavailable/i.test(o));
    return others[0];
  }
  if (f.kind === "integer") {
    const cur = Number.parseInt(f.value || "0", 10) || 0;
    const hi = f.max === "" ? Infinity : Number(f.max);
    const lo = f.min === "" ? -Infinity : Number(f.min);
    return cur + 1 <= hi ? cur + 1 : Math.max(lo, cur - 1);
  }
  if (f.kind === "number") {
    const cur = Number.parseFloat(f.value || "0") || 0;
    return Number((cur + 0.1 <= (f.max === "" ? 1e9 : Number(f.max)) ? cur + 0.1 : cur - 0.1).toFixed(1));
  }
  if (f.kind === "interval") return f.value === "20min" ? "15min" : "20min";
  if (f.kind === "duration") return f.value === "10m" ? "5m" : "10m";
  if (f.kind === "color") return f.value.toLowerCase() === "#123456" ? "#654321" : "#123456";
  return undefined; // url, free text: needs a real value
}

const plan = [];
for (const f of fields) {
  const to = nextValue(f);
  if (to === undefined || to === "" || (f.tag === "SELECT" && !f.options.length)) {
    skipped("safety", f.path, `kind ${f.kind}: needs a real value`);
    continue;
  }
  plan.push({ ...f, to });
}

// Change each control the way the page's own events fire: input and change.
const afterChange = {};
for (const f of plan) {
  await page.ev(`(() => { const e = document.querySelector('[data-dash-setting="${f.path}"]');
    if (e.type === 'checkbox') e.click(); else { e.value = ${JSON.stringify(String(f.to))}; e.dispatchEvent(new Event('input', {bubbles: true})); e.dispatchEvent(new Event('change', {bubbles: true})); } })()`);
  await sleep(120);
  afterChange[f.path] = await page.ev(`(() => { const e = document.querySelector('[data-dash-setting="${f.path}"]'); return e ? (e.type === 'checkbox' ? e.checked : e.value) : '(control vanished)'; })()`);
}
progress("safety: saving");
await page.ev(`document.querySelector('form[data-action="dash-save-settings"]').requestSubmit()`);
let preview = "no preview";
for (let i = 0; i < 50 && preview === "no preview"; i += 1) {
  await sleep(500);
  preview = await page.ev(`document.querySelector('#dash-settings-confirm') ? 'preview' : (document.querySelector('.fa-app-dash-error')?.innerText || 'no preview')`);
}
if (preview === "preview") {
  await page.ev(`(() => { const i = document.querySelector('#dash-settings-confirm'); i.value = 'APPLY SETTINGS'; i.dispatchEvent(new Event('input', {bubbles: true})); })()`);
  await click('[data-action="dash-apply-settings"]');
  await sleep(3500);
}
await boot();
await openSettings("safety");
const after = await page.ev(`Object.fromEntries([...document.querySelectorAll('[data-dash-setting]')].map((e) => [e.dataset.dashSetting, e.type === 'checkbox' ? e.checked : e.value]))`);
for (const f of plan) {
  record("safety", f.path, f.value, f.to, afterChange[f.path], after[f.path], preview === "preview" ? "" : `save blocked: ${preview}`);
}

// ---- Switch and choice buttons on General, Appearance and Mascot Tutor ----
const BUTTON_TABS = {
  general: { read: `[data-action="set-experience"]`, attr: "level", state: "is-active" },
  appearance: { read: `[data-action="pick-theme"], [data-action="pick-wallpaper"], [data-action="toggle-reduced-motion"]` },
  tutor: { read: `[data-action="pick-tutor-mascot"], [data-action="toggle-tutor"]` },
};
const GENERAL_SWITCH = `[data-action="toggle-show-tech"]`;

async function controlState(selector) {
  return page.ev(`(() => { const e = document.querySelector(${q(selector)}); if (!e) return '(missing)';
    if (e.hasAttribute('aria-checked') && e.classList.contains('fa-switch')) return e.getAttribute('aria-checked');
    return e.classList.contains('is-active') ? 'on' : 'off'; })()`);
}

async function auditButtons(tabId, selectors) {
  await boot();
  await openSettings(tabId);
  const targets = await page.ev(`[...document.querySelectorAll(${q(selectors)})].map((e) => ({
    action: e.dataset.action, key: e.dataset.level || e.dataset.theme || e.dataset.wallpaper || e.dataset.mascot || '',
    isSwitch: e.classList.contains('fa-switch'), active: e.classList.contains('is-active') || e.getAttribute('aria-checked') === 'true' }))`);
  for (const t of targets) {
    const sel = t.key
      ? `[data-action="${t.action}"][data-${t.action === "set-experience" ? "level" : t.action === "pick-theme" ? "theme" : t.action === "pick-wallpaper" ? "wallpaper" : "mascot"}="${t.key}"]`
      : `[data-action="${t.action}"]`;
    const name = `${t.action}${t.key ? `:${t.key}` : ""}`;
    // A radio that is already chosen has nothing to change to; its neighbours cover it.
    if (!t.isSwitch && t.active) continue;
    const before = await controlState(sel);
    await click(sel);
    await sleep(500);
    const changed = await controlState(sel);
    const want = t.isSwitch ? (before === "true" ? "false" : "true") : "on";
    await boot();
    await openSettings(tabId);
    const reloaded = await controlState(sel);
    record(tabId, name, before, want, changed, reloaded);
    // put switches back so later controls start from the same place
    if (t.isSwitch && reloaded !== before) { await click(sel); await sleep(300); }
  }
}
await auditButtons("general", `${BUTTON_TABS.general.read}, ${GENERAL_SWITCH}`);
await auditButtons("appearance", BUTTON_TABS.appearance.read);
await auditButtons("tutor", BUTTON_TABS.tutor.read);

// ---- Team: the model a position answers with ----
await boot();
await openSettings("team");
const agentsFound = await page.ev(`[...document.querySelectorAll('[data-action="settings-team-pick"]')].map((e) => e.dataset.position)`);
const rosterFirst = agentsFound.find((p) => p !== "cluster_sentinel" && p !== "images");
if (!rosterFirst) {
  skipped("team", "roster model", "no team positions were listed");
} else {
  await click(`[data-action="settings-team-pick"][data-position="${rosterFirst}"]`);
  await sleep(500);
  const select = await page.ev(`(() => { const s = document.querySelector('[data-roster-model]'); if (!s) return null;
    return { current: s.value, options: [...s.options].map((o) => o.value).filter(Boolean) }; })()`);
  if (!select || !select.options.length) {
    skipped("team", `roster model (${rosterFirst})`, "no other model to choose");
  } else {
    const to = select.options[0];
    await page.ev(`(() => { const s = document.querySelector('[data-roster-model]'); s.value = ${JSON.stringify(to)}; s.dispatchEvent(new Event('change', {bubbles: true})); })()`);
    await click('[data-action="team-preview"]');
    await sleep(2500);
    const hasApply = await click('[data-action="team-apply"]');
    await sleep(3500);
    await boot();
    await openSettings("team");
    await click(`[data-action="settings-team-pick"][data-position="${rosterFirst}"]`);
    await sleep(500);
    const chip = await page.ev(`document.querySelector('.fa-team-model-chip')?.innerText || ''`);
    record("team", `roster model (${rosterFirst})`, select.current, to, hasApply ? to : "(no apply button)", chip.trim());
  }
}

// ---- Usage & Activity: read-only on purpose ----
skipped("usage", "tab", "shows measured numbers; it has no editable control");

await page.close();

const checked = results.filter((r) => !r.skipped);
const failed = checked.filter((r) => !r.ok);
const skip = results.filter((r) => r.skipped);
const summary = `checked ${checked.length} controls, ${checked.length - failed.length} ok, ${failed.length} failed, ${skip.length} skipped`;
const report = { summary, results };
if (args.get("out")) writeFileSync(args.get("out"), JSON.stringify(report, null, 2));
console.log(summary);
for (const r of failed) console.log(`FAIL ${r.tab} ${r.control}: set ${JSON.stringify(r.to)}, after change ${JSON.stringify(r.afterChange)}, after reload ${JSON.stringify(r.afterReload)} ${r.note}`);
for (const r of skip) console.log(`skip ${r.tab} ${r.control}: ${r.note}`);
process.exit(failed.length ? 1 : 0);
