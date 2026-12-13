/** Dashboard workbench controller: Logs section wiring.
 *
 * Manages the "Logs" dashboard sub-section: unit selection, fetching journal
 * lines via the API, and binding DOM events for the unit picker and refresh
 * controls.
 */

import { logUnitNames, syncLogsSelection } from "../views/system.js";
import { moveItem, normalizePreferences } from "../state.js";
import { SCREEN_POLL_MS, isCaptureRefusal, retryDelay, transportMessage } from "../screen-poll.js";

export function createDashboardWorkbenchController({ root, state, api, render, describe = String, loadSnapshot, confirm = (msg) => (globalThis.confirm ? globalThis.confirm(msg) : true), prompt = (msg, def = "") => (globalThis.prompt ? globalThis.prompt(msg, def) : "") }) {
  // Initialize missing fields on state so the shell can pass them through safely.
  if (state.wbLogs === undefined) state.wbLogs = null;
  if (state.wbLogsUnit === undefined) state.wbLogsUnit = "";
  if (state.wbLogsLoading === undefined) state.wbLogsLoading = false;
  if (state.wbLogsError === undefined) state.wbLogsError = "";
  if (state.wbLogsRequest === undefined) state.wbLogsRequest = null;

  // MCP state fields.
  if (state.wbMcp === undefined) state.wbMcp = null;
  if (state.wbMcpSelected === undefined) state.wbMcpSelected = "";
  if (state.wbMcpHealth === undefined) state.wbMcpHealth = null;
  if (state.wbMcpTools === undefined) state.wbMcpTools = null;
  if (state.wbMcpToolsLoading === undefined) state.wbMcpToolsLoading = false;
  if (state.wbMcpToolsError === undefined) state.wbMcpToolsError = "";
  if (state.wbMcpHealthError === undefined) state.wbMcpHealthError = "";
  if (state.wbMcpTool === undefined) state.wbMcpTool = "";
  if (state.wbMcpArgumentsText === undefined) state.wbMcpArgumentsText = "{}";
  if (state.wbMcpCall === undefined) state.wbMcpCall = null;
  if (state.wbMcpCallLoading === undefined) state.wbMcpCallLoading = false;
  if (state.wbMcpCallError === undefined) state.wbMcpCallError = "";
  if (state.wbMcpLoading === undefined) state.wbMcpLoading = false;
  if (state.wbMcpError === undefined) state.wbMcpError = "";
  if (state.wbMcpBusy === undefined) state.wbMcpBusy = false;

  // Plugins state fields.
  if (state.wbPlugins === undefined) state.wbPlugins = null;
  if (state.wbPluginSelected === undefined) state.wbPluginSelected = "";
  if (state.wbPluginsLoading === undefined) state.wbPluginsLoading = false;
  if (state.wbPluginsError === undefined) state.wbPluginsError = "";
  if (state.wbPluginsBusy === undefined) state.wbPluginsBusy = false;
  if (state.wbPluginsNotice === undefined) state.wbPluginsNotice = "";

  // Connectors state fields.
  if (state.wbConnectors === undefined) state.wbConnectors = null;
  if (state.wbConnectorsLoading === undefined) state.wbConnectorsLoading = false;
  if (state.wbConnectorsError === undefined) state.wbConnectorsError = "";
  if (state.wbConnectorsBusy === undefined) state.wbConnectorsBusy = "";
  if (state.wbConnectorsNotice === undefined) state.wbConnectorsNotice = "";

  // Skills state fields.
  if (state.wbSkills === undefined) state.wbSkills = null;
  if (state.wbSkillSelected === undefined) state.wbSkillSelected = "";
  if (state.wbSkill === undefined) state.wbSkill = null;
  if (state.wbSkillsLoading === undefined) state.wbSkillsLoading = false;
  if (state.wbSkillsError === undefined) state.wbSkillsError = "";
  if (state.wbSkillsBusy === undefined) state.wbSkillsBusy = false;
  if (state.wbSkillsNotice === undefined) state.wbSkillsNotice = "";
  if (state.wbSkillDraft === undefined) state.wbSkillDraft = "";
  if (state.wbSkillPreview === undefined) state.wbSkillPreview = null;
  if (state.wbSkillRevisions === undefined) state.wbSkillRevisions = null;

  // Customize / workbench preferences state fields.
  if (state.wbPreferences === undefined) state.wbPreferences = normalizePreferences({});
  if (state.wbPreferencesBusy === undefined) state.wbPreferencesBusy = false;
  if (state.wbPreferencesError === undefined) state.wbPreferencesError = "";
  if (state.wbPreferencesSaved === undefined) state.wbPreferencesSaved = "";

  // Config state fields.
  if (state.wbSettings === undefined) state.wbSettings = null;
  if (state.wbSettingsRevisions === undefined) state.wbSettingsRevisions = null;
  if (state.wbSettingsLoading === undefined) state.wbSettingsLoading = false;
  if (state.wbSettingsError === undefined) state.wbSettingsError = "";
  if (state.wbSettingsBusy === undefined) state.wbSettingsBusy = false;
  if (state.wbSettingsNotice === undefined) state.wbSettingsNotice = "";
  if (state.wbSettingsPreview === undefined) state.wbSettingsPreview = null;

  // Autonomy state fields.
  if (state.wbAutonomy === undefined) state.wbAutonomy = null;
  if (state.wbAutonomyLoading === undefined) state.wbAutonomyLoading = false;
  if (state.wbAutonomyError === undefined) state.wbAutonomyError = "";
  if (state.wbAutonomyBusy === undefined) state.wbAutonomyBusy = false;
  if (state.wbAutonomyNotice === undefined) state.wbAutonomyNotice = "";

  // Screen state fields.
  if (state.wbScreen === undefined) state.wbScreen = null;
  if (state.wbScreenFrame === undefined) state.wbScreenFrame = null;
  if (state.wbScreenWatching === undefined) state.wbScreenWatching = false;
  if (state.wbScreenLoading === undefined) state.wbScreenLoading = false;
  if (state.wbScreenError === undefined) state.wbScreenError = "";
  if (state.wbScreenBusy === undefined) state.wbScreenBusy = false;
  if (state.wbScreenTransport === undefined) state.wbScreenTransport = "";
  if (state.wbScreenRetries === undefined) state.wbScreenRetries = 0;

  /** Load journal lines for a given unit. */
  async function loadLogs(unit) {
    // Resolve the selected unit: prefer the passed unit, fall back to wbLogsUnit.
    let selected = unit || state.wbLogsUnit;
    if (selected) {
      const units = logUnitNames(state.snapshot);
      if (units.length && !units.includes(selected)) {
        selected = units[0];
      }
    } else if (state.snapshot) {
      const units = logUnitNames(state.snapshot);
      if (units.length) selected = units[0];
    }
    if (!selected) return null;
    state.wbLogsUnit = selected;
    state.wbLogsLoading = true;
    state.wbLogsError = "";
    state.wbLogsRequest = null;
    render();

    try {
      const result = await api.get("/logs", { unit: selected, lines: 160 });
      state.wbLogs = result;
    } catch (err) {
      state.wbLogsError = describe(err) || String(err);
    } finally {
      state.wbLogsLoading = false;
    }

    render();
    return state.wbLogs;
  }

  /** Load the MCP registry. */
  async function loadMcp() {
    state.wbMcpLoading = true;
    state.wbMcpError = "";
    try {
      const mcp = await api.get("/workbench/mcp");
      state.wbMcp = mcp;
    } catch (err) {
      state.wbMcpError = describe(err) || String(err);
    }
    state.wbMcpLoading = false;
    render();
  }

  /** Load plugins from the workbench API. */
  async function loadPlugins({ preserveError = false } = {}) {
    state.wbPluginsLoading = true;
    if (!preserveError) state.wbPluginsError = "";
    try {
      const plugins = await api.get("/workbench/plugins");
      state.wbPlugins = plugins;
    } catch (err) {
      if (!preserveError) state.wbPluginsError = describe(err) || String(err);
    }
    state.wbPluginsLoading = false;
    render();
  }

  /** Select a plugin for inspection. */
  function selectPlugin(id) {
    state.wbPluginSelected = id;
    render();
  }

  /** Install a plugin from a local directory path. */
  async function installPlugin(path) {
    state.wbPluginsBusy = true;
    state.wbPluginsError = "";
    state.wbPluginsNotice = "";
    let failed = false;
    try {
      const result = await api.post("/workbench/plugins/install", { path }, { timeoutMs: 30000 });
      state.wbPluginsNotice = result?.ok ? "Plugin installed." : "";
    } catch (err) {
      failed = true;
      state.wbPluginsError = describe(err) || String(err);
    }
    state.wbPluginsBusy = false;
    await loadPlugins({ preserveError: failed });
  }

  /** Enable or disable a plugin. */
  async function togglePlugin(id, action) {
    state.wbPluginsBusy = true;
    state.wbPluginsError = "";
    state.wbPluginsNotice = "";
    let failed = false;
    try {
      const result = await api.post(`/workbench/plugins/${encodeURIComponent(id)}/${action}`, {}, { timeoutMs: 30000 });
      state.wbPluginsNotice = result?.ok ? `Plugin ${action}d.` : "";
    } catch (err) {
      failed = true;
      state.wbPluginsError = describe(err) || String(err);
    }
    state.wbPluginsBusy = false;
    await loadPlugins({ preserveError: failed });
  }

  /** Remove a plugin to trash. */
  async function removePlugin(id) {
    if (!confirm(`Remove plugin "${id}" to trash?`)) return;
    state.wbPluginsBusy = true;
    state.wbPluginsError = "";
    state.wbPluginsNotice = "";
    let failed = false;
    try {
      const result = await api.post(`/workbench/plugins/${encodeURIComponent(id)}/remove`, {}, { timeoutMs: 30000 });
      if (result?.ok && state.wbPluginSelected === id) {
        state.wbPluginSelected = "";
      }
      state.wbPluginsNotice = result?.ok ? `Plugin ${id} removed.` : "";
    } catch (err) {
      failed = true;
      state.wbPluginsError = describe(err) || String(err);
    }
    state.wbPluginsBusy = false;
    await loadPlugins({ preserveError: failed });
  }

  /** Load connectors from the API. */
  async function loadConnectors({ preserveError = false } = {}) {
    state.wbConnectorsLoading = true;
    if (!preserveError) state.wbConnectorsError = "";
    try {
      const connectors = await api.get("/connectors");
      state.wbConnectors = connectors;
    } catch (err) {
      if (!preserveError) state.wbConnectorsError = describe(err) || String(err);
    }
    state.wbConnectorsLoading = false;
    render();
  }

  /** Load skills and revisions from the API. */
  async function loadSkills() {
    state.wbSkillsLoading = true;
    state.wbSkillsError = "";
    try {
      const [skills, revisions] = await Promise.all([
        api.get("/workbench/customization/skills"),
        api.get("/workbench/customization/revisions"),
      ]);
      state.wbSkills = skills;
      state.wbSkillRevisions = revisions;
    } catch (err) {
      state.wbSkillsError = describe(err) || String(err);
    }
    state.wbSkillsLoading = false;
    render();
  }

  /** Select a skill for editing. */
  function selectSkill(agent, name) {
    state.wbSkillSelected = `${agent}/${name}`;
    state.wbSkillPreview = null;
    void loadSkillDetail(agent, name);
  }

  async function loadSkillDetail(agent, name) {
    state.wbSkillsError = "";
    try {
      const skill = await api.get(`/workbench/customization/skills/${encodeURIComponent(agent)}/${encodeURIComponent(name)}`);
      state.wbSkill = skill;
      state.wbSkillDraft = String(skill?.text || "");
    } catch (err) {
      state.wbSkill = null;
      state.wbSkillDraft = "";
      state.wbSkillsError = describe(err) || String(err);
    }
    render();
  }

  /** Preview a skill edit. */
  async function previewSkillEdit(text) {
    if (!state.wbSkill && !state.wbSkillSelected) return;
    const agent = state.wbSkill?.agent || (state.wbSkillSelected ? state.wbSkillSelected.split("/")[0] : "");
    const name = state.wbSkill?.name || (state.wbSkillSelected ? state.wbSkillSelected.split("/")[1] : "");
    state.wbSkillsBusy = true;
    state.wbSkillsError = "";
    state.wbSkillsNotice = "";
    state.wbSkillDraft = text;
    try {
      const preview = await api.post("/workbench/customization/skills/preview", { agent, name, text }, { timeoutMs: 30000 });
      state.wbSkillPreview = preview;
    } catch (err) {
      state.wbSkillPreview = null;
      state.wbSkillsError = describe(err) || String(err);
    }
    state.wbSkillsBusy = false;
    render();
  }

  /** Apply a skill edit. */
  async function applySkillEdit(previewId, confirm) {
    state.wbSkillsError = "";
    state.wbSkillsNotice = "";
    try {
      await api.post("/workbench/customization/skills/apply", { preview_id: previewId, confirm }, { timeoutMs: 30000 });
      state.wbSkillPreview = null;
      state.wbSkillsNotice = "Skill applied.";
      await loadSkills();
      if (state.wbSkillSelected) {
        const [agent, name] = state.wbSkillSelected.split("/");
        await loadSkillDetail(agent, name);
      }
    } catch (err) {
      state.wbSkillsError = describe(err) || String(err);
    }
    render();
  }

  /** Discard the current skill preview. */
  function discardSkillEdit() {
    state.wbSkillPreview = null;
    state.wbSkillDraft = String(state.wbSkill?.text || "");
    render();
  }

  /** Revert a customization revision. */
  async function revertCustomization(revisionId) {
    const value = prompt("Type REVERT CUSTOMIZATION to restore this saved file:", "");
    if (value.trim() !== "REVERT CUSTOMIZATION") return;
    state.wbSkillsError = "";
    state.wbSkillsNotice = "";
    try {
      await api.post("/workbench/customization/revert", { revision: revisionId, confirm: "REVERT CUSTOMIZATION" }, { timeoutMs: 30000 });
      state.wbSkillsNotice = "Revision reverted.";
      await loadSkills();
    } catch (err) {
      state.wbSkillsError = describe(err) || String(err);
    }
    render();
  }

  /** Install a connector by id. */
  async function installConnector(id) {
    state.wbConnectorsBusy = id;
    state.wbConnectorsError = "";
    state.wbConnectorsNotice = "";
    let failed = false;
    try {
      const result = await api.post("/connectors/install", { id }, { timeoutMs: 30000 });
      state.wbConnectorsNotice = result?.ok ? `Connector ${id} installed.` : "";
    } catch (err) {
      failed = true;
      state.wbConnectorsError = describe(err) || String(err);
    }
    state.wbConnectorsBusy = "";
    await loadConnectors({ preserveError: failed });
  }

  /** Save a connector secret environment variable. */
  async function saveConnectorSecret(env, value) {
    if (!env || !value) {
      state.wbConnectorsError = "Environment name and value are required.";
      render();
      return;
    }
    state.wbConnectorsError = "";
    state.wbConnectorsNotice = "";
    let failed = false;
    try {
      await api.post("/workbench/connectors/secret", { env, value }, { timeoutMs: 30000 });
      state.wbConnectorsNotice = `Saved ${env}.`;
    } catch (err) {
      failed = true;
      state.wbConnectorsError = describe(err) || String(err);
    }
    await loadConnectors({ preserveError: failed });
  }

  /** Load workbench layout preferences from the API. */
  async function loadPreferences() {
    try {
      const payload = await api.get("/workbench/preferences");
      state.wbPreferences = normalizePreferences(payload?.preferences || payload || {});
      state.wbPreferencesError = "";
    } catch (err) {
      state.wbPreferencesError = describe(err) || String(err);
      state.wbPreferences = normalizePreferences({});
    }
    state.wbPreferencesSaved = "";
    render();
  }

  /** Save a patch of workbench layout preferences. */
  async function savePreferences(patch) {
    state.wbPreferencesBusy = true;
    state.wbPreferencesError = "";
    state.wbPreferencesSaved = "";
    try {
      const payload = await api.post("/workbench/preferences", patch);
      state.wbPreferences = normalizePreferences({ ...state.wbPreferences, ...(payload?.preferences || payload || {}) });
      state.wbPreferencesSaved = "Saved.";
    } catch (err) {
      state.wbPreferencesError = describe(err) || String(err);
    }
    state.wbPreferencesBusy = false;
    render();
  }

  /** Move an item in a preference array up or down. */
  async function movePreferenceItem(field, key, delta) {
    const arr = state.wbPreferences[field] || [];
    const idx = arr.indexOf(key);
    if (idx === -1) return;
    const next = moveItem(arr, idx, idx + delta);
    await savePreferences({ [field]: next });
  }

  /** Reset workbench preferences to defaults. */
  async function resetPreferences() {
    await savePreferences(normalizePreferences({}));
  }

  /** Collect a patch from the settings form, comparing against current state. */
  function collectSettingsPatch(form) {
    const inputs = Array.from(form.querySelectorAll('[data-setting-path]'));
    const patch = {};
    for (const el of inputs) {
      const kind = String(el.dataset.settingKind || "string");
      let value;
      if (kind === "boolean") {
        value = Boolean(el.checked);
      } else if (kind === "integer") {
        value = parseInt(el.value, 10);
      } else if (kind === "number") {
        value = parseFloat(el.value);
      } else if (kind === "list") {
        value = String(el.value)
          .split("\n")
          .map((l) => l.trim())
          .filter(Boolean);
      } else {
        value = String(el.value);
      }
      const path = el.dataset.settingPath || "";
      // Only include changed values compared to current state.wbSettings
      if (state.wbSettings) {
        let baseline = state.wbSettings;
        const parts = path.split(".");
        for (const p of parts) {
          if (baseline && typeof baseline === "object") {
            baseline = baseline[p];
          }
        }
        // If no baseline found, include non-NaN values
        if (baseline === undefined || baseline === null) {
          if (kind === "integer" || kind === "number") {
            if (!Number.isNaN(value)) patch[path] = value;
          } else {
            patch[path] = value;
          }
        } else if (JSON.stringify(value) !== JSON.stringify(baseline)) {
          patch[path] = value;
        }
      } else {
        // No baseline: include non-NaN values
        if (kind === "integer" || kind === "number") {
          if (!Number.isNaN(value)) patch[path] = value;
        } else {
          patch[path] = value;
        }
      }
    }
    return patch;
  }

  /** Load settings and revisions from the API. */
  async function loadConfig() {
    state.wbSettingsLoading = true;
    state.wbSettingsError = "";
    try {
      const [settings, revisions] = await Promise.all([
        api.get("/workbench/settings"),
        api.get("/workbench/settings/revisions"),
      ]);
      state.wbSettings = settings;
      state.wbSettingsRevisions = revisions;
    } catch (err) {
      state.wbSettingsError = describe(err) || String(err);
    }
    state.wbSettingsLoading = false;
    render();
  }

  /** Load autonomy status from the API. */
  async function loadAutonomy() {
    state.wbAutonomyLoading = true;
    state.wbAutonomyError = "";
    try {
      const autonomy = await api.get("/autonomy");
      state.wbAutonomy = autonomy;
    } catch (err) {
      state.wbAutonomyError = describe(err) || String(err);
    }
    state.wbAutonomyLoading = false;
    render();
  }

  /** Run an autonomy action with confirmation for state-changing actions. */
  async function runAutonomyAction(action, extra = {}) {
    if (action === "pause") {
      const dur = extra.duration || "2h";
      if (!confirm(`Pause autonomous planning for ${dur}? Running work continues, and no new autonomous runs start until resumed or the pause expires.`)) return;
    }
    if (action === "resume") {
      if (!confirm("Resume autonomous planning? Faraday will resume scheduled autonomous planning on its cadence and safety gates.")) return;
    }
    if (action === "plan") {
      if (!confirm("Trigger a gated autonomous plan now? Quiet hours, breaks, and pauses still apply.")) return;
    }

    state.wbAutonomyBusy = true;
    state.wbAutonomyError = "";
    state.wbAutonomyNotice = "";
    try {
      const payload = await api.post("/autonomy", { action, ...extra }, { timeoutMs: 120000 });
      state.wbAutonomy = payload.status || payload;
      state.wbAutonomyNotice = `Updated (${action}).`;
    } catch (err) {
      state.wbAutonomyError = describe(err) || String(err);
    }
    state.wbAutonomyBusy = false;
    render();
  }

  /** Preview a settings patch. */
  async function previewSettings(patch) {
    state.wbSettingsBusy = true;
    state.wbSettingsError = "";
    state.wbSettingsNotice = "";
    try {
      const preview = await api.post("/workbench/settings/preview", { patch }, { timeoutMs: 30000 });
      state.wbSettingsPreview = preview;
    } catch (err) {
      state.wbSettingsPreview = null;
    }
    state.wbSettingsBusy = false;
    render();
  }

  /** Apply a settings preview. */
  async function applySettings(previewId, confirm) {
    try {
      await api.post("/workbench/settings/apply", { preview_id: previewId, confirm }, { timeoutMs: 30000 });
      state.wbSettingsPreview = null;
      state.wbSettingsNotice = "Settings applied.";
      await loadConfig();
    } catch (err) {
      state.wbSettingsNotice = describe(err) || String(err);
    }
    render();
  }

  /** Discard the current settings preview. */
  function discardSettingsPreview() {
    state.wbSettingsPreview = null;
    render();
  }

  /** Revert to a previous settings revision. */
  async function revertSettings(revisionId) {
    const value = prompt("Type REVERT SETTINGS to restore this backup:", "");
    if (value.trim() !== "REVERT SETTINGS") return;
    try {
      await api.post("/workbench/settings/revert", { revision: revisionId, confirm: "REVERT SETTINGS" }, { timeoutMs: 30000 });
      state.wbSettingsNotice = "Settings reverted.";
      await loadConfig();
    } catch (err) {
      state.wbSettingsNotice = describe(err) || String(err);
    }
    render();
  }

  let screenTimer = null;
  let boundRoot = null;

  /** Load desktop status from the API. */
  async function loadScreen() {
    state.wbScreenLoading = true;
    state.wbScreenError = "";
    try {
      const status = await api.get("/desktop", null, { timeoutMs: 20000 });
      state.wbScreen = status;
    } catch (err) {
      state.wbScreenError = describe(err) || String(err);
    }
    state.wbScreenLoading = false;
    render();
    applyScreenFrame(boundRoot);
  }

  /** Stop the screen watch loop. */
  function stopScreenWatch() {
    clearTimeout(screenTimer);
    screenTimer = null;
    state.wbScreenWatching = false;
    state.wbScreenTransport = "";
    state.wbScreenRetries = 0;
    render();
    applyScreenFrame(boundRoot);
  }

  /** Capture one screen frame. */
  async function captureScreenFrame() {
    try {
      const frame = await api.get("/desktop/capture", null, { timeoutMs: 20000 });
      state.wbScreenFrame = frame;
      state.wbScreenError = "";
      state.wbScreenTransport = "";
      state.wbScreenRetries = 0;
      render();
      applyScreenFrame(boundRoot);
    } catch (err) {
      if (isCaptureRefusal(err)) {
        clearTimeout(screenTimer);
        screenTimer = null;
        state.wbScreenWatching = false;
        state.wbScreenTransport = "";
        state.wbScreenRetries = 0;
        state.wbScreenError = describe(err) || String(err);
      } else {
        // Transport error: preserve last frame, increment retries.
        state.wbScreenRetries += 1;
        state.wbScreenTransport = transportMessage(err);
      }
      render();
      applyScreenFrame(boundRoot);
    }
  }

  /** Start the screen watch polling loop. */
  function startScreenWatch() {
    state.wbScreenWatching = true;
    state.wbScreenError = "";
    state.wbScreenTransport = "";
    state.wbScreenRetries = 0;
    render();

    async function tick() {
      if (!state.wbScreenWatching || state.route?.tab !== "dashboard" || state.route?.section !== "screen") return;
      await captureScreenFrame();
      const delay = state.wbScreenRetries > 0 ? retryDelay(state.wbScreenRetries) : SCREEN_POLL_MS;
      screenTimer = setTimeout(tick, delay);
    }
    screenTimer = setTimeout(tick, 0);
  }

  /** Apply the current frame to the DOM. */
  function applyScreenFrame(rootEl) {
    if (!rootEl) return;
    const img = rootEl.querySelector("#fw-screen-frame");
    const placeholder = rootEl.querySelector("#fw-screen-empty");
    if (img && state.wbScreenFrame?.image) {
      img.src = `data:${state.wbScreenFrame.media_type || "image/png"};base64,${state.wbScreenFrame.image}`;
      img.hidden = false;
      if (placeholder) placeholder.hidden = true;
    } else if (img) {
      img.hidden = true;
    }
    if (placeholder && state.wbScreenFrame?.image) {
      placeholder.hidden = true;
    }
  }

  /** Load a dashboard section. */
  async function loadSection(section) {
    if (section !== "screen" && state.wbScreenWatching) {
      stopScreenWatch();
    }
    if (section === "logs") {
      if (!state.snapshot && loadSnapshot) {
        await loadSnapshot();
      }
      // Sync wbLogsUnit from snapshot so syncLogsSelection works correctly.
      const units = logUnitNames(state.snapshot);
      if (units.length) {
        if (!state.wbLogsUnit || !units.includes(state.wbLogsUnit)) {
          state.wbLogsUnit = units[0];
        }
      }
      const unit = syncLogsSelection({ ...state, logsUnit: state.wbLogsUnit });
      if (unit) {
        await loadLogs(unit);
      }
    } else if (section === "mcp") {
      await loadMcp();
    } else if (section === "plugins") {
      await loadPlugins();
    } else if (section === "connectors") {
      await loadConnectors();
    } else if (section === "skills") {
      await loadSkills();
    } else if (section === "customize") {
      await loadPreferences();
    } else if (section === "config") {
      await loadConfig();
    } else if (section === "autonomy") {
      await loadAutonomy();
    } else if (section === "screen") {
      await loadScreen();
    }
  }

  /** Check health of an MCP server. */
  async function checkMcpHealth(server) {
    state.wbMcpBusy = true;
    state.wbMcpHealthError = "";
    try {
      const health = await api.get(`/workbench/mcp/${encodeURIComponent(server)}/health`, null, { timeoutMs: 20000 });
      state.wbMcpHealth = health;
    } catch (err) {
      state.wbMcpHealthError = describe(err) || String(err);
    }
    state.wbMcpBusy = false;
    render();
  }

  /** Inspect tools for an MCP server. */
  async function inspectMcpServer(server, force = false) {
    state.wbMcpSelected = server;
    state.wbMcpToolsLoading = true;
    state.wbMcpToolsError = "";
    state.wbMcpCall = null;
    state.wbMcpCallError = "";
    try {
      const tools = await api.get(`/workbench/mcp/${encodeURIComponent(server)}/tools`, force ? { refresh: "1" } : null, { timeoutMs: 20000 });
      state.wbMcpTools = tools;
      // If tools list has read-only tools and current wbMcpTool is not among them, pick the first.
      const callable = (Array.isArray(tools?.tools) ? tools.tools : []).filter((entry) => entry.read_only);
      if (callable.length && !callable.some((entry) => entry.name === state.wbMcpTool)) {
        state.wbMcpTool = callable[0].name;
      }
    } catch (err) {
      state.wbMcpToolsError = describe(err) || String(err);
    }
    state.wbMcpToolsLoading = false;
    render();
  }

  /** Call a read-only MCP tool. */
  async function callMcpTool(server, tool, argumentsText) {
    state.wbMcpTool = tool;
    state.wbMcpArgumentsText = String(argumentsText || "{}");
    let parsed;
    try {
      parsed = JSON.parse(state.wbMcpArgumentsText);
    } catch {
      state.wbMcpCallError = "Arguments must be a valid JSON object.";
      render();
      return;
    }
    if (parsed === null || typeof parsed !== "object" || Array.isArray(parsed)) {
      state.wbMcpCallError = "Arguments must be a valid JSON object.";
      render();
      return;
    }
    state.wbMcpCallLoading = true;
    state.wbMcpCallError = "";
    try {
      const call = await api.post(`/workbench/mcp/${encodeURIComponent(server)}/call`, { tool, arguments: parsed }, { timeoutMs: 30000 });
      state.wbMcpCall = call;
    } catch (err) {
      state.wbMcpCallError = describe(err) || String(err);
    }
    state.wbMcpCallLoading = false;
    render();
  }

  /** Whether this controller handles a given dashboard section. */
  function handles(section) {
    return ["logs", "mcp", "plugins", "connectors", "skills", "customize", "config", "autonomy", "screen"].includes(section);
  }

  /** Bind DOM events on the root element. */
  function bind(rootEl) {
    boundRoot = rootEl;

    rootEl.addEventListener("click", (evt) => {
      const target = evt.target;

      // Screen: start watching.
      if (target.closest('[data-action="screen-start"]')) {
        void startScreenWatch();
        return;
      }

      // Screen: stop watching.
      if (target.closest('[data-action="screen-stop"]')) {
        stopScreenWatch();
        return;
      }

      // Refresh button on dashboard/screen.
      if (target.closest('[data-action="refresh"]') && state.route?.tab === "dashboard" && state.route?.section === "screen") {
        void loadScreen();
      }

      // Load logs button.
      if (target.closest('[data-action="load-logs"]')) {
        const select = rootEl.querySelector("#fw-log-unit");
        void loadLogs(select?.value || state.wbLogsUnit);
        return;
      }

      // Refresh button on dashboard/logs.
      if (target.closest('[data-action="refresh"]') && state.route?.tab === "dashboard" && state.route?.section === "logs") {
        void loadLogs(state.wbLogsUnit);
      }

      // MCP health check.
      const healthBtn = target.closest('[data-action="mcp-health"]');
      if (healthBtn) {
        void checkMcpHealth(healthBtn.dataset.server);
        return;
      }

      // MCP inspect (select).
      const selectBtn = target.closest('[data-action="mcp-select"]');
      if (selectBtn) {
        void inspectMcpServer(selectBtn.dataset.server, false);
        return;
      }

      // MCP refresh tools.
      const toolsBtn = target.closest('[data-action="mcp-tools"]');
      if (toolsBtn) {
        void inspectMcpServer(toolsBtn.dataset.server, true);
        return;
      }

      // Refresh button on dashboard/mcp.
      if (target.closest('[data-action="refresh"]') && state.route?.tab === "dashboard" && state.route?.section === "mcp") {
        void loadMcp();
      }

      // Plugin select.
      const pluginSelectBtn = target.closest('[data-action="plugin-select"]');
      if (pluginSelectBtn) {
        void selectPlugin(pluginSelectBtn.dataset.plugin);
        return;
      }

      // Plugin enable/disable.
      const pluginEnableBtn = target.closest('[data-action="plugin-enable"]');
      if (pluginEnableBtn) {
        void togglePlugin(pluginEnableBtn.dataset.plugin, "enable");
        return;
      }
      const pluginDisableBtn = target.closest('[data-action="plugin-disable"]');
      if (pluginDisableBtn) {
        void togglePlugin(pluginDisableBtn.dataset.plugin, "disable");
        return;
      }

      // Plugin remove.
      const pluginRemoveBtn = target.closest('[data-action="plugin-remove"]');
      if (pluginRemoveBtn) {
        void removePlugin(pluginRemoveBtn.dataset.plugin);
        return;
      }

      // Connector install.
      const connectorInstallBtn = target.closest('[data-action="connector-install"]');
      if (connectorInstallBtn) {
        void installConnector(connectorInstallBtn.dataset.connector);
        return;
      }

      // Connector save secret.
      const connectorSaveBtn = target.closest('[data-action="connector-save-secret"]');
      if (connectorSaveBtn) {
        const env = connectorSaveBtn.dataset.env || "";
        const inputEl = rootEl.querySelector(`#fw-secret-${env}`) || rootEl.querySelector(`[data-env="${env}"]`);
        const value = inputEl?.value || "";
        if (inputEl) inputEl.value = "";
        void saveConnectorSecret(env, value);
        return;
      }

      // Refresh button on dashboard/plugins.
      if (target.closest('[data-action="refresh"]') && state.route?.tab === "dashboard" && state.route?.section === "plugins") {
        void loadPlugins();
      }

      // Refresh button on dashboard/connectors.
      if (target.closest('[data-action="refresh"]') && state.route?.tab === "dashboard" && state.route?.section === "connectors") {
        void loadConnectors();
      }

      // Skill select.
      const skillSelectBtn = target.closest('[data-action="skill-select"]');
      if (skillSelectBtn) {
        void selectSkill(skillSelectBtn.dataset.agent, skillSelectBtn.dataset.skill);
        return;
      }

      // Skill discard.
      const skillDiscardBtn = target.closest('[data-action="skill-discard"]');
      if (skillDiscardBtn) {
        void discardSkillEdit();
        return;
      }

      // Customization revert.
      const revertBtn = target.closest('[data-action="customization-revert"]');
      if (revertBtn) {
        void revertCustomization(revertBtn.dataset.revision);
        return;
      }

      // Refresh button on dashboard/skills.
      if (target.closest('[data-action="refresh"]') && state.route?.tab === "dashboard" && state.route?.section === "skills") {
        void loadSkills();
      }

      // Settings discard button.
      const discardBtn = target.closest('[data-action="settings-discard"]');
      if (discardBtn) {
        discardSettingsPreview();
        return;
      }

      // Settings revert button.
      const revertBtn2 = target.closest('[data-action="settings-revert"]');
      if (revertBtn2) {
        void revertSettings(revertBtn2.dataset.revision);
        return;
      }

      // Refresh button on dashboard/config.
      if (target.closest('[data-action="refresh"]') && state.route?.tab === "dashboard" && state.route?.section === "config") {
        void loadConfig();
      }

      // Autonomy: focus facet.
      const focusBtn = target.closest('[data-action="autonomy-focus"]');
      if (focusBtn) {
        const facetEl = rootEl.querySelector("#fw-focus-facet");
        void runAutonomyAction("focus", { facet: facetEl?.value || "" });
        return;
      }

      // Autonomy: pause.
      const pauseBtn = target.closest('[data-action="autonomy-pause"]');
      if (pauseBtn) {
        const durEl = rootEl.querySelector("#fw-pause-duration");
        void runAutonomyAction("pause", { duration: durEl?.value || "2h" });
        return;
      }

      // Autonomy: resume.
      const resumeBtn = target.closest('[data-action="autonomy-resume"]');
      if (resumeBtn) {
        void runAutonomyAction("resume");
        return;
      }

      // Autonomy: plan.
      const planBtn = target.closest('[data-action="autonomy-plan"]');
      if (planBtn) {
        void runAutonomyAction("plan");
        return;
      }

      // Refresh button on dashboard/autonomy.
      if (target.closest('[data-action="refresh"]') && state.route?.tab === "dashboard" && state.route?.section === "autonomy") {
        void loadAutonomy();
      }

      // Navigate to customize from config section.
      const navBtn = target.closest('[data-action="navigate"][data-hash="#/customize"]');
      if (navBtn && target.closest('.fa-dash-workbench')) {
        globalThis.location.hash = "#/dashboard/customize";
        return;
      }
    });

    // Stop screen watch when navigating away from dashboard/screen.
    globalThis.addEventListener?.("hashchange", () => {
      if (state.wbScreenWatching && !String(globalThis.location?.hash || "").startsWith("#/dashboard/screen")) {
        stopScreenWatch();
      }
    });

    // Settings preview & apply form submits.
    rootEl.addEventListener("submit", (evt) => {
      const settingsForm = evt.target?.closest?.("#fw-settings-form");
      if (settingsForm) {
        evt.preventDefault();
        const patch = collectSettingsPatch(settingsForm);
        void previewSettings(patch);
        return;
      }
      const applyForm = evt.target?.closest?.("#fw-settings-apply");
      if (applyForm) {
        evt.preventDefault();
        const previewIdEl = applyForm.querySelector('input[name="preview_id"]');
        const confirmEl = applyForm.querySelector('input[name="confirm"]');
        void applySettings(previewIdEl?.value || "", confirmEl?.value || "");
      }
    });

    rootEl.addEventListener("change", (evt) => {
      if (evt.target.id === "fw-log-unit") {
        state.wbLogsUnit = evt.target.value;
        void loadLogs(state.wbLogsUnit);
      }
    });

    // Plugin install form submit.
    rootEl.addEventListener("submit", (evt) => {
      const form = evt.target.closest("#fw-plugin-install-form");
      if (!form) return;
      evt.preventDefault();
      const pathEl = rootEl.querySelector("#fw-plugin-path");
      const val = pathEl?.value || "";
      void installPlugin(val);
    });

    // Skill preview form submit.
    rootEl.addEventListener("submit", (evt) => {
      const form = evt.target.closest("#fw-skill-form");
      if (!form) return;
      evt.preventDefault();
      const draftEl = rootEl.querySelector("#fw-skill-draft");
      const val = draftEl?.value || "";
      void previewSkillEdit(val);
    });

    // Skill apply form submit.
    rootEl.addEventListener("submit", (evt) => {
      const form = evt.target.closest("#fw-skill-apply");
      if (!form) return;
      evt.preventDefault();
      const previewIdEl = form.querySelector('input[name="preview_id"]');
      const confirmEl = form.querySelector('input[name="confirm"]');
      void applySkillEdit(previewIdEl?.value || "", confirmEl?.value || "");
    });

    // MCP call form submit.
    rootEl.addEventListener("submit", (evt) => {
      const form = evt.target.closest("#fw-mcp-call-form");
      if (!form) return;
      evt.preventDefault();
      const server = form.dataset.server;
      const toolEl = rootEl.querySelector("#fw-mcp-tool");
      const argsEl = rootEl.querySelector("#fw-mcp-arguments");
      void callMcpTool(server, toolEl?.value || "", argsEl?.value || "{}");
    });

    // MCP tool / arguments input bindings.
    rootEl.addEventListener("input", (evt) => {
      if (evt.target.id === "fw-mcp-tool") {
        state.wbMcpTool = evt.target.value;
      }
      if (evt.target.id === "fw-mcp-arguments") {
        state.wbMcpArgumentsText = evt.target.value;
      }
    });

    // Skill draft input binding.
    rootEl.addEventListener("input", (evt) => {
      if (evt.target.id === "fw-skill-draft") {
        state.wbSkillDraft = evt.target.value;
      }
    });

    // Customize: section reorder.
    rootEl.addEventListener("click", (evt) => {
      const btn = evt.target.closest('[data-action="section-up"]');
      if (btn) {
        void movePreferenceItem("sidebar", btn.dataset.key, -1);
        return;
      }
      const btnDown = evt.target.closest('[data-action="section-down"]');
      if (btnDown) {
        void movePreferenceItem("sidebar", btnDown.dataset.key, 1);
        return;
      }

      // Customize: widget reorder.
      const wUp = evt.target.closest('[data-action="widget-up"]');
      if (wUp) {
        void movePreferenceItem("home_widgets", wUp.dataset.key, -1);
        return;
      }
      const wDown = evt.target.closest('[data-action="widget-down"]');
      if (wDown) {
        void movePreferenceItem("home_widgets", wDown.dataset.key, 1);
        return;
      }

      // Customize: add section to sidebar.
      const addSection = evt.target.closest('[data-action="add-section"]');
      if (addSection) {
        const key = addSection.dataset.key;
        const sidebar = state.wbPreferences.sidebar || [];
        if (!sidebar.includes(key)) {
          void savePreferences({ sidebar: [...sidebar, key] });
        }
        return;
      }

      // Customize: add widget to home.
      const addWidget = evt.target.closest('[data-action="add-widget"]');
      if (addWidget) {
        const key = addWidget.dataset.key;
        const widgets = state.wbPreferences.home_widgets || [];
        if (!widgets.includes(key)) {
          void savePreferences({ home_widgets: [...widgets, key] });
        }
        return;
      }

      // Customize: set wallpaper.
      const wallpaperBtn = evt.target.closest('[data-action="set-wallpaper"]');
      if (wallpaperBtn) {
        void savePreferences({ wallpaper: wallpaperBtn.dataset.mode });
        return;
      }

      // Customize: reset preferences.
      const resetBtn = evt.target.closest('[data-action="reset-preferences"]');
      if (resetBtn) {
        void resetPreferences();
        return;
      }
    });

    // Customize: toggle-reduced-motion — only inside .fa-dash-customize.
    rootEl.addEventListener("change", (evt) => {
      const target = evt.target;
      if (target.dataset.action === "toggle-reduced-motion" && target.closest(".fa-dash-customize")) {
        void savePreferences({ reduced_motion: Boolean(target.checked) });
      }
    });

    // Customize: toggle-section-collapsed.
    rootEl.addEventListener("change", (evt) => {
      const target = evt.target;
      if (target.dataset.action === "toggle-section-collapsed") {
        const key = target.dataset.key;
        const collapsed = state.wbPreferences.collapsed || [];
        const next = target.checked
          ? [...collapsed, key]
          : collapsed.filter((s) => s !== key);
        void savePreferences({ collapsed: next });
      }
    });

    rootEl.addEventListener("change", (evt) => {
      if (evt.target.id === "fw-mcp-tool") {
        state.wbMcpTool = evt.target.value;
      }
      if (evt.target.id === "fw-mcp-arguments") {
        state.wbMcpArgumentsText = evt.target.value;
      }
    });
  }

  // If a root was provided, bind immediately.
  if (root) bind(root);

  return { handles, loadLogs, loadMcp, checkMcpHealth, inspectMcpServer, callMcpTool, loadSection, bind, loadPlugins, selectPlugin, installPlugin, togglePlugin, removePlugin, loadConnectors, installConnector, saveConnectorSecret, loadSkills, selectSkill, previewSkillEdit, applySkillEdit, discardSkillEdit, revertCustomization, loadPreferences, savePreferences, movePreferenceItem, resetPreferences, loadConfig, previewSettings, applySettings, discardSettingsPreview, revertSettings, loadAutonomy, runAutonomyAction, loadScreen, startScreenWatch, stopScreenWatch, captureScreenFrame };
}
