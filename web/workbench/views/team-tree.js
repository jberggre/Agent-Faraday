import { escapeHtml, escapeAttr } from "../ui.js";
import { draftedTree, draftSize, reportsToOptions, helperOptions, modelLabel, chatOptions as chatOpts, shownChildren } from "../team-draft.js";

/**
 * Trace a named route through the tree.
 *
 * @param {{ routes?: Record<string, string[]>, helpers?: Array<{name: string, state?: string}> }} tree
 * @param {string} route
 * @returns {Array<{position: string, name: string, model: string, then: Array<{helper: string, state: string}>}>}
 */
export function traceRoute(tree, route) {
  const ids = tree.routes?.[route];
  if (!ids || !Array.isArray(ids)) return [];

  const helpers = tree.helpers || [];
  const helperMap = new Map();
  for (const h of helpers) {
    helperMap.set(h.name, h);
  }

  // Build a lookup: position id → position object
  const posMap = new Map();
  for (const p of tree.positions || []) {
    posMap.set(p.id, p);
  }

  return ids.map((id) => {
    const pos = posMap.get(id);
    if (!pos) return null;
    const hands = pos.hands_to || [];
    const then = hands.map((name) => {
      const helper = helperMap.get(name);
      return { helper: name, state: helper ? helper.state : "unknown" };
    });
    return {
      position: id,
      name: pos.name,
      model: pos.model || "none",
      then,
    };
  }).filter(Boolean);
}

// ── Compact card helpers ─────────────────────────────────────

/** Why some nodes have no settings of their own. */
export const MANAGED_TIP = "Managed by the Front Desk and the background workers. Nothing here needs setting by hand.";
export const FRONT_DESK_TIP = "Your front desk: it sends each request to the right seat";
export const MANAGED_NOTICE = "A worker manages this node. The Front Desk and the background workers run it, so it has no model or reporting line for you to set.";

/** Determine the status dot class for a position. */
function dotClass(pos) {
  if (!pos.model || pos.model === "none") return "none";
  const hands = pos.hands_to || [];
  if (hands.length === 0) return "ready";
  const helperMap = new Map();
  for (const h of (pos._helpers || [])) {
    helperMap.set(h.name, h);
  }
  const readyCount = hands.filter((name) => {
    const h = helperMap.get(name);
    return h && h.state === "ready";
  }).length;
  return readyCount > 0 ? "ready" : "warn";
}

/** Compute 1-2 uppercase initials for a Workday-style role avatar. */
function roleInitials(name, id) {
  const words = String(name || id || "?").trim().split(/\s+/).filter(Boolean);
  if (words.length >= 2) return (words[0][0] + words[1][0]).toUpperCase();
  return String(words[0] || "?").slice(0, 2).toUpperCase();
}

/** Build a compact Workday-style org card for a position (button element). */
function renderCompactCard(pos, routeSet, routeIds, helpers, catalogue = [], selectedId = "") {
  const modelLine = escapeHtml(modelLabel(pos.model || "", catalogue));
  const dotCls = dotClass({ ...pos, _helpers: helpers });
  const hasReports = (pos.reports && pos.reports.length > 0);
  const initials = escapeHtml(roleInitials(pos.name, pos.id));

  let cardClass = "fa-team-card";
  if (routeSet.has(pos.id)) {
    cardClass += " is-on-route";
  }
  if (selectedId && pos.id === selectedId) {
    cardClass += " is-selected";
  }

  let badgeMarkup = "";
  const idx = routeIds.indexOf(pos.id);
  if (idx !== -1) {
    badgeMarkup = `<span class="fa-team-step">${idx + 1}</span>`;
  }

  let countBadge = "";
  if (hasReports) {
    const n = pos.reports.length;
    countBadge = `<span class="fa-team-count" title="${n} report${n === 1 ? '' : 's'}">${n}</span>`;
  }

  const helperCount = (pos.hands_to || []).length;
  const helperPill = helperCount > 0
    ? `<span class="fa-team-dept">${helperCount} helper${helperCount === 1 ? "" : "s"}</span>`
    : (pos.kind === "images" ? `<span class="fa-team-dept">Media</span>` : "");

  const managed = pos.managed_by === "workers"
    ? `<span class="fa-team-managed" role="img" title="${escapeAttr(MANAGED_TIP)}" aria-label="${escapeAttr(MANAGED_TIP)}">i</span>`
    : "";

  const deskTitle = pos.front_desk ? ` title="${escapeAttr(FRONT_DESK_TIP)}"` : "";
  const dotTitle = dotCls === "ready" ? "Ready" : dotCls === "warn" ? "Needs attention" : "Not assigned";

  return `<button type="button" class="${cardClass}" data-action="tt-open" data-position="${escapeAttr(pos.id)}"${deskTitle} aria-label="Open settings for ${escapeHtml(pos.name)}">
  ${managed}<span class="fa-team-avatar is-${dotCls}" aria-hidden="true">${initials}</span>
  <h3>${escapeHtml(pos.name)}</h3>
  ${badgeMarkup}
  <p>${modelLine}</p>
  <span class="fa-team-card-meta">
    <span class="fa-team-dot is-${dotCls}" title="${escapeAttr(dotTitle)}"></span>
    ${helperPill}
    ${countBadge}
  </span>
</button>`;
}

