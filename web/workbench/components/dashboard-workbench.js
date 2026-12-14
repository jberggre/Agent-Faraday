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
  if (state.wbPluginsTab === undefined) state.wbPluginsTab = "marketplace";
  if (state.wbPluginsSearch === undefined) state.wbPluginsSearch = "";
  if (state.wbPluginsCategory === undefined) state.wbPluginsCategory = "all";
  if (state.wbPluginsAddons === undefined) state.wbPluginsAddons = null;
  if (state.wbPluginsDirectories === undefined) state.wbPluginsDirectories = null;
  if (state.wbPluginsTools === undefined) state.wbPluginsTools = null;
  if (state.wbPluginsSelectedItem === undefined) state.wbPluginsSelectedItem = null;
  if (state.wbPluginsDirDetail === undefined) state.wbPluginsDirDetail = null;
  if (state.wbPluginsDirTicked === undefined) state.wbPluginsDirTicked = null;
  if (state.wbPluginsDirsLoading === undefined) state.wbPluginsDirsLoading = false;
  if (state.wbPluginsDirBusy === undefined) state.wbPluginsDirBusy = "";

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

  // Tasks state fields.
  if (state.wbTasks === undefined) state.wbTasks = null;
  if (state.wbTasksLoading === undefined) state.wbTasksLoading = false;
  if (state.wbTasksError === undefined) state.wbTasksError = "";
  if (state.wbTasksBusy === undefined) state.wbTasksBusy = "";
  if (state.wbTasksNotice === undefined) state.wbTasksNotice = "";
  if (state.wbTasksTab === undefined) state.wbTasksTab = "scheduled";
  if (state.wbTasksSearch === undefined) state.wbTasksSearch = "";
  if (state.wbTasksCreateOpen === undefined) state.wbTasksCreateOpen = false;
  if (state.wbTasksSelected === undefined) state.wbTasksSelected = "";

  // Journal state fields.
  if (state.wbJournal === undefined) state.wbJournal = null;
  if (state.wbJournalLoading === undefined) state.wbJournalLoading = false;
  if (state.wbJournalError === undefined) state.wbJournalError = "";

  const logsTurn = latest();
  const mcpTurn = latest();
  const mcpToolsTurn = latest();
  const pluginsTurn = latest();
  const pluginsDirsTurn = latest();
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

  /** Load plugins, curated add-ons, and cached community directories for the Plugins marketplace. */
  async function loadPlugins({ preserveError = false } = {}) {
    const isLatest = pluginsTurn.begin();
    state.wbPluginsLoading = true;
    if (!preserveError) state.wbPluginsError = "";
    const dirQuery = { browse: "1", ...(state.wbPluginsSearch ? { q: state.wbPluginsSearch } : {}) };
    const [pluginsRes, addonsRes, dirsRes] = await Promise.allSettled([
      api.get("/workbench/plugins"),
      api.get("/addons"),
      api.get("/addons/directories", dirQuery),
    ]);
    if (!isLatest()) return;
    if (pluginsRes.status === "fulfilled") {
      state.wbPlugins = pluginsRes.value;
    } else if (!preserveError) {
      state.wbPluginsError = describe(pluginsRes.reason) || String(pluginsRes.reason);
    }
    if (addonsRes.status === "fulfilled" && Array.isArray(addonsRes.value?.items)) {
      state.wbPluginsAddons = addonsRes.value;
    }
    if (dirsRes.status === "fulfilled" && (Array.isArray(dirsRes.value?.results) || Array.isArray(dirsRes.value?.directories))) {
      state.wbPluginsDirectories = dirsRes.value;
    }
    state.wbPluginsLoading = false;
    render();
  }

  /** Switch between Marketplace and Installed tabs on the Plugins page. */
  function setPluginsTab(tab) {
    state.wbPluginsTab = tab === "installed" ? "installed" : "marketplace";
    render();
  }

  /** Filter Plugins marketplace by category/source pill. */
  function setPluginsCategory(category) {
    state.wbPluginsCategory = String(category || "all");
    render();
  }

  /** Filter Plugins catalog and preserve search input focus across re-render. */
  function setPluginsSearch(query) {
    const rootEl = boundRoot;
    const prev = rootEl?.querySelector?.("#fw-plugins-search");
    const hadFocus = Boolean(prev && rootEl?.ownerDocument?.activeElement === prev);
    const start = hadFocus && typeof prev.selectionStart === "number" ? prev.selectionStart : null;
    const end = hadFocus && typeof prev.selectionEnd === "number" ? prev.selectionEnd : null;
    state.wbPluginsSearch = String(query || "");
    render();
    if (hadFocus && rootEl) {
      const next = rootEl.querySelector("#fw-plugins-search");
      if (next) {
        next.focus();
        if (start !== null && end !== null && typeof next.setSelectionRange === "function") {
          next.setSelectionRange(start, end);
        }
      }
    }
  }

  /** Select a local plugin for inspection (backwards-compatible helper). */
  function selectPlugin(id) {
    state.wbPluginSelected = id || "";
    state.wbPluginsSelectedItem = id ? { kind: "local", id } : null;
    render();
  }

  /** Select any marketplace/installed item (local, curated, or directory) for the inspector drawer. */
  function selectPluginItem(kind, id) {
    const cleanKind = String(kind || "local");
    const cleanId = String(id || "");
    state.wbPluginsSelectedItem = cleanId ? { kind: cleanKind, id: cleanId } : null;
    if (cleanKind === "local") {
      state.wbPluginSelected = cleanId;
    }
    if (cleanKind === "directory" && state.wbPluginsDirDetail?.entry?.key !== cleanId) {
      state.wbPluginsDirDetail = null;
      state.wbPluginsDirTicked = null;
    }
    render();
  }

  /** Close the Plugins inspector drawer. */
  function closePluginInspector() {
    state.wbPluginSelected = "";
    state.wbPluginsSelectedItem = null;
    state.wbPluginsDirDetail = null;
    state.wbPluginsDirTicked = null;
    render();
  }

  /** Refresh community directory indexes (Claude, Copilot, Gemini) on explicit user press. */
  async function syncDirectories() {
    if (state.wbPluginsDirsLoading) return;
    const isLatest = pluginsDirsTurn.begin();
    state.wbPluginsDirsLoading = true;
    state.wbPluginsError = "";
    state.wbPluginsNotice = "";
    render();
    try {
      await api.post("/addons/directories/refresh", {}, { timeoutMs: 240000 });
      const dirQuery = { browse: "1", ...(state.wbPluginsSearch ? { q: state.wbPluginsSearch } : {}) };
      const dirs = await api.get("/addons/directories", dirQuery);
      if (!isLatest()) return;
      state.wbPluginsDirectories = dirs;
      state.wbPluginsNotice = "Community plugin directories synced.";
    } catch (err) {
      if (!isLatest()) return;
      state.wbPluginsError = describe(err) || String(err);
    } finally {
      if (isLatest()) {
        state.wbPluginsDirsLoading = false;
        render();
      }
    }
  }

  /** Scan external local AI tool CLIs (Claude, Antigravity, Gemini, Copilot, Qwen, OpenCode) on demand. */
  async function scanToolAddons() {
    if (state.wbPluginsDirBusy) return;
    state.wbPluginsDirBusy = "scan-tools";
    state.wbPluginsError = "";
    render();
    try {
      const res = await api.post("/addons/tools", {}, { timeoutMs: 45000 });
      state.wbPluginsTools = Array.isArray(res?.tools) ? res.tools : [];
      state.wbPluginsNotice = `Scanned ${state.wbPluginsTools.length} local AI tool${state.wbPluginsTools.length === 1 ? "" : "s"}.`;
    } catch (err) {
      state.wbPluginsError = describe(err) || String(err);
    } finally {
      state.wbPluginsDirBusy = "";
      render();
    }
  }

  /** Fetch parts (connections and skills) from GitHub for a directory entry before installing. */
  async function fetchDirectoryEntry(key, commit) {
    if (!key || state.wbPluginsDirBusy) return;
    state.wbPluginsDirBusy = key;
    state.wbPluginsError = "";
    state.wbPluginsNotice = "";
    render();
    try {
      const detail = await api.post("/addons/directories/fetch", { key, commit }, { timeoutMs: 120000 });
      state.wbPluginsSelectedItem = { kind: "directory", id: key };
      state.wbPluginsDirDetail = detail;
      state.wbPluginsDirTicked = {
        connections: (Array.isArray(detail?.connections) ? detail.connections : []).map((row) => row.name).filter(Boolean),
        skills: (Array.isArray(detail?.skills) ? detail.skills : []).map((row) => row.name).filter(Boolean),
      };
    } catch (err) {
      state.wbPluginsError = describe(err) || String(err);
    } finally {
      state.wbPluginsDirBusy = "";
      render();
    }
  }

  /** Toggle selection of a fetched directory connection or skill part. */
  function toggleDirectoryPart(kind, name, checked) {
    if (!state.wbPluginsDirTicked) state.wbPluginsDirTicked = { connections: [], skills: [] };
    const bucket = kind === "connection" ? "connections" : "skills";
    const list = new Set(Array.isArray(state.wbPluginsDirTicked[bucket]) ? state.wbPluginsDirTicked[bucket] : []);
    if (checked) list.add(name);
    else list.delete(name);
    state.wbPluginsDirTicked = { ...state.wbPluginsDirTicked, [bucket]: Array.from(list) };
  }

  /** Install selected parts from a fetched community directory entry. */
  async function installDirectoryParts(key, commit) {
    if (!key || state.wbPluginsDirBusy) return;
    const connections = Array.isArray(state.wbPluginsDirTicked?.connections) ? state.wbPluginsDirTicked.connections : [];
    const skills = Array.isArray(state.wbPluginsDirTicked?.skills) ? state.wbPluginsDirTicked.skills : [];
    state.wbPluginsDirBusy = key;
    state.wbPluginsError = "";
    state.wbPluginsNotice = "";
    render();
    try {
      const res = await api.post("/addons/directories/install", { key, commit, connections, skills }, { timeoutMs: 120000 });
      const results = Array.isArray(res?.results) ? res.results : [];
      const added = results.filter((r) => r.state === "added" || r.state === "installed").length;
      state.wbPluginsNotice = added
        ? `Installed ${added} item${added === 1 ? "" : "s"} from ${key.split("#")[0].split("/").slice(-1)[0] || "directory"}.`
        : "Directory install finished.";
      await loadPlugins({ preserveError: true });
    } catch (err) {
      state.wbPluginsError = describe(err) || String(err);
    } finally {
      state.wbPluginsDirBusy = "";
      render();
    }
  }

  /** Install a curated connector directly from the Plugins marketplace. */
  async function installCuratedConnector(connectorId) {
    if (!connectorId || state.wbPluginsBusy) return;
    state.wbPluginsBusy = true;
    state.wbPluginsError = "";
    state.wbPluginsNotice = "";
    let failed = false;
    try {
      const res = await api.post("/connectors/install", { id: connectorId }, { timeoutMs: 30000 });
      if (res?.ok === false) {
        failed = true;
        state.wbPluginsError = res.reason || `Install failed for ${connectorId}.`;
      } else {
        state.wbPluginsNotice = `${connectorId} pack installed. Save required keys and turn it on when ready.`;
      }
    } catch (err) {
      failed = true;
      state.wbPluginsError = describe(err) || String(err);
    } finally {
      state.wbPluginsBusy = false;
    }
    await loadPlugins({ preserveError: failed });
  }

  /** Enable or disable an installed curated connector from the Plugins marketplace. */
  async function toggleCuratedConnector(connectorId, enable) {
    if (!connectorId || state.wbPluginsBusy) return;
    if (enable && !confirm(`Turn on "${connectorId}"? This starts its program on this computer, or contacts its address.`)) return;
    state.wbPluginsBusy = true;
    state.wbPluginsError = "";
    state.wbPluginsNotice = "";
    let failed = false;
    try {
      const res = await api.post(`/connectors/${enable ? "enable" : "disable"}`, { id: connectorId }, { timeoutMs: 60000 });
      state.wbPluginsNotice = enable
        ? `${connectorId} turned on (${res?.tools?.length || 0} tools).`
        : `${connectorId} turned off.`;
    } catch (err) {
      failed = true;
      state.wbPluginsError = describe(err) || String(err);
    } finally {
      state.wbPluginsBusy = false;
    }
    await loadPlugins({ preserveError: failed });
  }

  /** Save a required connector secret directly from the Plugins inspector. */
  async function savePluginSecret(env, value) {
    if (state.wbPluginsBusy) return;
    if (!env || !value) {
      state.wbPluginsError = "Environment name and value are required.";
      render();
      return;
    }
    state.wbPluginsBusy = true;
    state.wbPluginsError = "";
    state.wbPluginsNotice = "";
    let failed = false;
    try {
      await api.post("/workbench/connectors/secret", { env, value }, { timeoutMs: 30000 });
      state.wbPluginsNotice = `Saved ${env}.`;
    } catch (err) {
      failed = true;
      state.wbPluginsError = describe(err) || String(err);
    } finally {
      state.wbPluginsBusy = false;
    }
    await loadPlugins({ preserveError: failed });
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
    } else if (section === "tasks") {
      await loadTasks();
    } else if (section === "journal") {
      await loadJournal();
    }
  }

  /** Load plain-English journal & nightshift report. */
  async function loadJournal() {
    state.wbJournalLoading = true;
    state.wbJournalError = "";
    try {
      state.wbJournal = await api.get("/workbench/journal");
    } catch (err) {
      state.wbJournalError = describe(err) || String(err);
    }
    state.wbJournalLoading = false;
    render();
  }

  /** Load scheduled & custom tasks from /workbench/jobs. */
  async function loadTasks({ preserveError = false } = {}) {
    state.wbTasksLoading = true;
    if (!preserveError) state.wbTasksError = "";
    try {
      state.wbTasks = await api.get("/workbench/jobs");
    } catch (err) {
      if (!preserveError) state.wbTasksError = describe(err) || String(err);
    }
    state.wbTasksLoading = false;
    render();
  }

  function setTasksTab(tab) {
    state.wbTasksTab = tab === "active" || tab === "history" ? tab : "scheduled";
    render();
  }

  function setTasksSearch(query) {
    const rootEl = boundRoot;
    const prev = rootEl?.querySelector?.("#fw-tasks-search");
    const hadFocus = Boolean(prev && rootEl?.ownerDocument?.activeElement === prev);
    const start = hadFocus && typeof prev.selectionStart === "number" ? prev.selectionStart : null;
    const end = hadFocus && typeof prev.selectionEnd === "number" ? prev.selectionEnd : null;
    state.wbTasksSearch = String(query || "");
    render();
    if (hadFocus && rootEl) {
      const next = rootEl.querySelector("#fw-tasks-search");
      if (next) {
        next.focus();
        if (start !== null && end !== null && typeof next.setSelectionRange === "function") {
          next.setSelectionRange(start, end);
        }
      }
    }
  }

  function toggleTasksCreate() {
    state.wbTasksCreateOpen = !state.wbTasksCreateOpen;
    render();
  }

  function selectTask(id) {
    state.wbTasksSelected = id || "";
    render();
  }

  async function createTask(form) {
    if (!form || state.wbTasksBusy) return;
    const values = new FormData(form);
    const body = {
      title: String(values.get("title") || "").trim(),
      prompt: String(values.get("prompt") || "").trim(),
      schedule: String(values.get("schedule") || "on_demand").trim(),
      kind: String(values.get("kind") || "side").trim(),
      website_url: String(values.get("website_url") || "").trim(),
    };
    state.wbTasksBusy = "create";
    state.wbTasksError = "";
    state.wbTasksNotice = "";
    render();
    let failed = false;
    try {
      const res = await api.post("/workbench/jobs/create", body, { timeoutMs: 30000 });
      state.wbTasksCreateOpen = false;
      state.wbTasksNotice = res?.job?.title ? `Created task "${res.job.title}".` : "Task created.";
      form.reset?.();
    } catch (err) {
      failed = true;
      state.wbTasksError = describe(err) || String(err);
    } finally {
      state.wbTasksBusy = "";
    }
    await loadTasks({ preserveError: failed });
  }

  async function runTask(id) {
    if (!id || state.wbTasksBusy) return;
    state.wbTasksBusy = id;
    state.wbTasksError = "";
    state.wbTasksNotice = "";
    render();
    let failed = false;
    try {
      await api.post("/workbench/jobs/run", { id }, { timeoutMs: 60000 });
      state.wbTasksNotice = "Task started.";
    } catch (err) {
      failed = true;
      state.wbTasksError = describe(err) || String(err);
    } finally {
      state.wbTasksBusy = "";
    }
    await loadTasks({ preserveError: failed });
  }

  async function markTaskDone(runId) {
    if (!runId || state.wbTasksBusy) return;
    state.wbTasksBusy = runId;
    state.wbTasksError = "";
    state.wbTasksNotice = "";
    render();
    let failed = false;
    try {
      await api.post("/workbench/jobs/done", { run_id: runId }, { timeoutMs: 30000 });
      state.wbTasksNotice = `Marked ${runId} done.`;
    } catch (err) {
      failed = true;
      state.wbTasksError = describe(err) || String(err);
    } finally {
      state.wbTasksBusy = "";
    }
    await loadTasks({ preserveError: failed });
  }

  async function toggleTaskGpu(id, countGpu) {
    if (!id || state.wbTasksBusy) return;
    state.wbTasksBusy = id;
    state.wbTasksError = "";
    state.wbTasksNotice = "";
    let failed = false;
    try {
      await api.post("/workbench/jobs/toggle-gpu", { id, count_gpu: Boolean(countGpu) }, { timeoutMs: 30000 });
      state.wbTasksNotice = countGpu ? "Task counts toward GPU budget." : "Task marked GPU exempt.";
    } catch (err) {
      failed = true;
      state.wbTasksError = describe(err) || String(err);
    } finally {
      state.wbTasksBusy = "";
    }
    await loadTasks({ preserveError: failed });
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
    return ["mcp", "plugins", "connectors", "skills", "autonomy", "screen", "tasks", "journal"].includes(section);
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

      // Plugins marketplace & inspector actions.
      const plugTabBtn = target.closest('[data-action="plugins-tab"]');
      if (plugTabBtn) {
        setPluginsTab(plugTabBtn.dataset.tab || "marketplace");
        return;
      }

      const plugFilterBtn = target.closest('[data-action="plugins-filter"]');
      if (plugFilterBtn) {
        setPluginsCategory(plugFilterBtn.dataset.category || "all");
        return;
      }

      if (target.closest('[data-action="plugins-sync-directories"]')) {
        void syncDirectories();
        return;
      }

      if (target.closest('[data-action="plugins-scan-tools"]')) {
        void scanToolAddons();
        return;
      }

      const plugInspectBtn = target.closest('[data-action="plugins-inspect-item"]');
      if (plugInspectBtn) {
        selectPluginItem(plugInspectBtn.dataset.kind || "local", plugInspectBtn.dataset.id || "");
        return;
      }

      if (target.closest('[data-action="plugins-close-inspector"]')) {
        closePluginInspector();
        return;
      }

      const plugFetchDirBtn = target.closest('[data-action="plugins-fetch-directory"]');
      if (plugFetchDirBtn) {
        void fetchDirectoryEntry(plugFetchDirBtn.dataset.key || "", plugFetchDirBtn.dataset.commit || "");
        return;
      }

      const plugCuratedInstallBtn = target.closest('[data-action="plugins-install-curated"]');
      if (plugCuratedInstallBtn) {
        void installCuratedConnector(plugCuratedInstallBtn.dataset.connector || "");
        return;
      }

      const plugCuratedToggleBtn = target.closest('[data-action="plugins-toggle-curated"]');
      if (plugCuratedToggleBtn) {
        void toggleCuratedConnector(
          plugCuratedToggleBtn.dataset.connector || "",
          plugCuratedToggleBtn.dataset.enable === "true",
        );
        return;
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
        if (connectorSaveBtn.closest("[data-plugins-inspector]")) {
          void savePluginSecret(env, value);
        } else {
          void saveConnectorSecret(env, value);
        }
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

      // Refresh button on dashboard/autonomy or dashboard/tasks.
      if (target.closest('[data-action="refresh"]') && state.route?.tab === "dashboard" && state.route?.section === "autonomy") {
        void loadAutonomy();
      }
      if (target.closest('[data-action="refresh"]') && state.route?.tab === "dashboard" && state.route?.section === "tasks") {
        void loadTasks();
      }
      if (target.closest('[data-action="refresh"]') && state.route?.tab === "dashboard" && state.route?.section === "journal") {
        void loadJournal();
      }

      const tasksTabBtn = target.closest('[data-action="tasks-tab"]');
      if (tasksTabBtn) {
        setTasksTab(tasksTabBtn.dataset.tab || "scheduled");
        return;
      }
      if (target.closest('[data-action="tasks-toggle-create"]')) {
        toggleTasksCreate();
        return;
      }
      const tasksInspectBtn = target.closest('[data-action="tasks-inspect"]');
      if (tasksInspectBtn) {
        selectTask(tasksInspectBtn.dataset.jobId || "");
        return;
      }
      if (target.closest('[data-action="tasks-close-inspector"]')) {
        selectTask("");
        return;
      }
      const tasksRunBtn = target.closest('[data-action="tasks-run-now"]');
      if (tasksRunBtn) {
        void runTask(tasksRunBtn.dataset.jobId || "");
        return;
      }
      const tasksDoneBtn = target.closest('[data-action="tasks-mark-done"]');
      if (tasksDoneBtn) {
        void markTaskDone(tasksDoneBtn.dataset.runId || "");
        return;
      }
      const tasksGpuBtn = target.closest('[data-action="tasks-toggle-gpu"]');
      if (tasksGpuBtn) {
        void toggleTaskGpu(tasksGpuBtn.dataset.jobId || "", tasksGpuBtn.dataset.countGpu === "true");
        return;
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
      if (evt.target.matches?.('[data-action="plugins-toggle-part"]')) {
        toggleDirectoryPart(evt.target.dataset.partKind || "skill", evt.target.dataset.partName || "", Boolean(evt.target.checked));
      }
    });

    // Directory parts install form submit.
    rootEl.addEventListener("submit", (evt) => {
      const form = evt.target.closest("#fw-dir-parts-form");
      if (!form) return;
      evt.preventDefault();
      void installDirectoryParts(form.dataset.key || "", form.dataset.commit || "");
    });

    // Tasks create form submit.
    rootEl.addEventListener("submit", (evt) => {
      const form = evt.target.closest("#fw-tasks-create-form");
      if (!form) return;
      evt.preventDefault();
      void createTask(form);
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

    // Plugins search + MCP tool / arguments input bindings.
    rootEl.addEventListener("input", (evt) => {
      if (evt.target.id === "fw-plugins-search") {
        setPluginsSearch(evt.target.value);
      }
      if (evt.target.id === "fw-tasks-search") {
        setTasksSearch(evt.target.value);
      }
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

  return { handles, loadLogs, loadMcp, checkMcpHealth, inspectMcpServer, callMcpTool, loadSection, bind, loadPlugins, setPluginsTab, setPluginsCategory, setPluginsSearch, selectPlugin, selectPluginItem, closePluginInspector, syncDirectories, scanToolAddons, fetchDirectoryEntry, toggleDirectoryPart, installDirectoryParts, installCuratedConnector, toggleCuratedConnector, savePluginSecret, installPlugin, togglePlugin, removePlugin, loadConnectors, installConnector, saveConnectorSecret, addConnector, toggleConnector, removeConnector, loadSkills, selectSkill, previewSkillEdit, applySkillEdit, discardSkillEdit, revertCustomization, loadAutonomy, runAutonomyAction, loadScreen, startScreenWatch, stopScreenWatch, captureScreenFrame, loadTasks, setTasksTab, setTasksSearch, toggleTasksCreate, selectTask, createTask, runTask, markTaskDone, toggleTaskGpu, loadJournal };
}
