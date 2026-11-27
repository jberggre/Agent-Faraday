/* Hash routes for the no-build workbench shell.
 *
 * Parsing is pure so the route table can be tested without a DOM. Unknown
 * hashes always land on Home; the old Faraday page remains the default until
 * Task 5B migrates its read-only pages.
 */

export const SECTIONS = [
  "home",
  "website",
  "network",
  "daemons",
  "automations",
  "agents",
  "providers",
  "logs",
  "settings",
];
/* The owner's operating views. They are routes but not preference sections:
 * the sidebar's customizable list stays exactly the nine sections it was, and
 * these three links are always drawn under it.
 */
export const TOOL_SECTIONS = ["connectors", "autonomy", "screen"];
export const SECTION_LABELS = {
  home: "Home",
  website: "Website",
  network: "Network",
  daemons: "Daemons",
  automations: "Automations",
  agents: "Agents",
  providers: "Providers",
  logs: "Logs",
  settings: "Settings",
  customize: "Customize",
  connectors: "Connectors",
  autonomy: "Autonomy",
  screen: "Screen",
};

const LEGACY_SECTIONS = {
  overview: "home",
  sites: "website",
  store: "website",
  knowledge: "website",
  operations: "daemons",
  integrations: "agents",
  mcp: "agents",
  plugins: "agents",
  rewards: "home",
};

function safeId(value) {
  const id = String(value || "").trim();
  return /^[A-Za-z0-9_-]{1,120}$/.test(id) ? id : "";
}

function fallback(query = new URLSearchParams()) {
  return { name: "home", section: "home", id: "", sub: "", query };
}

export function parseHash(hash = "") {
  const raw = String(hash || "").replace(/^#/, "");
  const splitAt = raw.indexOf("?");
  const pathPart = splitAt >= 0 ? raw.slice(0, splitAt) : raw;
  const queryPart = splitAt >= 0 ? raw.slice(splitAt + 1) : "";
  const query = new URLSearchParams(queryPart);
  let pieces;
  try {
    pieces = pathPart
      .replace(/^\/+|\/+$/g, "")
      .split("/")
      .filter(Boolean)
      .map((piece) => decodeURIComponent(piece));
  } catch {
    return fallback(query);
  }
  if (!pieces.length) return fallback(query);
  const head = pieces[0].toLowerCase();
  if (head === "customize") {
    return { name: "customize", section: "customize", id: "", sub: "", query };
  }
  if (head === "chat") {
    return { name: "chat", section: "home", id: safeId(pieces[1]), sub: "", query };
  }
  if (head === "runs") {
    return { name: "runs", section: "home", id: safeId(pieces[1]), sub: "", query };
  }
  if (SECTIONS.includes(head)) {
    return {
      name: head,
      section: head,
      id: "",
      sub: pieces.slice(1).map(safeId).filter(Boolean).join("/"),
      query,
    };
  }
  if (TOOL_SECTIONS.includes(head)) {
    return {
      name: head,
      section: "home",
      id: "",
      sub: pieces.slice(1).map(safeId).filter(Boolean).join("/"),
      query,
    };
  }
  if (LEGACY_SECTIONS[head]) {
    const section = LEGACY_SECTIONS[head];
    return { name: section, section, id: "", sub: head, query };
  }
  return fallback(query);
}

export function sectionForRoute(route) {
  if (!route || route.name === "customize") return "customize";
  if (route.name === "chat" || route.name === "runs") return "home";
  return SECTIONS.includes(route.section) ? route.section : "home";
}

export function routeHash(route = {}) {
  const name = String(route.name || "home").toLowerCase();
  const section = SECTIONS.includes(name) ? name : null;
  let path = "/home";
  if (section && name !== "home") path = `/${section}`;
  else if (TOOL_SECTIONS.includes(name)) path = `/${name}`;
  else if (name === "customize") path = "/customize";
  else if (name === "chat") path = route.id ? `/chat/${encodeURIComponent(route.id)}` : "/chat";
  else if (name === "runs") path = route.id ? `/runs/${encodeURIComponent(route.id)}` : "/runs";
  const query = new URLSearchParams();
  if (route.query instanceof URLSearchParams) {
    for (const [key, value] of route.query.entries()) query.append(key, value);
  } else if (route.query && typeof route.query === "object") {
    for (const [key, value] of Object.entries(route.query)) {
      if (value !== undefined && value !== null && value !== "") query.set(key, String(value));
    }
  }
  const suffix = query.toString();
  return `#${path}${suffix ? `?${suffix}` : ""}`;
}

export function createRouter(win = globalThis) {
  let listener = null;
  let started = false;
  const read = () => parseHash(win.location?.hash || "");
  const onHash = () => {
    if (listener) listener(read());
  };
  return {
    current: read,
    start(next) {
      listener = typeof next === "function" ? next : null;
      if (!started) {
        win.addEventListener?.("hashchange", onHash);
        started = true;
      }
      onHash();
    },
    stop() {
      if (started) win.removeEventListener?.("hashchange", onHash);
      started = false;
      listener = null;
    },
    navigate(route) {
      const hash = routeHash(route);
      if (win.location?.hash === hash) onHash();
      else if (win.location) win.location.hash = hash;
      else {
        onHash();
      }
    },
  };
}