/** Recursively render a subtree of compact cards. */
function renderCompactSubtree(tree, parentId, routeSet, routeIds, helpers, catalogue = [], selectedId = "") {
  const kids = shownChildren(tree, parentId);
  if (kids.length === 0) return "";
  const items = kids.map((pos) => {
    const card = renderCompactCard(pos, routeSet, routeIds, helpers, catalogue, selectedId);
    const sub = renderCompactSubtree(tree, pos.id, routeSet, routeIds, helpers, catalogue, selectedId);
    return `<li class="fa-team-node">${card}${sub ? `<ul class="fa-team-children">\n${sub}</ul>` : ""}</li>`;
  }).join("\n");
  return `<ul class="fa-team-children">\n${items}\n</ul>`;
}

// ── Panel helpers ────────────────────────────────────────────

/** Build a model `<select>` from providers. */
function modelSelect(providers, currentValue, positionId, selectClass = "fa-team-model", { name = "", action = "tt-model" } = {}) {
  const thisComputer = [];
  const cloud = [];

  for (const p of providers) {
    if (p.hosted) {
      cloud.push(p);
    } else {
      thisComputer.push(p);
    }
  }

  function buildOptions(group) {
    return group.flatMap((p) =>
      p.models.map((m) => {
        const disabled = !m.available ? ' disabled' : '';
        const selected = m.model === currentValue ? ' selected' : '';
        return `<option value="${escapeAttr(m.model)}"${selected}${disabled}>${escapeHtml(m.model)}</option>`;
      })
    );
  }

  const thisComputerOpts = buildOptions(thisComputer).join("\n");
  const cloudOpts = buildOptions(cloud).join("\n");

  // When the current model is "none" or empty, add an empty first option
  const isEmpty = !currentValue || currentValue === "none";
  const firstOption = isEmpty ? `<option value="" selected>No model</option>` : "";

  const nameAttr = name ? ` name="${escapeAttr(name)}"` : "";
  const actionAttr = action ? ` data-action="${escapeAttr(action)}"` : "";

  return `<select class="${escapeAttr(selectClass)} tt-model"${nameAttr}${actionAttr} data-position="${escapeAttr(positionId)}">
${firstOption}
  <optgroup label="This computer">
${thisComputerOpts}
  </optgroup>
  <optgroup label="Cloud">
${cloudOpts}
  </optgroup>
</select>`;
}

/** Build the "Add helper" `<select>` for a position. */
function addHelperSelect(tree, positionId) {
  const opts = helperOptions(tree, positionId);
  const options = opts.map((h) => {
    const disabled = h.disabled ? ' disabled' : '';
    const text = h.disabled ? `${escapeHtml(h.name)} (unavailable: ${escapeHtml(h.reason ?? "")})` : escapeHtml(h.name);
    return `<option value="${escapeAttr(h.name)}"${disabled}>${text}</option>`;
  }).join("\n");

  return `<select data-action="tt-add-helper" data-position="${escapeAttr(positionId)}">
  <option value="" disabled selected>Add helper</option>
${options}
</select>`;
}

