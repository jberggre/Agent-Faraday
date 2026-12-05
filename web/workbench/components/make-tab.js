/** Make tab — list of editable outputs with inline preview. */
export function renderMakeTab({ outputs = [], selectedId = "", previewHtml = "", revisions = [], filterKind = "" } = {}) {
  if (!outputs.length) {
    return `<div class="make-tab">
      <h2>Make</h2>
      <p>No outputs yet</p>
    </div>`;
  }

  const cards = outputs.map((o) => {
    const sel = o.id === selectedId ? ' class="selected"' : "";
    return `<div class="output-card"${sel} data-action="make-select" data-output-id="${esc(o.id)}">
      <h3>${esc(o.title)} <span>v${o.version}</span></h3>
    </div>`;
  }).join("\n");

  const textarea = selectedId ? `<textarea data-action="make-edit" data-output-id="${esc(selectedId)}"></textarea>` : "";
  const preview = previewHtml ? `<div class="preview">${esc(previewHtml)}</div>` : "";
  const revList = revisions.length
    ? `<ul class="revisions">${revisions.map((r) => `<li>v${r.version} — ${esc(String(r.saved_at))}</li>`).join("")}</ul>`
    : "";

  return `<div class="make-tab">
    <h2>Make</h2>
    <div class="output-list">${cards}</div>
    ${textarea}
    ${preview}
    ${revList}
    <button data-action="make-save">Save</button>
  </div>`;
}

/** Escape HTML special characters — works in browser and Node. */
export function esc(str) {
  return String(str)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}
