import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

import {
  followUpChipsForTurn,
  friendlyApprovalCopy,
  friendlyStepLabel,
  normalizeExperience,
  starterPromptsForLevel,
  uiLevelFlags,
} from "../components/experience.js";
import { MASCOTS, MascotTutor, TUTOR_TIPS, pickNextPeriodicTip } from "../components/mascot-tutor.js";
import {
  GUIDED_GOALS,
  ONBOARDING_ASSISTANTS,
  renderOnboardingWizard,
  summarizeAssistantStatus,
} from "../components/onboarding.js";
import { SETTINGS_TABS, THEMES, renderSettingsModal } from "../components/settings-modal.js";
import { AI_ASSISTANTS, renderConnectionsHub } from "../views/connections-hub.js";
import { renderShell } from "../app-shell.js";

function createFakeDom() {
  class FakeNode {
    constructor(tagName) {
      this.tagName = tagName;
      this.className = "";
      this.type = "";
      this.hidden = false;
      this.style = {};
      this.children = [];
      this.parentNode = null;
      this.attributes = new Map();
      this.listeners = new Map();
      this._text = "";
    }
    set textContent(v) {
      this._text = String(v ?? "");
    }
    get textContent() {
      return this._text;
    }
    setAttribute(k, v) {
      this.attributes.set(String(k), String(v));
    }
    getAttribute(k) {
      return this.attributes.get(String(k)) ?? null;
    }
    removeAttribute(k) {
      this.attributes.delete(String(k));
    }
    appendChild(child) {
      child.parentNode = this;
      this.children.push(child);
      return child;
    }
    removeChild(child) {
      this.children = this.children.filter((c) => c !== child);
      child.parentNode = null;
    }
    remove() {
      this.parentNode?.removeChild(this);
    }
    addEventListener(type, fn) {
      if (!this.listeners.has(type)) this.listeners.set(type, new Set());
      this.listeners.get(type).add(fn);
    }
    removeEventListener(type, fn) {
      this.listeners.get(type)?.delete(fn);
    }
    click() {
      for (const fn of this.listeners.get("click") || []) fn({ currentTarget: this });
    }
  }
  const document = {
    createElement: (tag) => new FakeNode(tag),
  };
  const mount = new FakeNode("div");
  return { document, mount };
}

test("experience helper adapts flags, plain-English labels, starters, and follow-ups cleanly", () => {
  assert.equal(normalizeExperience("weird"), "know_a_little");
  assert.equal(uiLevelFlags("never_coded").showRoutePicker, false);
  assert.equal(uiLevelFlags("never_coded").simpleLabels, true);
  assert.equal(uiLevelFlags("never_coded", true).showDevTools, true);
  assert.equal(uiLevelFlags("developer").showTraces, true);

  assert.match(friendlyStepLabel({ tool: "fs_write", target: "/a/b/index.html" }, true), /index\.html/);
  assert.match(friendlyStepLabel({ tool: "shell_run" }, true), /command|check/i);

  const approval = friendlyApprovalCopy({ kind: "shell", target: "pytest -q" }, true);
  assert.match(approval.headline, /test or run|computer/i);
  assert.equal(approval.allowLabel, "Allow");

  assert.equal(starterPromptsForLevel("never_coded").length, 4);
  assert.equal(starterPromptsForLevel("developer", "Site").length, 4);
  assert.equal(followUpChipsForTurn({ status: "running" }).length, 0);
  assert.equal(followUpChipsForTurn({ status: "done" }, true).length, 3);
});

test("MascotTutor mounts with textContent only, switches personas, triggers callbacks, and cleans up", () => {
  const { document, mount } = createFakeDom();
  const seen = { learn: [], dismiss: [], pause: [] };
  const tutor = new MascotTutor({
    document,
    onLearnMore: (tip) => seen.learn.push(tip.id),
    onDismiss: (id) => seen.dismiss.push(id),
    onPause: (id) => seen.pause.push(id),
  });

  assert.ok(MASCOTS.nebula && MASCOTS.sparky && MASCOTS.vesper);
  assert.ok(TUTOR_TIPS.welcome_done && TUTOR_TIPS.preview_ready);

  tutor.attach(mount);
  tutor.update({ enabled: true, mascot: "sparky", tipId: "welcome_done", open: true });
  assert.equal(tutor.el.hidden, false);
  assert.equal(tutor.el.getAttribute("data-mascot"), "sparky");
  assert.equal(tutor.titleEl.textContent, TUTOR_TIPS.welcome_done.title);
  assert.equal(tutor.mascotEl.textContent, "Sparky");

  tutor.learnBtn.click();
  tutor.dismissBtn.click();
  tutor.pauseBtn.click();
  assert.deepEqual(seen, {
    learn: ["welcome_done"],
    dismiss: ["welcome_done"],
    pause: ["welcome_done"],
  });

  tutor.update({ enabled: false, tipId: "welcome_done" });
  assert.equal(tutor.el.hidden, true);
  tutor.destroy();
  assert.equal(mount.children.length, 0);
});