/** Build the "Reports to" `<select>` for a position. */
function reportsToSelect(tree, positionId) {
  const opts = reportsToOptions(tree, positionId);
  // opts is ["owner", ...position ids]
  const options = opts.map((o) => {
    const current = (tree.positions.find((p) => p.id === positionId) || {}).reports_to || "owner";
    const selected = o === current ? ' selected' : '';
    const label = o === "owner" ? "You" : (() => {
      const pos = tree.positions.find((p) => p.id === o);
      return pos ? pos.name : o;
    })();
    return `<option value="${escapeAttr(o)}"${selected}>${escapeHtml(label)}</option>`;
  }).join("\n");

  return `<select class="tt-reports-to" data-action="tt-reports-to" data-position="${escapeAttr(positionId)}">
${options}
</select>`;
}

/** Build a Fallbacks row for a chat provider. */
function chatFallbackRow(provider, index, positionId) {
  return `<li class="fa-team-fallback-row is-chat">
  <span class="fa-team-fallback-name">${escapeHtml(provider)}</span>
  <button type="button" data-action="tt-chat-up" data-position="${escapeAttr(positionId)}" data-index="${index}" aria-label="Move up">↑</button>
  <button type="button" data-action="tt-chat-down" data-position="${escapeAttr(positionId)}" data-index="${index}" aria-label="Move down">↓</button>
  <button type="button" data-action="tt-chat-remove" data-position="${escapeAttr(positionId)}" data-index="${index}" aria-label="Remove">×</button>
</li>`;
}

/** Build a Fallbacks row for a helper. */
function helperFallbackRow(name, stateClass, index, positionId) {
  return `<li class="fa-team-fallback-row is-helper ${stateClass}">
  <span class="fa-team-fallback-name">${escapeHtml(name)}</span>
  <button type="button" data-action="tt-up" data-position="${escapeAttr(positionId)}" data-index="${index}" aria-label="Move up">↑</button>
  <button type="button" data-action="tt-down" data-position="${escapeAttr(positionId)}" data-index="${index}" aria-label="Move down">↓</button>
  <button type="button" data-action="tt-remove" data-position="${escapeAttr(positionId)}" data-index="${index}" aria-label="Remove">×</button>
</li>`;
}

/** Build the Fallbacks tree for a position. */
function renderFallbacks(tree, draft, pos, providersOrCatalogue) {
  const editTree = draftedTree(tree, draft || { changes: [] });
  const epos = editTree.positions.find((p) => p.id === pos.id);
  if (!epos) return "";

  let rows = "";

  // 1. Own model (no buttons)
  const ownLabel = modelLabel(epos.model || "none", providersOrCatalogue || []);
  rows += `<li class="fa-team-fallback-model">${escapeHtml(ownLabel)}</li>`;

  // 2. Chat fallbacks
  const chatList = epos.chat || [];
  chatList.forEach((provider, i) => {
    rows += chatFallbackRow(provider, i, pos.id);
  });

  // 3. Helpers in hands_to
  const handsList = epos.hands_to || [];
  const helperMap = new Map();
  for (const h of (tree.helpers || [])) {
    helperMap.set(h.name, h);
  }
  handsList.forEach((name, i) => {
    const h = helperMap.get(name);
    const stateClass = h ? `is-${escapeHtml(h.state)}` : "is-unknown";
    rows += helperFallbackRow(name, stateClass, i, pos.id);
  });

  return `<ol class="fa-team-fallbacks">${rows}</ol>`;
}

/** Build the add-role form HTML. */
function addRoleFormHTML(positionId, providers) {
  const modelDropdown = modelSelect(providers, "none", positionId, "fa-team-model", { name: "model", action: "" });
  return `
<form class="fa-team-addrole" data-action="tt-add-role-form" data-position="${escapeAttr(positionId)}">
  <label>Name: <input type="text" name="name"></label>
  <label>ID: <input type="text" name="id"></label>
  <label>Model: ${modelDropdown}</label>
  <label>Role description: <input type="text" name="mandate"></label>
  <label>Task ID: <input type="text" name="task_id"></label>
  <label>Task text: <textarea name="task_text"></textarea></label>
  <button type="submit">Add role</button>
</form>`;
}

/** Build the "Add a chat model" select from providers. */
function addChatSelect(providers, positionId) {
  const available = chatOpts({ positions: [] }, positionId, providers);
  const options = available.map((id) => `<option value="${escapeAttr(id)}">${escapeHtml(id)}</option>`).join("\n");
  return `<select data-action="tt-add-chat" data-position="${escapeAttr(positionId)}">
  <option value="" disabled selected>Add a chat model</option>
${options}
</select>`;
}

