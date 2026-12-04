/** Category list in display order. */
export const CATEGORIES = [
  ["browser", "Browsers and testing"],
  ["docs", "Documents and files"],
  ["design", "Design and visuals"],
  ["code", "Code and review"],
  ["research", "Research and data"],
  ["plan", "Planning and process"],
  ["other", "Other"],
];

// Short words must stand alone ("ui" must not match "build"); longer ones match at the start of a word.
const rule = (whole, starts) => new RegExp(`\\b(?:${whole})\\b|\\b(?:${starts})`, "g");
const RULES = [
  ["browser", rule("e2e|chrome|cdp", "browser|playwright|screenshot|headless|end-to-end|web page|webpage|scrap|crawl|selenium")],
  ["docs", rule("pdf|csv|docx|xlsx|pptx|doc|docs|word", "document|spreadsheet|slide|deck|markdown|presentation|file format|notebook|note|writing|essay|memo")],
  ["design", rule("ui|ux|css|svg|3d", "design|typograph|colou?r|layout|visual|figma|mockup|brand|icon|image|diagram|chart|animation|model")],
  ["code", rule("git|api|sdk|cli|pr|mcp", "review|refactor|debug|lint|test|diff|commit|code|program|script|develop|implement|build|deploy|repo|compile|software|plugin|skill")],
  ["research", rule("seo|rag", "research|search|source|report|analy|data|summar|learn|knowledge|memory|paper|web ?search|investigat|fetch|extract|translat")],
  ["plan", rule("spec", "plan|brainstorm|workflow|process|task|checklist|schedule|project|goal|decision|strateg|organi[sz]|brief|meeting|calendar|email|automat")],
];

const normal = (text) => String(text || "").toLowerCase().replace(/[-_:/]/g, " ");
const hits = (re, text) => (text.match(re) || []).length;

/** The category whose words appear most in the name (counted twice) and the description; "other" when none. */
export function categoryOf(row) {
  const name = normal(row?.name);
  const description = normal(row?.description);
  let best = "other";
  let bestScore = 0;
  for (const [id, re] of RULES) {
    const score = hits(re, name) * 2 + hits(re, description);
    if (score > bestScore) {
      best = id;
      bestScore = score;
    }
  }
  return best;
}

/** Group market rows by category, applying pagination limits. */
export function groupMarketRows(rows, { pageSize = 8, limits = {} } = {}) {
  const groups = [];
  for (const [id, label] of CATEGORIES) {
    const catRows = rows.filter((r) => categoryOf(r) === id);
    if (catRows.length === 0) continue;
    const limit = limits[id] ?? pageSize;
    const sliced = catRows.slice(0, limit);
    groups.push({ id, label, count: catRows.length, rows: sliced, hidden: catRows.length - sliced.length });
  }
  return groups;
}

/** Build chip counts for a key across all market rows. */
export function chipCounts(rows, key) {
  const map = new Map();
  for (const row of rows) {
    let value;
    let label;
    if (key === "source") {
      value = row.source || "unknown";
      label = value;
    } else {
      value = categoryOf(row);
      const cat = CATEGORIES.find(([id]) => id === value);
      label = cat ? cat[1] : "Other";
    }
    const entry = map.get(value);
    if (entry) {
      entry.count++;
    } else {
      map.set(value, { value, label, count: 1 });
    }
  }
  return [...map.values()].sort((a, b) => a.label.localeCompare(b.label));
}
