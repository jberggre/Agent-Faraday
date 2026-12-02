import { escapeAttr, escapeHtml } from "../ui.js";

const SAFE_URL_RE = /^https?:\/\/[^\s<>"'\u0000-\u001f\u007f]+$/i;
// Marks that reverse how text is shown can make an address read as something else; such an address is not a link.
const DIRECTION_RE = /[\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069]/;
const FENCE_OPEN_RE = /^ {0,3}(`{3,})([^`\n]*)$/;
const HEADING_RE = /^ {0,3}(#{1,4})\s+(.+?)(?:\s+#+)?\s*$/;
const HR_RE = /^ {0,3}(?:(?:-\s*){3,}|(?:\*\s*){3,}|(?:_\s*){3,})$/;
const QUOTE_RE = /^ {0,3}>\s?(.*)$/;
const UL_RE = /^( {0,3})[-*]\s+(.*)$/;
const OL_RE = /^( {0,3})\d+\.\s+(.*)$/;
const ALIGN_ATTRS = {
  none: "",
  left: ' style="text-align:left"',
  center: ' style="text-align:center"',
  right: ' style="text-align:right"',
};
const MAX_BLOCK_DEPTH = 8;

/**
 * Render a safe subset of Markdown for finished workbench responses.
 * Fenced code blocks, headings, lists, blockquotes, horizontal rules, GFM tables,
 * and inline formatting are emitted strictly from escaped text and allowlisted URLs.
 */
export function renderMarkdown(text) {
  const source = String(text ?? "")
    .replaceAll("\u0000", "\uFFFD")
    .replace(/\r\n?/g, "\n");
  if (!source.trim()) return "";
  return renderBlocks(source.split("\n"), 0);
}

function renderBlocks(lines, depth) {
  const out = [];
  let i = 0;

  while (i < lines.length) {
    const line = lines[i];

    if (/^\s*$/.test(line)) {
      i += 1;
      continue;
    }

    const fenceEnd = findClosingFence(lines, i);
    if (fenceEnd !== -1) {
      const open = FENCE_OPEN_RE.exec(line);
      const lang = open[2].trim();
      const code = lines.slice(i + 1, fenceEnd).join("\n");
      out.push(renderCodeBlock(code, lang));
      i = fenceEnd + 1;
      continue;
    }

    const heading = HEADING_RE.exec(line);
    if (heading) {
      const level = heading[1].length;
      const tag = `h${level + 1}`;
      out.push(`<${tag} class="fa-md-h${level}">${renderInline(heading[2])}</${tag}>`);
      i += 1;
      continue;
    }

    if (HR_RE.test(line)) {
      out.push("<hr>");
      i += 1;
      continue;
    }

    if (QUOTE_RE.test(line)) {
      const quoteLines = [];
      while (i < lines.length) {
        const q = QUOTE_RE.exec(lines[i]);
        if (!q) break;
        quoteLines.push(q[1]);
        i += 1;
      }
      const inner =
        depth < MAX_BLOCK_DEPTH
          ? renderBlocks(quoteLines, depth + 1)
          : `<p>${quoteLines.map((entry) => renderInline(entry)).join("<br>")}</p>`;
      out.push(`<blockquote>${inner}</blockquote>`);
      continue;
    }

    const table = parseTable(lines, i);
    if (table) {
      out.push(renderTable(table));
      i = table.nextIndex;
      continue;
    }

    const listMatch = matchListLine(line);
    if (listMatch) {
      const list = parseList(lines, i, listMatch.ordered, depth);
      out.push(list.html);
      i = list.nextIndex;
      continue;
    }

    const paraLines = [];
    while (i < lines.length) {
      const current = lines[i];
      if (/^\s*$/.test(current) || startsBlock(lines, i)) break;
      paraLines.push(current);
      i += 1;
    }
    if (paraLines.length) {
      out.push(`<p>${paraLines.map((entry) => renderInline(entry)).join("<br>")}</p>`);
    } else {
      out.push(`<p>${renderInline(lines[i])}</p>`);
      i += 1;
    }
  }

  return out.join("");
}

function findClosingFence(lines, startIndex) {
  const open = FENCE_OPEN_RE.exec(lines[startIndex]);
  if (!open) return -1;
  const closeRe = new RegExp(`^ {0,3}\`{${open[1].length},}\\s*$`);
  for (let j = startIndex + 1; j < lines.length; j += 1) {
    if (closeRe.test(lines[j])) return j;
  }
  return -1;
}

function renderCodeBlock(code, lang) {
  const language = lang ? ` data-language="${escapeAttr(lang)}"` : "";
  const langLabel = lang ? `<span class="fa-app-code-lang">${escapeHtml(lang)}</span>` : "";
  return (
    `<div class="fa-app-code"${language}>` +
    `<div class="fa-app-code-head">${langLabel}` +
    `<button type="button" class="fa-app-code-copy" data-action="copy-code">Copy</button></div>` +
    `<pre><code>${escapeHtml(code)}</code></pre></div>`
  );
}

function startsBlock(lines, index) {
  const line = lines[index];
  if (findClosingFence(lines, index) !== -1) return true;
  if (HEADING_RE.test(line)) return true;
  if (HR_RE.test(line)) return true;
  if (QUOTE_RE.test(line)) return true;
  if (matchListLine(line)) return true;
  if (isTableStart(lines, index)) return true;
  return false;
}

function matchListLine(line) {
  const ul = UL_RE.exec(line);
  if (ul) return { ordered: false, indent: ul[1].length, text: ul[2] };
  const ol = OL_RE.exec(line);
  if (ol) return { ordered: true, indent: ol[1].length, text: ol[2] };
  return null;
}

function parseList(lines, startIndex, ordered, depth) {
  const items = [];
  let i = startIndex;

  while (i < lines.length) {
    const match = matchListLine(lines[i]);
    if (!match || match.ordered !== ordered) break;

    const firstLine = match.text;
    const subLines = [];
    i += 1;

    while (i < lines.length) {
      const current = lines[i];
      if (/^\s*$/.test(current)) break;
      if (/^(?: {2,}|\t)/.test(current) && findClosingFence(lines, i) === -1) {
        subLines.push(current.replace(/^(?: {2,4}|\t)/, ""));
        i += 1;
        continue;
      }
      break;
    }

    if (subLines.length && depth < MAX_BLOCK_DEPTH && startsNestedBlock(subLines)) {
      items.push(`<li>${renderInline(firstLine)}${renderBlocks(subLines, depth + 1)}</li>`);
    } else if (subLines.length) {
      const allLines = [firstLine, ...subLines].map((entry) => renderInline(entry));
      items.push(`<li>${allLines.join("<br>")}</li>`);
    } else {
      items.push(`<li>${renderInline(firstLine)}</li>`);
    }

    let lookahead = i;
    while (lookahead < lines.length && /^\s*$/.test(lines[lookahead])) {
      lookahead += 1;
    }
    const nextMatch = lookahead < lines.length ? matchListLine(lines[lookahead]) : null;
    if (lookahead > i) {
      if (nextMatch && nextMatch.ordered === ordered) {
        i = lookahead;
      } else {
        break;
      }
    }
  }

  const tag = ordered ? "ol" : "ul";
  return { html: `<${tag}>${items.join("")}</${tag}>`, nextIndex: i };
}

function startsNestedBlock(lines) {
  return lines.some((line) => Boolean(matchListLine(line)));
}

function isTableStart(lines, index) {
  if (index + 1 >= lines.length) return false;
  const header = splitTableCells(lines[index]);
  if (!header) return false;
  return parseTableAlignments(lines[index + 1], header.length) !== null;
}

function parseTable(lines, startIndex) {
  if (startIndex + 1 >= lines.length) return null;
  const header = splitTableCells(lines[startIndex]);
  if (!header) return null;
  const alignments = parseTableAlignments(lines[startIndex + 1], header.length);
  if (!alignments) return null;

  const rows = [];
  let i = startIndex + 2;
  while (i < lines.length) {
    const line = lines[i];
    if (/^\s*$/.test(line)) break;
    if (
      findClosingFence(lines, i) !== -1 ||
      HEADING_RE.test(line) ||
      HR_RE.test(line) ||
      QUOTE_RE.test(line) ||
      matchListLine(line)
    ) {
      break;
    }
    const cells = splitTableCells(line);
    if (!cells) break;
    rows.push(cells);
    i += 1;
  }

  return { header, alignments, rows, nextIndex: i };
}

function splitTableCells(line) {
  if (!hasUnescapedPipe(line)) return null;
  let trimmed = line.trim();
  if (trimmed.startsWith("|")) trimmed = trimmed.slice(1);
  if (trimmed.endsWith("|") && !isEscaped(trimmed, trimmed.length - 1)) {
    trimmed = trimmed.slice(0, -1);
  }

  const cells = [];
  let current = "";
  let inCode = false;

  for (let i = 0; i < trimmed.length; i += 1) {
    const ch = trimmed[i];
    if (ch === "\\" && i + 1 < trimmed.length && trimmed[i + 1] === "|") {
      current += "|";
      i += 1;
      continue;
    }
    if (ch === "`") {
      inCode = !inCode;
      current += ch;
      continue;
    }
    if (ch === "|" && !inCode) {
      cells.push(current.trim());
      current = "";
      continue;
    }
    current += ch;
  }
  cells.push(current.trim());
  return cells.length ? cells : null;
}

function hasUnescapedPipe(line) {
  for (let i = 0; i < line.length; i += 1) {
    if (line[i] === "|" && !isEscaped(line, i)) return true;
  }
  return false;
}

function isEscaped(text, index) {
  let slashes = 0;
  for (let i = index - 1; i >= 0 && text[i] === "\\"; i -= 1) {
    slashes += 1;
  }
  return slashes % 2 === 1;
}

function parseTableAlignments(line, columnCount) {
  const cells = splitTableCells(line);
  if (!cells || cells.length !== columnCount) return null;
  const alignments = [];
  for (const cell of cells) {
    if (!/^:?-{1,}:?$/.test(cell)) return null;
    const left = cell.startsWith(":");
    const right = cell.endsWith(":");
    if (left && right) alignments.push("center");
    else if (left) alignments.push("left");
    else if (right) alignments.push("right");
    else alignments.push("none");
  }
  return alignments;
}

function renderTable(table) {
  const headCells = table.header
    .map((cell, idx) => `<th${ALIGN_ATTRS[table.alignments[idx]]}>${renderInline(cell)}</th>`)
    .join("");
  const bodyRows = table.rows
    .map((row) => {
      const cols = table.header
        .map((_, idx) => `<td${ALIGN_ATTRS[table.alignments[idx]]}>${renderInline(row[idx] ?? "")}</td>`)
        .join("");
      return `<tr>${cols}</tr>`;
    })
    .join("");
  return (
    `<div class="fa-md-table-wrap"><table>` +
    `<thead><tr>${headCells}</tr></thead>` +
    `<tbody>${bodyRows}</tbody>` +
    `</table></div>`
  );
}

function renderInline(raw) {
  const codeTokens = [];
  const linkTokens = [];

  const withCodeTokens = String(raw ?? "").replace(/(?<!`)`([^`\n]+)`(?!`)/g, (_, code) => {
    const idx = codeTokens.length;
    codeTokens.push(`<code>${escapeHtml(code)}</code>`);
    return `\u0000C${idx}\u0000`;
  });

  const withLinkTokens = withCodeTokens.replace(
    /\[([^\]\n]+)\]\(((?:[^\s()\n]+|\([^\s()\n]*\))+)\)/g,
    (full, label, url) => {
      if (!SAFE_URL_RE.test(url) || DIRECTION_RE.test(url)) return full;
      const idx = linkTokens.length;
      // The words of a link come from the model, which may repeat a hostile page: the site it goes to is shown too.
      let host = "";
      try {
        host = new URL(url).host;
      } catch {
        return full;
      }
      linkTokens.push(
        `<a href="${escapeAttr(url)}" target="_blank" rel="noopener noreferrer">${formatEscapedInline(label)}</a>` +
          ` <span class="fa-md-link-host">(${escapeHtml(host)})</span>`,
      );
      return `\u0000L${idx}\u0000`;
    },
  );

  const formatted = formatEscapedInline(withLinkTokens);
  return formatted
    .replace(/\u0000L(\d+)\u0000/g, (_, idx) => linkTokens[Number(idx)])
    .replace(/\u0000C(\d+)\u0000/g, (_, idx) => codeTokens[Number(idx)]);
}

function formatEscapedInline(text) {
  return escapeHtml(text)
    .replace(/\*\*(?!\s)((?:[^*\n]|\*(?!\*))+?)(?<!\s)\*\*/g, "<strong>$1</strong>")
    .replace(/(?<![A-Za-z0-9_*])\*(?!\s|\*)([^*\n]+?)(?<!\s|\*)\*(?![A-Za-z0-9_*])/g, "<em>$1</em>")
    .replace(/(?<!~)~~(?!\s)((?:[^~\n]|~(?!~))+?)(?<!\s)~~(?!~)/g, "<del>$1</del>");
}