/** Build the draft bar HTML. */
function draftBarHTML(changeCount, previewMode, previewData, previewError, confirmValue, busy) {
  const count = changeCount;
  let label;
  if (count === 0) {
    label = "No changes yet";
  } else if (count === 1) {
    label = "1 change";
  } else {
    label = `${count} changes`;
  }

  const previewDisabled = count === 0 || busy ? ' disabled' : '';
  const confirmAttr = confirmValue !== undefined && confirmValue !== "" ? ` value="${escapeAttr(confirmValue)}"` : "";
  const applyDisabled = confirmValue !== "APPLY TEAM" ? ' disabled' : '';

  let previewContent = "";
  if (previewMode) {
    // Preview words as a list
    const wordsList = (previewData.words || []).map((w) => `<li>${escapeHtml(w)}</li>`).join("\n");
    const wordsMarkup = wordsList ? `<ul class="fa-team-preview-words">\n${wordsList}\n</ul>` : "";

    // Diffs
    const agentsDiff = previewData.agents_diff !== undefined && previewData.agents_diff !== null
      ? `<pre class="fa-team-diff">${escapeHtml(previewData.agents_diff)}</pre>`
      : "";
    const configDiff = previewData.config_diff !== undefined && previewData.config_diff !== null
      ? `<pre class="fa-team-diff">${escapeHtml(previewData.config_diff)}</pre>`
      : "";

    // Lint result
    const lintResult = previewData.lint_ok !== false
      ? "Roster check passed"
      : escapeHtml(previewData.lint_problems ?? "");

    // Restart note
    const restartNote = previewData.restart_needed
      ? `<p class="fa-team-restart-note">Restart Faraday's services to use this</p>`
      : `<p class="fa-team-restart-note">Takes effect without a restart</p>`;

    // Confirm input and apply button
    const confirmInput = `<input id="tt-confirm"${confirmAttr} placeholder="Type APPLY TEAM" aria-label="Type confirmation phrase">`;
    const applyBtn = `<button type="submit" data-action="tt-apply"${applyDisabled}>Apply</button>`;

    previewContent = `
<div class="fa-team-preview">
${wordsMarkup}
${agentsDiff}
${configDiff}
<p>${lintResult}</p>
${restartNote}
<form class="fa-team-confirm-form" data-action="tt-apply-form">${confirmInput}${applyBtn}</form>
</div>`;
  }

  let errorContent = "";
  if (previewError) {
    errorContent = `<p class="fa-team-error">${escapeHtml(previewError)}</p>`;
  }

  return `
<div class="fa-team-draftbar">
<p>${label}</p>
<button type="button" data-action="tt-preview"${previewDisabled}>Preview</button>
<button type="button" data-action="tt-discard">Discard</button>
${errorContent}
${previewContent}
</div>`;
}

/**
 * Render a team tree view.
 *
 * @param {{ tree?: object | null, selected?: string, error?: string, route?: string, draft?: object, catalogue?: Array, chatProviders?: Array, preview?: object | null, previewError?: string, confirm?: string, busy?: boolean, addRole?: string, notice?: string, advice?: Array, adviceAll?: boolean }} opts
 * @returns {string}
 */
