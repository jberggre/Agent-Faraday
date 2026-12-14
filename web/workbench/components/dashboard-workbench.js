/** Dashboard workbench controller: Logs section wiring.
 *
 * Manages the "Logs" dashboard sub-section: unit selection, fetching journal
 * lines via the API, and binding DOM events for the unit picker and refresh
 * controls.
 */

import { logUnitNames, syncLogsSelection } from "../views/system.js";
import { reportConnectorFeedback } from "../views/connectors.js";
import { SCREEN_POLL_MS, isCaptureRefusal, retryDelay, transportMessage } from "../screen-poll.js";
import { latest } from "../latest.js";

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

  const logsTurn = latest();
  const mcpTurn = latest();
  const mcpToolsTurn = latest();
  const pluginsTurn = latest();
  const connectorsTurn = latest();
  const skillsTurn = latest();
  const skillDetailTurn = latest();

  /** Load journal lines for a given unit. */
  async function loadLogs(unit) {
    const isLatest = logsTurn.begin();
    // Resolve the selected unit: prefer the passed unit, fall back to wbLogsUnit.
    let selected = unit || state.wbLogsUnit;
    if (!selected && !state.snapshot && loadSnapshot) {
      await loadSnapshot();
      if (!isLatest()) return null;
    }
    if (selected) {
      const units = logUnitNames(state.snapshot);
      if (units.length && !units.includes(selected)) {
        selected = units[0];
      }
    } else if (state.snapshot) {
      const units = logUnitNames(state.snapshot);
      if (units.length) selected = units[0];
    }
    if (!selected) {
      selected = syncLogsSelection({ ...state, logsUnit: state.wbLogsUnit });
    }
    if (!selected) return null;
    state.wbLogsUnit = selected;
    state.wbLogsLoading = true;
    state.wbLogsError = "";
    state.wbLogsRequest = null;
    render();

    try {
      const result = await api.get("/logs", { unit: selected, lines: 160 });
      if (!isLatest()) return null;
      state.wbLogs = result;
    } catch (err) {
      if (!isLatest()) return null;
      state.wbLogsError = describe(err) || String(err);
    } finally {
      if (isLatest()) state.wbLogsLoading = false;
    }

    if (!isLatest()) return null;
    render();
    return state.wbLogs;
  }

  /** Load the MCP registry. */
  async function loadMcp() {
    const isLatest = mcpTurn.begin();
    state.wbMcpLoading = true;
    state.wbMcpError = "";
    try {
      const mcp = await api.get("/workbench/mcp");
      if (!isLatest()) return;
      state.wbMcp = mcp;
    } catch (err) {
      if (!isLatest()) return;
      state.wbMcpError = describe(err) || String(err);
    }
    if (!isLatest()) return;
    state.wbMcpLoading = false;
    render();
  }

  /** Load plugins from the workbench API. */
  async function loadPlugins({ preserveError = false } = {}) {
    const isLatest = pluginsTurn.begin();
    state.wbPluginsLoading = true;
    if (!preserveError) state.wbPluginsError = "";
    try {
      const plugins = await api.get("/workbench/plugins");
      if (!isLatest()) return;
      state.wbPlugins = plugins;
    } catch (err) {
      if (!isLatest()) return;
      if (!preserveError) state.wbPluginsError = describe(err) || String(err);
    }
    if (!isLatest()) return;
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
    if (state.wbPluginsBusy) return;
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
    } finally {
      state.wbPluginsBusy = false;
    }
    await loadPlugins({ preserveError: failed });
  }

  /** Remove a plugin to trash. */
  async function removePlugin(id) {
    if (state.wbPluginsBusy) return;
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
    } finally {
      state.wbPluginsBusy = false;
    }
    await loadPlugins({ preserveError: failed });
  }

  /** Load connectors from the API. */
  async function loadConnectors({ preserveError = false } = {}) {
    const isLatest = connectorsTurn.begin();
    state.wbConnectorsLoading = true;
    if (!preserveError) state.wbConnectorsError = "";
    try {
      const connectors = await api.get("/connectors");
      if (!isLatest()) return;
      state.wbConnectors = connectors;
    } catch (err) {
      if (!isLatest()) return;
      if (!preserveError) state.wbConnectorsError = describe(err) || String(err);
    }
    if (!isLatest()) return;
    state.wbConnectorsLoading = false;
    render();
  }

  /** Load skills and revisions from the API. */
  async function loadSkills() {
    const isLatest = skillsTurn.begin();
    state.wbSkillsLoading = true;
    state.wbSkillsError = "";
    try {
      const [skills, revisions] = await Promise.all([
        api.get("/workbench/customization/skills"),
        api.get("/workbench/customization/revisions"),
      ]);
      if (!isLatest()) return;
      state.wbSkills = skills;
      state.wbSkillRevisions = revisions;
    } catch (err) {
      if (!isLatest()) return;
      state.wbSkillsError = describe(err) || String(err);
    }
    if (!isLatest()) return;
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
    const isLatest = skillDetailTurn.begin();
    state.wbSkillsError = "";
    try {
      const skill = await api.get(`/workbench/customization/skills/${encodeURIComponent(agent)}/${encodeURIComponent(name)}`);
      if (!isLatest()) return;
      state.wbSkill = skill;
      state.wbSkillDraft = String(skill?.text || "");
    } catch (err) {
      if (!isLatest()) return;
      state.wbSkill = null;
      state.wbSkillDraft = "";
      state.wbSkillsError = describe(err) || String(err);
    }
    if (!isLatest()) return;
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
    if (state.wbConnectorsBusy) return;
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
    } finally {
      state.wbConnectorsBusy = "";
    }
    await loadConnectors({ preserveError: failed });
  }

  function connectorFeedbackEl(rootEl = boundRoot) {
    return rootEl?.querySelector?.("#fw-connectors-feedback") || null;
  }

  /** Add an owner-defined connector from the workbench form. */
  async function addConnector(form, { rootEl = boundRoot } = {}) {
    if (!form || state.wbConnectorsBusy) return;
    const button = form.querySelector?.('button[type="submit"]') || null;
    const values = new FormData(form);
    const command = String(values.get("command") || "").trim();
    const url = String(values.get("url") || "").trim();
    const body = {
      name: String(values.get("name") || ""),
      summary: String(values.get("summary") || ""),
      needs: String(values.get("needs") || "").split(/\r?\n/).map((item) => item.trim()).filter(Boolean),
      ...(url
        ? { url }
        : {
            command,
            args: String(values.get("args") || "").split(/\r?\n/).map((item) => item.trim()).filter(Boolean),
          }),
    };
    const message = "Added. Install it to write its local pack; enabling remains separate.";
    state.wbConnectorsBusy = "add";
    state.wbConnectorsError = "";
    state.wbConnectorsNotice = "";
    reportConnectorFeedback(connectorFeedbackEl(rootEl), "");
    if (button) button.disabled = true;
    let ok = false;
    try {
      await api.post("/connectors/add", body);
      ok = true;
      reportConnectorFeedback(connectorFeedbackEl(rootEl), message);
      form.reset?.();
    } catch (err) {
      reportConnectorFeedback(
        connectorFeedbackEl(rootEl),
        describe(err) || "The connector could not be added.",
        true,
      );
    } finally {
      state.wbConnectorsBusy = "";
      if (button) button.disabled = false;
    }
    if (ok) {
      await loadConnectors();
      reportConnectorFeedback(connectorFeedbackEl(rootEl), message);
    }
  }

  /** Enable or disable an installed connector. */
  async function toggleConnector(id, on, { toggle = null, rootEl = boundRoot } = {}) {
    if (state.wbConnectorsBusy) return;
    if (on && !confirm(`Turn on "${id}"? This starts its program on this computer, or contacts its address.`)) return;
    state.wbConnectorsBusy = id || "switch";
    state.wbConnectorsError = "";
    state.wbConnectorsNotice = "";
    if (toggle) toggle.disabled = true;
    reportConnectorFeedback(connectorFeedbackEl(rootEl), on ? "Starting it to see what it can do." : "");
    let message = "";
    let ok = false;
    try {
      const reply = await api.post(`/connectors/${on ? "enable" : "disable"}`, { id }, { timeoutMs: 60000 });
      message = on ? `On. It offers ${reply?.tools?.length || 0} tools; each use still asks you.` : "Off.";
      ok = true;
      reportConnectorFeedback(connectorFeedbackEl(rootEl), message);
    } catch (err) {
      reportConnectorFeedback(
        connectorFeedbackEl(rootEl),
        describe(err) || "That did not work.",
        true,
      );
    } finally {
      state.wbConnectorsBusy = "";
      if (toggle) toggle.disabled = false;
    }
    if (ok) {
      await loadConnectors();
      reportConnectorFeedback(connectorFeedbackEl(rootEl), message);
    }
  }

  /** Remove an owner-defined connector. */
  async function removeConnector(id, { button = null, rootEl = boundRoot } = {}) {
    if (!id || state.wbConnectorsBusy) return;
    if (!confirm(`Remove your connector "${id}"?`)) return;
    state.wbConnectorsBusy = id;
    state.wbConnectorsError = "";
    state.wbConnectorsNotice = "";
    if (button) button.disabled = true;
    reportConnectorFeedback(connectorFeedbackEl(rootEl), "");
    const message = `Removed ${id}.`;
    let ok = false;
    try {
      await api.post("/connectors/remove", { id });
      ok = true;
      reportConnectorFeedback(connectorFeedbackEl(rootEl), message);
    } catch (err) {
      reportConnectorFeedback(
        connectorFeedbackEl(rootEl),
        describe(err) || "The connector could not be removed.",
        true,
      );
    } finally {
      state.wbConnectorsBusy = "";
      if (button) button.disabled = false;
    }
    if (ok) {
      await loadConnectors();
      reportConnectorFeedback(connectorFeedbackEl(rootEl), message);
    }
  }

  /** Save a connector secret environment variable. */
  async function saveConnectorSecret(env, value) {
    if (state.wbConnectorsBusy) return;
    if (!env || !value) {
      state.wbConnectorsError = "Environment name and value are required.";
      render();
      return;
    }
    state.wbConnectorsBusy = true;
    state.wbConnectorsError = "";
    state.wbConnectorsNotice = "";
    let failed = false;
    try {
      await api.post("/workbench/connectors/secret", { env, value }, { timeoutMs: 30000 });
      state.wbConnectorsNotice = `Saved ${env}.`;
    } catch (err) {
      failed = true;
      state.wbConnectorsError = describe(err) || String(err);
    } finally {
      state.wbConnectorsBusy = "";
    }
    await loadConnectors({ preserveError: failed });
  }

  function connectorFeedbackEl(rootEl = boundRoot) {
    return rootEl?.querySelector?.("#fw-connectors-feedback") || null;
  }

  /** Add an owner-defined connector from the workbench form. */
  async function addConnector(form, { rootEl = boundRoot } = {}) {
    if (!form || state.wbConnectorsBusy) return;
    const button = form.querySelector?.('button[type="submit"]') || null;
    const values = new FormData(form);
    const command = String(values.get("command") || "").trim();
    const url = String(values.get("url") || "").trim();
    const body = {
      name: String(values.get("name") || ""),
      summary: String(values.get("summary") || ""),
      needs: String(values.get("needs") || "").split(/\r?\n/).map((item) => item.trim()).filter(Boolean),
      ...(url
        ? { url }
        : {
            command,
            args: String(values.get("args") || "").split(/\r?\n/).map((item) => item.trim()).filter(Boolean),
          }),
    };
    const message = "Added. Install it to write its local pack; enabling remains separate.";
    state.wbConnectorsBusy = "add";
    state.wbConnectorsError = "";
    state.wbConnectorsNotice = "";
    reportConnectorFeedback(connectorFeedbackEl(rootEl), "");
    if (button) button.disabled = true;
    let ok = false;
    try {
      await api.post("/connectors/add", body);
      ok = true;
      reportConnectorFeedback(connectorFeedbackEl(rootEl), message);
      form.reset?.();
    } catch (err) {
      reportConnectorFeedback(
        connectorFeedbackEl(rootEl),
        describe(err) || "The connector could not be added.",
        true,
      );
    } finally {
      state.wbConnectorsBusy = "";
      if (button) button.disabled = false;
    }
    if (ok) {
      await loadConnectors();
      reportConnectorFeedback(connectorFeedbackEl(rootEl), message);
    }
  }

  /** Enable or disable an installed connector. */
  async function toggleConnector(id, on, { toggle = null, rootEl = boundRoot } = {}) {
    if (state.wbConnectorsBusy) return;
    if (on && !confirm(`Turn on "${id}"? This starts its program on this computer, or contacts its address.`)) return;
    state.wbConnectorsBusy = id || "switch";
    state.wbConnectorsError = "";
    state.wbConnectorsNotice = "";
    if (toggle) toggle.disabled = true;
    reportConnectorFeedback(connectorFeedbackEl(rootEl), on ? "Starting it to see what it can do." : "");
    let message = "";
    let ok = false;
    try {
      const reply = await api.post(`/connectors/${on ? "enable" : "disable"}`, { id }, { timeoutMs: 60000 });
      message = on ? `On. It offers ${reply?.tools?.length || 0} tools; each use still asks you.` : "Off.";
      ok = true;
      reportConnectorFeedback(connectorFeedbackEl(rootEl), message);
    } catch (err) {
      reportConnectorFeedback(
        connectorFeedbackEl(rootEl),
        describe(err) || "That did not work.",
        true,
      );
    } finally {
      state.wbConnectorsBusy = "";
      if (toggle) toggle.disabled = false;
    }
    if (ok) {
      await loadConnectors();
      reportConnectorFeedback(connectorFeedbackEl(rootEl), message);
    }
  }

  /** Remove an owner-defined connector. */
  async function removeConnector(id, { button = null, rootEl = boundRoot } = {}) {
    if (!id || state.wbConnectorsBusy) return;
    if (!confirm(`Remove your connector "${id}"?`)) return;
    state.wbConnectorsBusy = id;
    state.wbConnectorsError = "";
    state.wbConnectorsNotice = "";
    if (button) button.disabled = true;
    reportConnectorFeedback(connectorFeedbackEl(rootEl), "");
    const message = `Removed ${id}.`;
    let ok = false;
    try {
      await api.post("/connectors/remove", { id });
      ok = true;
      reportConnectorFeedback(connectorFeedbackEl(rootEl), message);
    } catch (err) {
      reportConnectorFeedback(
        connectorFeedbackEl(rootEl),
        describe(err) || "The connector could not be removed.",
        true,
      );
    } finally {
      state.wbConnectorsBusy = "";
      if (button) button.disabled = false;
    }
    if (ok) {
      await loadConnectors();
      reportConnectorFeedback(connectorFeedbackEl(rootEl), message);
    }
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

  let screenTimer = null;
  let screenWatchGen = 0;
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
    screenWatchGen += 1;
    if (screenTimer !== null) {
      clearTimeout(screenTimer);
      screenTimer = null;
    }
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
        screenWatchGen += 1;
        if (screenTimer !== null) {
          clearTimeout(screenTimer);
          screenTimer = null;
        }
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
    if (screenTimer !== null) {
      clearTimeout(screenTimer);
      screenTimer = null;
    }
    const gen = ++screenWatchGen;
    state.wbScreenWatching = true;
    state.wbScreenError = "";
    state.wbScreenTransport = "";
    state.wbScreenRetries = 0;
    render();

    async function tick() {
      if (!state.wbScreenWatching || gen !== screenWatchGen || state.route?.tab !== "dashboard" || state.route?.section !== "screen") return;
      await captureScreenFrame();
      if (!state.wbScreenWatching || gen !== screenWatchGen || state.route?.tab !== "dashboard" || state.route?.section !== "screen") return;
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
    if (section === "mcp") {
      await loadMcp();
    } else if (section === "plugins") {
      await loadPlugins();
    } else if (section === "connectors") {
      await loadConnectors();
    } else if (section === "skills") {
      await loadSkills();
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
    const isLatest = mcpToolsTurn.begin();
    state.wbMcpSelected = server;
    state.wbMcpToolsLoading = true;
    state.wbMcpToolsError = "";
    state.wbMcpCall = null;
    state.wbMcpCallError = "";
    try {
      const tools = await api.get(`/workbench/mcp/${encodeURIComponent(server)}/tools`, force ? { refresh: "1" } : null, { timeoutMs: 20000 });
      if (!isLatest()) return;
      state.wbMcpTools = tools;
      // If tools list has read-only tools and current wbMcpTool is not among them, pick the first.
      const callable = (Array.isArray(tools?.tools) ? tools.tools : []).filter((entry) => entry.read_only);
      if (callable.length && !callable.some((entry) => entry.name === state.wbMcpTool)) {
        state.wbMcpTool = callable[0].name;
      }
    } catch (err) {
      if (!isLatest()) return;
      state.wbMcpToolsError = describe(err) || String(err);
    }
    if (!isLatest()) return;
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
    return ["mcp", "plugins", "connectors", "skills", "autonomy", "screen"].includes(section);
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

      // Refresh button on dashboard/system (logs subtab).
      if (target.closest('[data-action="refresh"]') && state.route?.tab === "dashboard" && state.route?.section === "system" && state.systemSubtab === "logs") {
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
      const connectorSaveBtn = target.closest('[data-action="connector-save-secret"], [data-action="connector-secret"]');
      if (connectorSaveBtn) {
        const env = connectorSaveBtn.dataset.env || "";
        const connectorId = connectorSaveBtn.dataset.connectorId || "";
        const rowEl = connectorSaveBtn.closest(".fw-secret-row, .fw-secret-entry");
        let inputEl = rowEl?.querySelector("input") || null;
        if (!inputEl) {
          inputEl = Array.from(rootEl.querySelectorAll("input[data-env]")).find(
            (el) => (el.dataset.env || "") === env && (!connectorId || (el.dataset.connectorId || "") === connectorId)
          ) || null;
        }
        const value = inputEl?.value || "";
        if (inputEl) inputEl.value = "";
        void saveConnectorSecret(env, value);
        return;
      }

      // Connector enable/disable.
      const connectorSwitchBtn = target.closest("[data-connector-switch]");
      if (connectorSwitchBtn) {
        void toggleConnector(
          connectorSwitchBtn.dataset.connectorId || "",
          connectorSwitchBtn.dataset.connectorSwitch === "enable",
          { toggle: connectorSwitchBtn, rootEl },
        );
        return;
      }

      // Connector remove (owner-defined).
      const ownerConnectorBtn = target.closest("[data-owner-connector]");
      if (ownerConnectorBtn) {
        void removeConnector(ownerConnectorBtn.dataset.ownerConnector || "", { button: ownerConnectorBtn, rootEl });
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
    });

    // Stop screen watch when navigating away from dashboard/screen.
    globalThis.addEventListener?.("hashchange", () => {
      if (state.wbScreenWatching && !String(globalThis.location?.hash || "").startsWith("#/dashboard/screen")) {
        stopScreenWatch();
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

    // Connector add form submit.
    rootEl.addEventListener("submit", (evt) => {
      const form = evt.target?.closest?.("#fw-connector-add-form");
      if (!form) return;
      evt.preventDefault();
      void addConnector(form, { rootEl });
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

  return { handles, loadLogs, loadMcp, checkMcpHealth, inspectMcpServer, callMcpTool, loadSection, bind, loadPlugins, selectPlugin, installPlugin, togglePlugin, removePlugin, loadConnectors, installConnector, saveConnectorSecret, addConnector, toggleConnector, removeConnector, loadSkills, selectSkill, previewSkillEdit, applySkillEdit, discardSkillEdit, revertCustomization, loadAutonomy, runAutonomyAction, loadScreen, startScreenWatch, stopScreenWatch, captureScreenFrame };
}
