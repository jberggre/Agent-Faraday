import { escapeHtml } from "../ui.js";

/**
 * A small, safe markdown subset for finished answers: fenced code blocks, `inline code` and **bold**.
 * Everything is escaped first and only these patterns are turned into tags, so a model's reply can
 * never inject markup, links or attributes. Anything else stays as the plain text it was.
 */
export function renderMarkdown(text) {
  const source = String(text ?? "");
  const parts = [];
  const fence = /```([A-Za-z0-9_+-]*)\n([\s\S]*?)```/g;
  let last = 0;
  for (let match = fence.exec(source); match; match = fence.exec(source)) {
    parts.push(inline(source.slice(last, match.index)));
    const code = match[2].replace(/\n$/, "");
    const language = match[1] ? ` data-language="${escapeHtml(match[1])}"` : "";
    parts.push(
      `<div class="fa-app-code"${language}><button type="button" class="fa-app-code-copy" data-action="copy-code">Copy</button>` +
        `<pre><code>${escapeHtml(code)}</code></pre></div>`,
    );
    last = match.index + match[0].length;
  }
  parts.push(inline(source.slice(last)));
  return parts.join("");
}

function inline(text) {
  return escapeHtml(text)
    .replace(/`([^`\n]+)`/g, "<code>$1</code>")
    .replace(/\*\*([^*\n]+)\*\*/g, "<strong>$1</strong>");
}