function renderTeamTreeInner({ tree = null, selected = "", error = "", route = "", draft, catalogue = [], chatProviders = [], preview = null, previewError = "", confirm = "", busy = false, addRole = "", notice = "", advice = [], adviceAll = false } = {}) {
  // Missing tree → placeholder message
  if (!tree) {
    return `<section class="fa-team-page">The team has not loaded yet.</section>`;
  }

  // Error state
  if (error) {
    return `<section class="fa-team-page"><p class="fa-team-error">${escapeHtml(error)}</p></section>`;
  }

  const root = tree.root || "owner";
  const positions = tree.positions || [];
  const helpers = tree.helpers || [];
  const routes = tree.routes || {};

  // Build a lookup: helper name → helper object
  const helperMap = new Map();
  for (const h of helpers) {
    helperMap.set(h.name, h);
  }

  // Build a lookup: position id → position object
  const posMap = new Map();
  for (const p of positions) {
    posMap.set(p.id, p);
  }

  // Resolve the route ids
  const routeIds = routes[route] || [];
  const routeSet = new Set(routeIds);

  // ── Draft bar (shown when draft has changes) ───────────────
  let draftBar = "";
  if (draft && draft.changes && draft.changes.length > 0) {
    draftBar = draftBarHTML(draftSize(draft), !!preview, preview || undefined, previewError, confirm, busy);
  }

  // ── Suggestions strip (above the tree) ─────────────────────
  const adviceItems = Array.isArray(advice) ? advice : [];
  let suggestionsStrip = "";
  const stripItems = adviceItems
    .map((item, index) => ({ item, index }))
    .filter(({ item }) => item.position && item.kind !== "gpu_unknown");
  if (stripItems.length > 0 && !preview) {
    const showAll = adviceAll;
    const visible = showAll ? stripItems : stripItems.slice(0, 3);
    const itemsHtml = visible.map(({ item, index: i }) => {
      const text = escapeHtml(item.text || "");
      if (item.change !== null && item.change !== undefined) {
        return `<li class="fa-team-suggestion-item">
  <span>${text}</span>
  <button type="button" class="fa-team-suggestion-use" data-action="tt-use-advice" data-advice-index="${i}">Use this</button>
</li>`;
      }
      return `<li class="fa-team-suggestion-item">
  <span>${text}</span>
</li>`;
    }).join("\n");
    const note = stripItems.length > 3
      ? `<button type="button" class="fa-team-suggestion-all" data-action="tt-advice-all">Show all ${stripItems.length}</button>`
      : "";
    suggestionsStrip = `<section class="fa-team-suggestions" aria-label="Suggestions"><h2>Suggestions</h2><ul>${itemsHtml}</ul>${note ? `<div class="fa-team-suggestion-note">${note}</div>` : ""}</section>`;
  }

  // ── Panel for selected position ────────────────────────────
  let panelHtml = "";
  if (selected && selected === root && !posMap.has(selected)) {
    const ownerLabel = root === "owner" ? "You" : root;
    panelHtml = `
<aside class="fa-team-panel" aria-label="The ${escapeAttr(root)}">
  <div class="fa-team-panel-head">
    <h2>${escapeHtml(ownerLabel)}</h2>
    <button type="button" data-action="tt-close">Close</button>
  </div>
  <div class="fa-team-panel-section"><p>${root === "owner" ? "You sit at the top of the team. Every position reports up to you, and nothing here is changed without your say-so." : `The ${escapeHtml(root)} sits at the top of the team. Every position reports up to you, and nothing here is changed without your say-so.`}</p></div>
</aside>`;
  } else if (selected) {
    const pos = posMap.get(selected);
    if (pos && pos.managed_by === "workers") {
      const mandate = pos.mandate
        ? `<div class="fa-team-mandate"><h3>What it is for</h3><p>${escapeHtml(pos.mandate)}</p></div>`
        : "";
      panelHtml = `
<aside class="fa-team-panel" aria-label="Settings for ${escapeHtml(pos.name)}">
  <div class="fa-team-panel-head">
    <h2>${escapeHtml(pos.name)}</h2>
    <button type="button" data-action="tt-close">Close</button>
  </div>
  <p class="fa-team-managed-notice" role="note">${escapeHtml(MANAGED_NOTICE)}</p>
  ${mandate}
</aside>`;
    } else if (pos) {
      const editTree = draftedTree(tree, draft || { changes: [] });
      const epos = editTree.positions.find((p) => p.id === selected) || pos;

      // Mandate
      let mandateHtml = "";
      if (epos.mandate) {
        mandateHtml = `<div class="fa-team-mandate"><h3>What it is for</h3><p>${escapeHtml(epos.mandate)}</p></div>`;
      }

      // Images positions skip model, reports-to and add-role.
      const isImages = pos.kind === "images";

      // Model dropdown (skipped for images)
      let modelDropdown = "";
      if (!isImages) {
        modelDropdown = modelSelect(chatProviders.length > 0 ? chatProviders : catalogue, epos.model || "none", selected);
      }
      // Reports to dropdown (skipped for images)
      let reportsTo = "";
      if (!isImages) {
        reportsTo = reportsToSelect(editTree, selected);
      }

      // Fallbacks tree — label differs for images positions.
      const fallbacks = renderFallbacks(tree, draft, pos, chatProviders.length > 0 ? chatProviders : catalogue);
      let fallbacksHtml = "";
      if (isImages && !(epos.hands_to || []).length) {
        fallbacksHtml = `<div class="fa-team-panel-section">Images: no provider is switched on</div>`;
      } else if (fallbacks) {
        const label = isImages ? "Image providers, in the order tried" : "Backup models";
        fallbacksHtml = `<div class="fa-team-panel-section"><strong>${label}</strong>${fallbacks}</div>`;
      }

      // Add chat model select (skipped for images)
      let addChat = "";
      if (!isImages) {
        addChat = addChatSelect(chatProviders.length > 0 ? chatProviders : catalogue, selected);
      }

      // Add helper select (skipped for images)
      let addHelper = "";
      if (!isImages) {
        addHelper = addHelperSelect(editTree, selected);
      }

      // Add role form (inside panel when addRole matches)
      let addRoleForm = "";
      if (addRole === selected) {
        addRoleForm = addRoleFormHTML(selected, chatProviders.length > 0 ? chatProviders : catalogue);
      }

      // Suggestions for this role
      const roleAdvice = adviceItems.filter((a) => a.position === selected);
      let roleSuggestionsHtml = "";
      if (roleAdvice.length > 0) {
        const roleItemsHtml = roleAdvice.map((item, i) => {
          const text = escapeHtml(item.text || "");
          // Find the global index for the button
          const globalIdx = adviceItems.indexOf(item);
          if (item.change !== null && item.change !== undefined) {
            return `<li class="fa-team-suggestion-item">
  <span>${text}</span>
  <button type="button" class="fa-team-suggestion-use" data-action="tt-use-advice" data-advice-index="${globalIdx}">Use this</button>
</li>`;
          }
          return `<li class="fa-team-suggestion-item">
  <span>${text}</span>
</li>`;
        }).join("\n");
        roleSuggestionsHtml = `<div class="fa-team-panel-section"><strong>Suggestions for this role</strong><ul class="fa-team-suggestions-list">${roleItemsHtml}</ul></div>`;
      }

      panelHtml = `
<aside class="fa-team-panel" aria-label="Settings for ${escapeHtml(pos.name)}">
  <div class="fa-team-panel-head">
    <h2>${escapeHtml(pos.name)}</h2>
    <button type="button" data-action="tt-close">Close</button>
  </div>
  ${mandateHtml}
  ${!isImages ? `<div class="fa-team-panel-section">
    <label>Model<br>${modelDropdown}</label>
  </div>` : ""}
  ${!isImages ? `<div class="fa-team-panel-section">
    <label>${epos.front_desk ? "Requests it can't place go to" : "Reports to"}<br>${reportsTo}</label>
  </div>` : ""}
  ${fallbacksHtml}
  ${roleSuggestionsHtml}
  <div class="fa-team-panel-section">
    ${addChat}
  </div>
  <div class="fa-team-panel-section">
    ${addHelper}
  </div>
  ${!isImages ? `<button type="button" data-action="tt-add-role" data-position="${escapeAttr(selected)}">Add a role under this one</button>` : ""}
  ${addRoleForm}
</aside>`;
    }
  }

  // ── Tree (always rendered) ─────────────────────────────────
  const readyHelpers = helpers.filter((h) => h.state === "ready").length;
  const ownerLabel = root === "owner" ? "You" : root;
  const orgHeader = `<div class="fa-team-org-header">
  <div class="fa-team-org-title">
    <strong>Organization Directory</strong>
    <span>${positions.length} roles · ${readyHelpers}/${helpers.length} helpers ready · Click any card to inspect reporting line &amp; backup models</span>
  </div>
</div>`;

  const ownerCard = `<button type="button" class="fa-team-card fa-team-owner${selected === root ? " is-selected" : ""}" data-action="tt-open" data-position="${escapeAttr(root)}" aria-label="Open the ${escapeAttr(root)} panel">
  <span class="fa-team-avatar is-ready" aria-hidden="true">${escapeHtml(roleInitials(root, root))}</span>
  <h3>${escapeHtml(ownerLabel)}</h3>
  <span class="fa-team-dept">Executive</span>
</button>`;

  const treeBody = renderCompactSubtree(tree, "owner", routeSet, routeIds, helpers, catalogue, selected);

  // Route bar
  const routeKeys = Object.keys(routes);
  let routeBar = "";
  if (routeKeys.length > 0) {
    const buttons = routeKeys.map((name) => {
      const isActive = name === route;
      const cls = isActive ? "fa-team-route is-active" : "fa-team-route";
      return `<button type="button" class="${cls}" data-action="tt-route" data-route="${escapeAttr(name)}" ${isActive ? 'aria-pressed="true"' : ""}>${escapeHtml(name)}</button>`;
    }).join("\n");
    routeBar = `<div class="fa-team-routes">\n${buttons}\n</div>`;
  }

  // Trace list
  let traceMarkup = "";
  if (route && routeIds.length > 0) {
    const traceSteps = traceRoute(tree, route);
    const lines = traceSteps.map((step, i) => {
      const model = step.model === "none" ? "its own model" : escapeHtml(step.model);
      if (step.then.length === 0) {
        return `<li>${escapeHtml(step.name)} runs on ${model}. It has no helpers, so it works on its own model.</li>`;
      }
      const first = step.then[0];
      let rest = "";
      if (step.then.length > 1) {
        const others = step.then.slice(1).map((h) => escapeHtml(h.helper)).join(", ");
        rest = ` If that is busy or resting, to ${others}.`;
      }
      return `<li>${escapeHtml(step.name)} runs on ${model}. If its own model is busy it hands work to ${escapeHtml(first.helper)}.${rest}</li>`;
    });
    traceMarkup = `<ol class="fa-team-trace">\n${lines.join("\n")}\n</ol>`;
  }

  return `<section class="fa-team-page">
${draftBar}
${suggestionsStrip}
${orgHeader}
<div class="fa-team-head">
${routeBar}
${traceMarkup}
</div>
${ownerCard}
${treeBody}
${panelHtml}
</section>`;
}

