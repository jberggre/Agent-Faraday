import { escapeHtml, statusBadge, truncate } from "../ui.js";

export function renderToolCard(event) {
  const data = event?.data || {};
  const result = data.result || {};
  const ok = result.ok === true;
  const output = result.output || result.error || "";
  return `<article class="fw-tool-card${ok ? " is-ok" : " is-bad"}">
    <header><span class="fw-tool-name">${escapeHtml(data.tool || "tool")}</span>${statusBadge(ok ? "ok" : "error")}<span class="fw-tool-target">${escapeHtml(data.target || data.kind || "")}</span></header>
    ${data.arguments && Object.keys(data.arguments).length ? `<pre class="fw-code fw-code--args">${escapeHtml(truncate(JSON.stringify(data.arguments, null, 2), 1200))}</pre>` : ""}
    ${output ? `<pre class="fw-code fw-code--out">${escapeHtml(truncate(output, 3000))}</pre>` : ""}
  </article>`;
}

export function renderToolEvents(events = []) {
  return events.filter((event) => event.kind === "run.tool").map(renderToolCard).join("");
}
