/** Change only the "model:" line of the named positions, keeping YAML layout and comments. */
export function draftWithAgentModels(raw, agents, choices) {
  const text = String(raw || "");
  if (!text) return null;
  const rows = Array.isArray(agents) ? agents : [];
  const picks = (Array.isArray(choices) ? choices : []).map((item) => ({
    agent: String(item?.agent || ""),
    model: String(item?.model || "").trim(),
  }));
  const width = (n) => " ".repeat(n);
  const lines = text.split("\n");
  let changed = false;
  for (const pick of picks) {
    if (!pick.agent || !pick.model) continue;
    const current = rows.find((agent) => String(agent?.name) === pick.agent);
    if (!current || String(current.model) === pick.model) continue;
    const headerAt = lines.indexOf(width(2) + pick.agent + ":");
    if (headerAt < 0) continue;
    const quoted = /^[\w.:/@+-]+$/.test(pick.model) ? pick.model : JSON.stringify(pick.model);
    for (let index = headerAt + 1; index < lines.length; index += 1) {
      const line = lines[index];
      if (line.startsWith(width(2)) && line[2] !== " ") break;
      if (!line.startsWith(width(4) + "model:")) continue;
      lines[index] = width(4) + "model: " + quoted;
      changed = true;
      break;
    }
  }
  return changed ? lines.join("\n") : null;
}