test("pickNextPeriodicTip serves app tips by default and alternates coding concept tips when opted in", () => {
  const appOnly = pickNextPeriodicTip({ includeCoding: false, recentIds: ["welcome_done"] });
  assert.ok(appOnly);
  assert.equal(appOnly.category, "app");

  const withCoding = pickNextPeriodicTip({ includeCoding: true, recentIds: ["welcome_done"] });
  assert.ok(withCoding);
  assert.equal(withCoding.category, "coding");

  const backToApp = pickNextPeriodicTip({ includeCoding: true, recentIds: ["welcome_done", withCoding.id] });
  assert.ok(backToApp);
  assert.equal(backToApp.category, "app");

  const skipped = pickNextPeriodicTip({
    dismissedIds: Object.keys(TUTOR_TIPS),
    includeCoding: true,
  });
  assert.equal(skipped, null);
});

test("Onboarding wizard renders all 3 steps, companion options, honest backend gaps, and escapes markup", () => {
  assert.ok(GUIDED_GOALS.length >= 4);
  assert.ok(ONBOARDING_ASSISTANTS.some((a) => a.id === "codex" && a.backendGap));
  assert.ok(ONBOARDING_ASSISTANTS.some((a) => a.id === "grok" && a.backendGap));
  assert.deepEqual(summarizeAssistantStatus("codex"), { badge: "Coming soon", tone: "muted" });
  // Nothing is ready until Faraday has checked; then each card shows what it measured.
  assert.deepEqual(summarizeAssistantStatus("opencode"), { badge: "Checking", tone: "muted" });
  const setup = {
    helpers: [
      { name: "opencode-zen", state: "ready", reason: "ready" },
      { name: "copilot", state: "resting", reason: "out of quota, resting until Thu 00:27" },
    ],
    local_models: 0,
  };
  assert.deepEqual(summarizeAssistantStatus("opencode", [], [], setup), { badge: "Ready", tone: "ok" });
  assert.deepEqual(summarizeAssistantStatus("copilot", [], [], setup), { badge: "Resting", tone: "warn" });
  assert.deepEqual(summarizeAssistantStatus("ollama", [], [], setup), { badge: "Not running", tone: "muted" });
  // A Google add-on that is on no longer makes the Antigravity card "Connected".
  assert.deepEqual(
    summarizeAssistantStatus("antigravity", [{ id: "connector:google-calendar", state: "on" }], [], setup),
    { badge: "Not set up", tone: "muted" },
  );
  assert.equal(ONBOARDING_ASSISTANTS.some((a) => a.id === "gemini"), false);

  const s1 = renderOnboardingWizard({ wizardStep: 1, experienceLevel: "never_coded", tutorEnabled: true, tutorMascot: "vesper" });
  assert.match(s1, /Welcome to Faraday/);
  assert.match(s1, /Sparky/);
  assert.match(s1, /Vesper/);

  const s2 = renderOnboardingWizard({
    wizardStep: 2,
    addonsItems: [{ id: "connector:antigravity", status: "connected" }],
    setup: { helpers: [{ name: "antigravity", state: "ready", reason: "ready" }], local_models: 0 },
    memorySync: true,
  });
  assert.match(s2, /Claude/);
  assert.match(s2, /Antigravity/);
  assert.match(s2, /OpenAI Codex/);
  assert.match(s2, /Coming soon/);
  assert.match(s2, />Ready</);
  assert.doesNotMatch(s2, /Free ready/);

  const s3 = renderOnboardingWizard({
    wizardStep: 3,
    found: [{ name: '<img src=x onerror=alert(1)>', path: '/tmp/"proj"', kind: "web" }],
    findNote: "Note <script>bad</script>",
  });
  assert.match(s3, /Build my personal website/);
  assert.match(s3, /&lt;img src=x onerror=alert\(1\)&gt;/);
  assert.doesNotMatch(s3, /<script>bad<\/script>/);
});

