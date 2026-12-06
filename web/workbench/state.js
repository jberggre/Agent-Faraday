/* Fixed layout preferences. The server validates the same schema; this parser
 * gives the browser an early, visible explanation instead of trusting a patch.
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
export const WIDGETS = ["control", "runs", "conversations", "quick_actions"];
// The console also saves "vesper" and "bare" (TUI terminal mode); the browser accepts them cleanly.
export const WALLPAPERS = ["off", "nebula", "sparky", "vesper", "bare"];

export const WIDGET_CATALOG = {
  control: {
    title: "Host & control",
    detail: "Control service status and owner counts.",
  },
  runs: {
    title: "Runs",
    detail: "The active coding run and recent run activity.",
  },
  conversations: {
    title: "Conversations",
    detail: "Recent sessions, newest first.",
  },
  quick_actions: {
    title: "Quick actions",
    detail: "Start a chat, open a run, or customize Home.",
  },
};

/** A saved setting that still uses the companion's earlier name selects Sparky. */
export const currentName = (value) => (value === "buddy" ? "sparky" : value); // LEGACY-ALIAS

export const DEFAULT_PREFERENCES = Object.freeze({
  sidebar: Object.freeze([...SECTIONS]),
  collapsed: Object.freeze([]),
  home_widgets: Object.freeze([...WIDGETS]),
  wallpaper: "off",
  reduced_motion: false,
  experience_level: "know_a_little",
});

const EXPERIENCE_LEVELS = Object.freeze(["never_coded", "know_a_little", "developer"]);

function cloneDefaults() {
  return {
    sidebar: [...DEFAULT_PREFERENCES.sidebar],
    collapsed: [...DEFAULT_PREFERENCES.collapsed],
    home_widgets: [...DEFAULT_PREFERENCES.home_widgets],
    wallpaper: DEFAULT_PREFERENCES.wallpaper,
    reduced_motion: DEFAULT_PREFERENCES.reduced_motion,
    experience_level: DEFAULT_PREFERENCES.experience_level,
  };
}

function checkNames(value, allowed, key) {
  if (!Array.isArray(value) || !value.every((item) => typeof item === "string")) {
    throw new Error(`${key} must be a list of names`);
  }
  if (new Set(value).size !== value.length) throw new Error(`${key} contains duplicates`);
  const unknown = value.filter((item) => !allowed.includes(item));
  if (unknown.length) throw new Error(`${key} contains unknown entries: ${unknown.join(", ")}`);
  return [...value];
}

export function normalizePreferences(value) {
  if (!value || typeof value !== "object" || Array.isArray(value)) {
    throw new Error("preferences must be an object");
  }
  const allowed = Object.keys(DEFAULT_PREFERENCES);
  const unknown = Object.keys(value).filter((key) => !allowed.includes(key));
  if (unknown.length) throw new Error(`unknown preference key(s): ${unknown.join(", ")}`);
  const merged = { ...cloneDefaults(), ...value };
  merged.wallpaper = currentName(merged.wallpaper);
  merged.sidebar = checkNames(merged.sidebar, SECTIONS, "sidebar");
  merged.collapsed = checkNames(merged.collapsed, SECTIONS, "collapsed");
  merged.home_widgets = checkNames(merged.home_widgets, WIDGETS, "home_widgets");
  if (!WALLPAPERS.includes(merged.wallpaper)) {
    throw new Error("wallpaper must be off, nebula, sparky, vesper or bare");
  }
  if (typeof merged.reduced_motion !== "boolean") {
    throw new Error("reduced_motion must be a boolean");
  }
  if (!EXPERIENCE_LEVELS.includes(merged.experience_level)) {
    throw new Error(`experience_level must be one of ${EXPERIENCE_LEVELS.join(", ")}`);
  }
  return merged;
}

export function resetPreferences() {
  return cloneDefaults();
}

export function moveItem(items, from, to) {
  const list = [...items];
  if (!Number.isInteger(from) || !Number.isInteger(to) || from < 0 || to < 0 || from >= list.length || to >= list.length) {
    return list;
  }
  if (from === to) return list;
  const [item] = list.splice(from, 1);
  list.splice(to, 0, item);
  return list;
}

export function toggleMember(items, value) {
  return items.includes(value) ? items.filter((item) => item !== value) : [...items, value];
}

export const ACTIVE_RUN_STATUSES = Object.freeze(["queued", "running", "awaiting_approval"]);

export function isActiveRunStatus(value) {
  return ACTIVE_RUN_STATUSES.includes(String(value || "").toLowerCase());
}

/** Merge one approval event into the pending list without duplicating it. */
export function mergeApproval(approvals = [], change = {}) {
  const list = Array.isArray(approvals) ? approvals : [];
  const id = String(change?.approval_id || change?.id || "").trim();
  if (!id) return [...list];
  const status = String(change.status || "pending");
  const fields = { ...change };
  delete fields.approval_id;
  if (list.some((item) => item?.id === id)) {
    return list.map((item) => (item?.id === id ? { ...item, ...fields, id, status } : item));
  }
  return status === "pending" ? [...list, { ...fields, id, status }] : [...list];
}

/** The observable run status implied by an approval change, if any. */
export function runStatusForApproval(status) {
  if (status === "pending") return "awaiting_approval";
  if (status === "approved") return "running";
  return "";
}

export function createStore(initial = {}) {
  let value = { ...initial };
  const listeners = new Set();
  return {
    get: () => value,
    set(patch) {
      value = { ...value, ...patch };
      for (const listener of listeners) listener(value);
    },
    subscribe(listener) {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
  };
}