/** Icon helper (minimal, for panel close button). */
function icon(name) {
  return `<svg class="fa-icon" aria-hidden="true"><use href="/faraday/assets/icons.svg#${name}"></use></svg>`;
}

export function renderTeamTree(opts = {}) {
  const html = renderTeamTreeInner(opts);
  const notice = String((opts && opts.notice) || "");
  if (!notice) return html;
  return html.replace('<section class="fa-team-page">', `<section class="fa-team-page"><p class="fa-team-notice">${escapeHtml(notice)}</p>`);
}

// ── Mini tree (Settings → Team) ─────────────────────────────

function renderMiniNode(tree, pos, selected, helpers) {
  const dot = dotClass({ ...pos, _helpers: helpers });
  const kids = shownChildren(tree, pos.id);
  const sub = kids.length
    ? `<ul class="fa-mini-children">${kids.map((kid) => renderMiniNode(tree, kid, selected, helpers)).join("")}</ul>`
    : "";
  const managed = pos.managed_by === "workers"
    ? `<span class="fa-mini-managed" title="${escapeAttr(MANAGED_TIP)}" aria-hidden="true">i</span>`
    : "";
  return `<li class="fa-mini-node"><button type="button" class="fa-mini-card${selected === pos.id ? " is-selected" : ""}" data-action="settings-team-pick" data-position="${escapeAttr(pos.id)}" aria-pressed="${selected === pos.id}" aria-label="${escapeAttr(pos.name)}">
<span class="fa-mini-avatar is-${dot}" aria-hidden="true">${escapeHtml(roleInitials(pos.name, pos.id))}</span>
<span class="fa-mini-role">${escapeHtml(pos.name)}</span>${managed}</button>${sub}</li>`;
}

/**
 * A compact version of the Dashboard team tree: small initial nodes joined by hierarchy lines.
 * It shares the card helpers above; nodes are buttons so the caller can show a node's settings.
 */
export function renderMiniTeamTree({ tree = null, selected = "" } = {}) {
  if (!tree || !Array.isArray(tree.positions)) {
    return `<p class="fa-settings-summary">The team has not loaded yet.</p>`;
  }
  const root = tree.root || "owner";
  const helpers = tree.helpers || [];
  const kids = shownChildren(tree, root);
  const ownerLabel = root === "owner" ? "You" : root;
  const rootNode = `<li class="fa-mini-node"><span class="fa-mini-card fa-mini-owner"><span class="fa-mini-avatar is-ready" aria-hidden="true">${escapeHtml(roleInitials(root, root))}</span><span class="fa-mini-role">${escapeHtml(ownerLabel)}</span></span>${
    kids.length ? `<ul class="fa-mini-children">${kids.map((kid) => renderMiniNode(tree, kid, selected, helpers)).join("")}</ul>` : ""
  }</li>`;
  return `<div class="fa-mini-tree" role="group" aria-label="Team hierarchy"><ul class="fa-mini-root">${rootNode}</ul></div>`;
}
