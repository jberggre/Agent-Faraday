/* Keep a reader where they were when a poll or a stream event rebuilds the page.
 *
 * Both shells replace their whole subtree on every status poll and run event,
 * which detaches every scroll container and silently returns it to the top.
 * This module records each container's offset and whether it was at its
 * newest point, then pairs the records back onto the rebuilt containers by a
 * stable key. A conversation seen for the first time opens at its newest
 * point; a reader who scrolled up stays there until they choose otherwise.
 */

const CONTAINERS = [
  ".fa-app-conversation",
  ".fa-app-scroll",
  ".fa-app-page",
  ".fw-content",
  ".fw-chat-scroll",
  ".fw-chat-list",
  ".fw-inspector",
  // Pages and panels that scroll on their own; each was measured jumping to the top on a poll.
  ".fa-dash-page",
  ".fa-auto-page",
  ".fa-connections-hub",
  ".fa-settings-content",
  ".fa-app-model-menu",
  ".fa-app-changes",
  ".fa-app-diff",
  ".fa-market-text",
  ".fa-app-approval-detail",
  ".fa-app-context-picker",
  ".fa-modal-body",
  ".fa-wizard-body",
  ".fa-project-list",
  "[data-scroll-preserve]",
].join(",");

function tagOf(node) {
  return String(node?.tagName || node?.nodeName || "node").toLowerCase();
}

export function containerKey(node) {
  const explicit = node?.dataset?.scrollKey;
  if (explicit !== undefined && explicit !== null && String(explicit) !== "") return `key:${explicit}`;
  if (node?.id) return `#${node.id}`;
  const classes = String(node?.className || "")
    .trim()
    .split(/\s+/)
    .filter(Boolean)
    .join(".");
  return classes ? `${tagOf(node)}.${classes}` : tagOf(node);
}

function nodesOf(root, selector) {
  if (!root || typeof root.querySelectorAll !== "function") return [];
  try {
    return Array.from(root.querySelectorAll(selector));
  } catch {
    return [];
  }
}

function isScroller(node) {
  return Boolean(node) && typeof node.scrollTop === "number" && typeof node.scrollHeight === "number";
}

export function captureScroll(root, { selector = CONTAINERS, threshold = 8 } = {}) {
  const saved = [];
  for (const node of nodesOf(root, selector)) {
    if (!isScroller(node)) continue;
    const top = node.scrollTop;
    const height = Math.max(0, node.scrollHeight - (node.clientHeight || 0));
    // "At the bottom" is only true somewhere to be. An empty container has height 0, so the old
    // test held for a reader parked at its top: on #/dashboard the section renders after the
    // first poll captured it empty, and the page opened scrolled to its own end.
    saved.push({
      key: containerKey(node),
      top,
      atBottom: height > 0 && top > 0 && height - top <= threshold,
    });
  }
  return saved;
}

export function restoreScroll(root, saved, { selector = CONTAINERS, defaultBottom = "" } = {}) {
  if (!Array.isArray(saved) || saved.length === 0) {
    if (defaultBottom) scrollToBottom(root, defaultBottom);
    return;
  }
  const queues = new Map();
  for (const entry of saved) {
    if (!entry) continue;
    const key = String(entry.key || "");
    if (!key) continue;
    if (!queues.has(key)) queues.set(key, []);
    queues.get(key).push(entry);
  }
  const seen = new Set();
  for (const node of nodesOf(root, selector)) {
    if (!isScroller(node)) continue;
    const key = containerKey(node);
    const queue = queues.get(key);
    if (!queue || queue.length === 0) continue;
    const entry = queue.shift();
    seen.add(key);
    const max = Math.max(0, node.scrollHeight - (node.clientHeight || 0));
    node.scrollTop = entry.atBottom ? max : Math.min(entry.top, max);
  }
  if (defaultBottom) {
    for (const node of nodesOf(root, defaultBottom)) {
      if (isScroller(node) && !seen.has(containerKey(node))) node.scrollTop = node.scrollHeight;
    }
  }
}

function scrollToBottom(root, selector) {
  for (const node of nodesOf(root, selector)) {
    if (isScroller(node)) node.scrollTop = node.scrollHeight;
  }
}

/** True while the reader is within `threshold` of the newest point. */
export function nearBottom(node, threshold = 8) {
  if (!isScroller(node)) return true;
  return node.scrollHeight - node.scrollTop - (node.clientHeight || 0) <= threshold;
}