test("Settings modal covers all 6 tabs, 5 themes, secret redaction, and typed safety confirmation", () => {
  assert.deepEqual(SETTINGS_TABS.map(([id]) => id), ["general", "team", "appearance", "tutor", "usage", "safety"]);
  assert.deepEqual(THEMES.map((t) => t.id), ["nebula-dark", "nebula-light", "obsidian", "slate", "custom"]);

  const appearance = renderSettingsModal({ settingsTab: "appearance", theme: "obsidian", wallpaper: "nebula", reducedMotion: true });
  assert.match(appearance, /Warm Obsidian/);
  assert.match(appearance, /Cool Slate/);
  assert.match(appearance, /Nebula Light/);
  assert.match(appearance, /aria-pressed="true"[^>]*data-theme="obsidian"/);

  const tutor = renderSettingsModal({ settingsTab: "tutor", mascotVisible: false, tutorEnabled: false, tutorCodingTips: true, tutorMascot: "vesper" });
  assert.match(tutor, /Show floating mascot/);
  assert.match(tutor, /aria-checked="false"[^>]*data-action="toggle-mascot"/);
  assert.match(tutor, /Include coding concept tips/);
  assert.match(tutor, /aria-checked="true"[^>]*data-action="toggle-tutor-coding"/);
  assert.match(tutor, /Choose your mascot/);
  assert.match(tutor, /Learn as you go hints/);
  assert.match(tutor, /aria-checked="true"[^>]*data-mascot="vesper"/);

  const safety = renderSettingsModal({
    settingsTab: "safety",
    dashboardData: {
      settings: { "ui.theme": "nebula-dark", "auth.secret_token": "topsecret" },
      settingsPreview: { preview_id: "p1", summary: "change theme", confirm: "CONFIRM", warnings: ["Careful <tag>"] },
    },
  });
  assert.match(safety, /id="dash-settings-confirm"/);
  assert.match(safety, /Careful &lt;tag&gt;/);
  assert.doesNotMatch(safety, /topsecret/);

  const safetyForm = renderSettingsModal({
    settingsTab: "safety",
    dashboardData: {
      settings: { values: { "offload.chain": ["gemini", "qwen"] }, raw: "offload:\n  chain: [gemini, qwen]\n" },
      settingsSchema: {
        sections: [
          { id: "routing", title: "Routing", fields: [{ path: "offload.chain", label: "Provider order", kind: "list" }] },
        ],
      },
      settingsRevisions: { confirm: "REVERT SETTINGS", revisions: [{ id: "rev-2", section: "config", applied: true }] },
    },
  });
  assert.match(safetyForm, /data-dash-setting="offload\.chain"/);
  assert.match(safetyForm, /Config Revisions &amp; Revert/);
  assert.match(safetyForm, /Read-only config\.yaml \(redacted\)/);
});

test("Connections Hub surfaces free AI assistants cleanly and hides Developer tools for beginners unless toggled", () => {
  assert.ok(AI_ASSISTANTS.length >= 9);
  const beginner = renderConnectionsHub({ experienceLevel: "never_coded", showDevTools: false });
  assert.match(beginner, /Claude Code/);
  assert.match(beginner, /OpenCode Free/);
  assert.match(beginner, /OpenAI Codex/);
  assert.match(beginner, /Show developer tools/);
  assert.doesNotMatch(beginner, /data-connections-tab="developer"/);

  const revealed = renderConnectionsHub({ experienceLevel: "never_coded", showDevTools: true, activeTab: "developer" });
  assert.match(revealed, /data-connections-tab="developer"/);
  assert.match(revealed, /id="fa-app-directories"/);
});

test("Shell sidebar collapse, offline fonts, and local-only assets in app.html & app-tokens.css", () => {
  const collapsed = renderShell({ sidebarOpen: false, mascotVisible: true });
  assert.match(collapsed, /fa-app-shell is-sidebar-collapsed/);
  assert.match(collapsed, /data-action="toggle-mascot" aria-pressed="true"/);
  const mascotOff = renderShell({ mascotVisible: false });
  assert.match(mascotOff, /data-action="toggle-mascot" aria-pressed="false"/);

  const appHtml = readFileSync(new URL("../app.html", import.meta.url), "utf8");
  const appTokens = readFileSync(new URL("../app-tokens.css", import.meta.url), "utf8");
  assert.doesNotMatch(appHtml, /https?:\/\//i);
  assert.doesNotMatch(appTokens, /https?:\/\//i);
  assert.match(appHtml, /app-tokens\.css/);
  assert.match(appHtml, /app\.css/);
  assert.match(appTokens, /inter-latin\.woff2/);
  assert.match(appTokens, /jetbrains-mono-latin\.woff2/);
});
