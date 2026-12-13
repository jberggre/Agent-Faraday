/**
 * Built-in Click & Drag + Prompt Site Studio modal for editing built/deployed websites.
 * Uses sandboxed iframe (`allow-scripts` only) + validated postMessage bridge and
 * strips all transient design markup before persisting HTML back to disk.
 */

import { escapeAttr, escapeHtml, icon } from "../ui.js";

export const STUDIO_BLOCKS = Object.freeze([
  {
    id: "hero",
    label: "Hero Banner",
    desc: "Title, subtitle & primary CTA",
    html: `<section data-fa-block="true" style="padding:48px 24px;margin:20px auto;max-width:960px;border-radius:16px;background:#0b132b;color:#f1f7ff;text-align:center;">
  <h1 style="font-size:36px;margin:0 0 12px;">Crafted for Your Visitors</h1>
  <p style="font-size:17px;color:#a9bdd8;max-width:620px;margin:0 auto 20px;">Highlight what makes this site special with clear copy and a focused call to action.</p>
  <a href="#contact" style="display:inline-block;padding:12px 24px;border-radius:10px;background:#63e6ff;color:#070b16;font-weight:700;text-decoration:none;">Get Started</a>
</section>`,
  },
  {
    id: "features",
    label: "Feature Grid",
    desc: "Three clean highlight cards",
    html: `<section data-fa-block="true" style="padding:32px 24px;margin:16px auto;max-width:960px;display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:16px;">
  <article style="padding:20px;border-radius:12px;background:#101b35;border:1px solid #24405f;color:#f1f7ff;">
    <h3 style="margin:0 0 8px;color:#63e6ff;">Fast Turnaround</h3>
    <p style="margin:0;color:#a9bdd8;">Clear scheduling and live production updates built in.</p>
  </article>
  <article style="padding:20px;border-radius:12px;background:#101b35;border:1px solid #24405f;color:#f1f7ff;">
    <h3 style="margin:0 0 8px;color:#ffb066;">Custom Quality</h3>
    <p style="margin:0;color:#a9bdd8;">Precision results tailored for every order and project.</p>
  </article>
  <article style="padding:20px;border-radius:12px;background:#101b35;border:1px solid #24405f;color:#f1f7ff;">
    <h3 style="margin:0 0 8px;color:#86f0c6;">Direct Support</h3>
    <p style="margin:0;color:#a9bdd8;">Reach us directly for custom quotes or quick revisions.</p>
  </article>
</section>`,
  },
  {
    id: "text",
    label: "Text Section",
    desc: "Heading + story paragraph",
    html: `<section data-fa-block="true" style="padding:28px 24px;margin:16px auto;max-width:960px;border-radius:12px;background:#0f172a;color:#f1f7ff;">
  <h2 style="margin:0 0 10px;font-size:26px;">Section Title</h2>
  <p style="margin:0;line-height:1.65;color:#cbd5e1;">Double-click any text on the canvas or edit properties on the right to customize this copy right away.</p>
</section>`,
  },
  {
    id: "cta",
    label: "CTA Banner",
    desc: "Bold callout strip & button",
    html: `<section data-fa-block="true" style="padding:28px 24px;margin:20px auto;max-width:960px;border-radius:14px;background:#193a50;color:#f1f7ff;display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:16px;">
  <div>
    <h3 style="margin:0 0 4px;font-size:22px;">Ready to launch an update?</h3>
    <p style="margin:0;color:#b8f2ff;">Customize this callout banner and button in seconds.</p>
  </div>
  <a href="#action" style="padding:11px 22px;border-radius:9px;background:#ff7a1a;color:#070b16;font-weight:700;text-decoration:none;">Take Action</a>
</section>`,
  },
  {
    id: "contact",
    label: "Inquiry & Order Box",
    desc: "Highlighted contact details",
    html: `<section data-fa-block="true" style="padding:28px 24px;margin:16px auto;max-width:960px;border-radius:12px;border:1px solid #24405f;background:#0b132b;color:#f1f7ff;">
  <h2 style="margin:0 0 8px;">Custom Requests & Inquiries</h2>
  <p style="margin:0 0 14px;color:#a9bdd8;">Tell us what you need built or shipped and we will follow up fast.</p>
  <a href="mailto:hello@example.com" style="display:inline-block;padding:10px 18px;border-radius:8px;background:#3b9eff;color:#ffffff;font-weight:600;text-decoration:none;">Send Inquiry</a>
</section>`,
  },
  {
    id: "divider",
    label: "Divider",
    desc: "Clean visual separator",
    html: `<section data-fa-block="true" style="padding:12px 24px;margin:8px auto;max-width:960px;"><hr style="border:0;border-top:1px solid #24405f;margin:0;"></section>`,
  },
]);

function safeUrl(value) {
  const text = String(value || "").trim();
  return /^https?:\/\/[^\s"'<>]+$/i.test(text) ? text : "";
}

/**
 * Strip temporary design-canvas scripts, inline style tags, and helper attributes
 * so saved site HTML stays clean production markup.
 */
export function stripDesignerHtml(rawHtml) {
  let text = String(rawHtml || "");
  text = text
    .replace(/<style\b[^>]*\bid=["']__fa_designer_(?:style|css)__["'][^>]*>[\s\S]*?<\/style>/gi, "")
    .replace(/<script\b[^>]*\bid=["']__fa_designer_bridge__["'][^>]*>[\s\S]*?<\/script>/gi, "")
    .replace(/<([a-zA-Z][\w:-]*)(\s+(?:[^>"']|"[^"]*"|'[^']*')*)>/g, (tag, name, attrs) => {
      let next = attrs;
      if (/\sdata-fa-designer-drag\b/i.test(next)) {
        next = next
          .replace(/\s+data-fa-designer-drag(?:=["'][^"']*["'])?/gi, "")
          .replace(/\s+draggable=["']true["']/gi, "");
      }
      if (/\sdata-fa-designer-edit\b/i.test(next)) {
        next = next
          .replace(/\s+data-fa-designer-edit(?:=["'][^"']*["'])?/gi, "")
          .replace(/\s+contenteditable=["'](?:true|plaintext-only)["']/gi, "");
      }
      return `<${name}${next}>`;
    })
    .replace(/\s+data-fa-bid=["'][^"']*["']/gi, "")
    .replace(/\s+class=(["'])([^"']*)\1/gi, (full, quote, cls) => {
      const cleaned = cls
        .split(/\s+/)
        .filter((token) => token && !token.startsWith("__fa_studio_"))
        .join(" ");
      return cleaned ? ` class=${quote}${cleaned}${quote}` : "";
    });
  return text.trim() + "\n";
}

const DESIGNER_CSS = `<style id="__fa_designer_style__">
  [data-fa-bid] { transition: outline-color 0.12s ease; cursor: pointer; }
  .__fa_studio_hover__ { outline: 1px dashed #63e6ff !important; outline-offset: 2px; }
  .__fa_studio_selected__ { outline: 2px solid #ff9233 !important; outline-offset: 2px; }
  .__fa_studio_drop_above__ { box-shadow: inset 0 4px 0 #63e6ff !important; }
  .__fa_studio_drop_below__ { box-shadow: inset 0 -4px 0 #63e6ff !important; }
  [draggable="true"][data-fa-block], section[data-fa-bid], article[data-fa-bid], header[data-fa-bid], footer[data-fa-bid] { cursor: grab; }
</style>`;

const DESIGNER_BRIDGE_SCRIPT = `<script id="__fa_designer_bridge__">
(function () {
  var NEXT_ID = 1;
  var SELECTED_BID = "";
  var DRAG_BID = "";
  var BLOCK_TAGS = new Set(["SECTION", "ARTICLE", "HEADER", "FOOTER", "NAV", "MAIN"]);
  var EDIT_SELECTOR = "h1,h2,h3,h4,h5,h6,p,a,button,span,strong,em,small,label,td,th,section,article,header,footer,nav,main > div,body > div,li,img,hr";

  function ensureIds() {
    var nodes = document.body ? document.body.querySelectorAll(EDIT_SELECTOR) : [];
    nodes.forEach(function (el) {
      if (el.id && el.id.indexOf("__fa_designer_") === 0) return;
      if (!el.getAttribute("data-fa-bid")) {
        el.setAttribute("data-fa-bid", "b" + (NEXT_ID++));
      }
      if (isBlockNode(el)) {
        if (!el.hasAttribute("draggable")) {
          el.setAttribute("draggable", "true");
          el.setAttribute("data-fa-designer-drag", "1");
        }
      }
    });
  }

  function isBlockNode(el) {
    if (!el || el.nodeType !== 1) return false;
    if (el.getAttribute("data-fa-block") === "true") return true;
    if (BLOCK_TAGS.has(el.tagName)) return true;
    var parentTag = el.parentElement ? el.parentElement.tagName : "";
    return (parentTag === "BODY" || parentTag === "MAIN") && el.tagName === "DIV";
  }

  function findBlock(el) {
    var cur = el;
    while (cur && cur !== document.body) {
      if (isBlockNode(cur)) return cur;
      cur = cur.parentElement;
    }
    return el && el !== document.body ? el : null;
  }

  function clearClasses(cls) {
    document.querySelectorAll("." + cls).forEach(function (node) { node.classList.remove(cls); });
  }

  function rgbToHex(val) {
    var m = /^rgba?\((\d+),\s*(\d+),\s*(\d+)/i.exec(String(val || ""));
    if (!m) return "";
    return "#" + [m[1], m[2], m[3]].map(function (n) {
      var h = Number(n).toString(16);
      return h.length < 2 ? "0" + h : h;
    }).join("");
  }

  function reportSelection(el) {
    if (!el) return;
    SELECTED_BID = el.getAttribute("data-fa-bid") || "";
    clearClasses("__fa_studio_selected__");
    el.classList.add("__fa_studio_selected__");
    var block = findBlock(el);
    var cs = window.getComputedStyle(el);
    window.parent.postMessage({
      type: "fa-studio-select",
      bid: SELECTED_BID,
      blockBid: block ? (block.getAttribute("data-fa-bid") || "") : "",
      tag: el.tagName.toLowerCase(),
      text: el.tagName === "IMG" ? (el.getAttribute("alt") || "") : (el.innerText || el.textContent || ""),
      href: el.getAttribute("href") || "",
      src: el.getAttribute("src") || "",
      isBlock: Boolean(block),
      canMoveUp: Boolean(block && block.previousElementSibling && !block.previousElementSibling.id.startsWith("__fa_")),
      canMoveDown: Boolean(block && block.nextElementSibling && block.nextElementSibling.id !== "__fa_designer_bridge__"),
      styles: {
        color: rgbToHex(cs.color),
        backgroundColor: cs.backgroundColor === "rgba(0, 0, 0, 0)" ? "" : rgbToHex(cs.backgroundColor),
        fontSize: parseInt(cs.fontSize, 10) || 16,
        textAlign: cs.textAlign || "left",
        padding: parseInt(cs.paddingTop, 10) || 0
      }
    }, "*");
  }

  function exportCleanDoc() {
    var clone = document.documentElement.cloneNode(true);
    ["__fa_designer_style__", "__fa_designer_css__", "__fa_designer_bridge__"].forEach(function (id) {
      var n = clone.querySelector("#" + id);
      if (n && n.parentNode) n.parentNode.removeChild(n);
    });
    clone.querySelectorAll("[data-fa-bid],[data-fa-designer-drag],[data-fa-designer-edit],.__fa_studio_hover__,.__fa_studio_selected__,.__fa_studio_drop_above__,.__fa_studio_drop_below__").forEach(function (n) {
      n.removeAttribute("data-fa-bid");
      if (n.hasAttribute("data-fa-designer-drag")) {
        n.removeAttribute("draggable");
        n.removeAttribute("data-fa-designer-drag");
      }
      if (n.hasAttribute("data-fa-designer-edit")) {
        n.removeAttribute("contenteditable");
        n.removeAttribute("data-fa-designer-edit");
      }
      n.classList.remove("__fa_studio_hover__", "__fa_studio_selected__", "__fa_studio_drop_above__", "__fa_studio_drop_below__");
      if (n.classList && n.classList.length === 0) n.removeAttribute("class");
    });
    window.parent.postMessage({ type: "fa-studio-sync", html: "<!DOCTYPE html>\\n" + clone.outerHTML }, "*");
  }

  function findByBid(bid) {
    return bid ? document.querySelector('[data-fa-bid="' + CSS.escape(bid) + '"]') : null;
  }

  document.addEventListener("mouseover", function (e) {
    var el = e.target && e.target.closest ? e.target.closest("[data-fa-bid]") : null;
    clearClasses("__fa_studio_hover__");
    if (el && el.getAttribute("data-fa-bid") !== SELECTED_BID) el.classList.add("__fa_studio_hover__");
  });

  document.addEventListener("click", function (e) {
    var el = e.target && e.target.closest ? e.target.closest("[data-fa-bid]") : null;
    if (!el) return;
    if (e.target && e.target.closest("a")) e.preventDefault();
    reportSelection(el);
  }, true);

  document.addEventListener("dblclick", function (e) {
    var el = e.target && e.target.closest ? e.target.closest("h1,h2,h3,h4,h5,h6,p,a,button,li") : null;
    if (!el) return;
    if (!el.hasAttribute("contenteditable")) {
      el.setAttribute("contenteditable", "true");
      el.setAttribute("data-fa-designer-edit", "1");
    }
    el.focus();
    el.addEventListener("blur", function onBlur() {
      if (el.getAttribute("data-fa-designer-edit") === "1") {
        el.removeAttribute("contenteditable");
        el.removeAttribute("data-fa-designer-edit");
      }
      el.removeEventListener("blur", onBlur);
      reportSelection(el);
      exportCleanDoc();
    });
  });

  document.addEventListener("dragstart", function (e) {
    var block = findBlock(e.target);
    if (!block) return;
    DRAG_BID = block.getAttribute("data-fa-bid") || "";
    if (e.dataTransfer) {
      e.dataTransfer.effectAllowed = "move";
      e.dataTransfer.setData("text/plain", DRAG_BID);
    }
  });

  document.addEventListener("dragover", function (e) {
    e.preventDefault();
    clearClasses("__fa_studio_drop_above__");
    clearClasses("__fa_studio_drop_below__");
    var block = findBlock(e.target);
    if (!block) return;
    var rect = block.getBoundingClientRect();
    var above = e.clientY < rect.top + rect.height / 2;
    block.classList.add(above ? "__fa_studio_drop_above__" : "__fa_studio_drop_below__");
  });

  document.addEventListener("drop", function (e) {
    e.preventDefault();
    clearClasses("__fa_studio_drop_above__");
    clearClasses("__fa_studio_drop_below__");
    var targetBlock = findBlock(e.target);
    var tplHtml = e.dataTransfer ? e.dataTransfer.getData("application/x-faraday-block-html") : "";
    if (tplHtml && document.body) {
      var wrap = document.createElement("div");
      wrap.innerHTML = tplHtml;
      var newNode = wrap.firstElementChild;
      if (newNode) {
        if (targetBlock && targetBlock.parentNode) {
          var rect = targetBlock.getBoundingClientRect();
          var before = e.clientY < rect.top + rect.height / 2;
          targetBlock.parentNode.insertBefore(newNode, before ? targetBlock : targetBlock.nextSibling);
        } else {
          document.body.appendChild(newNode);
        }
        ensureIds();
        reportSelection(newNode);
        exportCleanDoc();
      }
      return;
    }
    var dragged = findByBid(DRAG_BID);
    DRAG_BID = "";
    if (dragged && targetBlock && dragged !== targetBlock && !dragged.contains(targetBlock) && targetBlock.parentNode) {
      var r = targetBlock.getBoundingClientRect();
      var above = e.clientY < r.top + r.height / 2;
      targetBlock.parentNode.insertBefore(dragged, above ? targetBlock : targetBlock.nextSibling);
      reportSelection(dragged);
      exportCleanDoc();
    }
  });

  window.addEventListener("message", function (e) {
    var msg = e.data || {};
    if (!msg || msg.type !== "fa-studio-command") return;
    ensureIds();
    var el = findByBid(msg.bid || SELECTED_BID);
    var block = findByBid(msg.blockBid) || findBlock(el);
    if (msg.action === "insert-block" && msg.html && document.body) {
      var holder = document.createElement("div");
      holder.innerHTML = msg.html;
      var inserted = holder.firstElementChild;
      if (inserted) {
        var container = document.querySelector("main") || document.body;
        if (block && block.parentNode && container.contains(block)) {
          block.parentNode.insertBefore(inserted, block.nextSibling);
        } else {
          container.appendChild(inserted);
        }
        ensureIds();
        reportSelection(inserted);
        exportCleanDoc();
      }
      return;
    }
    if (msg.action === "patch" && el) {
      if (typeof msg.text === "string" && el.tagName !== "IMG") {
        if (el.children.length === 0) el.textContent = msg.text;
        else el.innerText = msg.text;
      }
      if (typeof msg.href === "string" && el.tagName === "A") {
        el.setAttribute("href", msg.href);
      }
      if (msg.styles && typeof msg.styles === "object") {
        if (msg.styles.color) el.style.color = msg.styles.color;
        if (typeof msg.styles.backgroundColor === "string") el.style.backgroundColor = msg.styles.backgroundColor;
        if (msg.styles.fontSize) el.style.fontSize = String(msg.styles.fontSize) + "px";
        if (msg.styles.textAlign) el.style.textAlign = msg.styles.textAlign;
        if (msg.styles.padding !== undefined && msg.styles.padding !== "") el.style.padding = String(msg.styles.padding) + "px";
      }
      reportSelection(el);
      exportCleanDoc();
      return;
    }
    if (msg.action === "move-up" && block && block.previousElementSibling && block.parentNode) {
      block.parentNode.insertBefore(block, block.previousElementSibling);
      reportSelection(block);
      exportCleanDoc();
      return;
    }
    if (msg.action === "move-down" && block && block.nextElementSibling && block.nextElementSibling.id !== "__fa_designer_bridge__" && block.parentNode) {
      block.parentNode.insertBefore(block.nextElementSibling, block);
      reportSelection(block);
      exportCleanDoc();
      return;
    }
    if (msg.action === "duplicate" && block && block.parentNode) {
      var copy = block.cloneNode(true);
      copy.removeAttribute("data-fa-bid");
      copy.querySelectorAll("[data-fa-bid]").forEach(function (n) { n.removeAttribute("data-fa-bid"); });
      block.parentNode.insertBefore(copy, block.nextSibling);
      ensureIds();
      reportSelection(copy);
      exportCleanDoc();
      return;
    }
    if (msg.action === "delete" && block && block.parentNode) {
      block.parentNode.removeChild(block);
      SELECTED_BID = "";
      window.parent.postMessage({ type: "fa-studio-clear-select" }, "*");
      exportCleanDoc();
    }
  });

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", ensureIds);
  } else {
    ensureIds();
  }
})();
</script>`;

/** Wrap site HTML + optional local/inlined stylesheets with interactive click-and-drag instrumentation. */
export function buildDesignerSrcdoc(html, css = "", inlinedCss = "") {
  const clean = stripDesignerHtml(html || "<!DOCTYPE html><html><head></head><body><main></main></body></html>");
  const combinedCss = [String(inlinedCss || "").trim(), String(css || "").trim()]
    .filter(Boolean)
    .join("\n")
    .replace(/<\/style/gi, "<\\/style");
  const cssBlock = combinedCss ? `<style id="__fa_designer_css__">\n${combinedCss}\n</style>` : "";
  const headInject = `${cssBlock}\n${DESIGNER_CSS}`;
  let out = clean;
  if (/<\/head>/i.test(out)) {
    out = out.replace(/<\/head>/i, `${headInject}\n</head>`);
  } else {
    out = `${headInject}\n${out}`;
  }
  if (/<\/body>/i.test(out)) {
    out = out.replace(/<\/body>/i, `${DESIGNER_BRIDGE_SCRIPT}\n</body>`);
  } else {
    out = `${out}\n${DESIGNER_BRIDGE_SCRIPT}`;
  }
  return out;
}

export function renderSiteStudioModal(studio = null) {
  if (!studio) return "";
  const site = studio.site || {};
  const serve = site.serve || {};
  const repo = site.repo || {};
  const github = safeUrl(repo.github_url);
  const liveHref = safeUrl(serve.public_url) || safeUrl(serve.local_url);
  const mode = studio.mode === "code" ? "code" : "design";
  const viewport = ["desktop", "tablet", "mobile"].includes(studio.viewport) ? studio.viewport : "desktop";
  const selected = studio.selected || null;
  const styles = selected?.styles || {};
  const srcdoc = studio.found ? buildDesignerSrcdoc(studio.html, studio.css, studio.inlinedCss || "") : "";

  const stage = studio.stage || null;
  const review = stage?.review || null;
  const stageBar = !stage
    ? ""
    : !stage.active
      ? `<div class="fa-studio-stage">
          <p class="fa-dash-quiet">Edits change the live folder directly. Start a staging branch to try changes first; the live site is not changed until you merge.</p>
          <button type="button" class="fa-app-secondary" data-action="studio-stage-start"${stage.busy ? " disabled" : ""}>Start a staging branch</button>
          ${stage.error ? `<p class="fa-dash-error" role="alert">${escapeHtml(stage.error)}</p>` : ""}
        </div>`
      : `<div class="fa-studio-stage is-active">
          <p><strong>Staging</strong> <code>${escapeHtml(stage.branch || "")}</code>. Saves and prompts go to this branch; the live site is not changed.</p>
          <div class="fa-studio-stage-actions">
            <button type="button" class="fa-app-secondary" data-action="studio-stage-review"${stage.busy ? " disabled" : ""}>Review and merge</button>
            <button type="button" class="fa-dash-btn" data-action="studio-stage-discard"${stage.busy ? " disabled" : ""}>Discard branch</button>
          </div>
          ${stage.error ? `<p class="fa-dash-error" role="alert">${escapeHtml(stage.error)}</p>` : ""}
          ${review ? `<div class="fa-studio-review">
            <p>${(review.files || []).length ? `Changed: ${(review.files || []).map((f) => escapeHtml(f)).join(", ")}` : "No file differs from the live site yet."}</p>
            <pre class="fa-studio-diff" aria-label="Diff">${escapeHtml(review.diff || "")}</pre>
            ${(review.files || []).length ? `<p class="fa-dash-quiet">Merging updates the live folder only. Nothing is pushed to any remote.</p>
            <button type="button" class="fa-app-primary" data-action="studio-stage-merge"${stage.busy ? " disabled" : ""}>Merge into live</button>` : ""}
          </div>` : ""}
        </div>`;

  const toolbox = STUDIO_BLOCKS.map((blk) =>
    `<button type="button" class="fa-studio-block-btn" draggable="true" data-action="studio-insert-block" data-block-id="${escapeAttr(blk.id)}" data-drag-block="${escapeAttr(blk.id)}">
      <strong>${escapeHtml(blk.label)}</strong>
      <small>${escapeHtml(blk.desc)}</small>
    </button>`,
  ).join("");

  const inspectorHtml = selected
    ? `<div class="fa-studio-inspector-fields">
        <div class="fa-studio-sel-head">
          <span class="fa-studio-tag">&lt;${escapeHtml(selected.tag)}&gt;</span>
          <div class="fa-studio-block-actions">
            <button type="button" class="fa-app-secondary" data-action="studio-block-action" data-studio-op="move-up" ${selected.canMoveUp ? "" : "disabled"} title="Move section up">Up</button>
            <button type="button" class="fa-app-secondary" data-action="studio-block-action" data-studio-op="move-down" ${selected.canMoveDown ? "" : "disabled"} title="Move section down">Down</button>
            <button type="button" class="fa-app-secondary" data-action="studio-block-action" data-studio-op="duplicate" title="Duplicate block">Copy</button>
            <button type="button" class="fa-app-secondary" data-action="studio-block-action" data-studio-op="delete" title="Delete block">Delete</button>
          </div>
        </div>
        <label class="fa-studio-field">
          <span>Text</span>
          <textarea id="fa-studio-prop-text" class="fa-studio-input" rows="2">${escapeHtml(selected.text || "")}</textarea>
        </label>
        ${selected.tag === "a" ? `<label class="fa-studio-field">
          <span>Link URL</span>
          <input id="fa-studio-prop-href" type="text" class="fa-studio-input" value="${escapeAttr(selected.href || "")}">
        </label>` : ""}
        <div class="fa-studio-grid-2">
          <label class="fa-studio-field">
            <span>Text colour</span>
            <input id="fa-studio-prop-color" type="color" class="fa-studio-color" value="${escapeAttr(styles.color || "#f1f7ff")}">
          </label>
          <label class="fa-studio-field">
            <span>Fill colour</span>
            <input id="fa-studio-prop-bg" type="color" class="fa-studio-color" value="${escapeAttr(styles.backgroundColor || "#0b132b")}">
          </label>
          <label class="fa-studio-field">
            <span>Font size (px)</span>
            <input id="fa-studio-prop-size" type="number" min="10" max="96" class="fa-studio-input" value="${escapeAttr(String(styles.fontSize || 16))}">
          </label>
          <label class="fa-studio-field">
            <span>Padding (px)</span>
            <input id="fa-studio-prop-pad" type="number" min="0" max="160" class="fa-studio-input" value="${escapeAttr(String(styles.padding ?? 0))}">
          </label>
        </div>
        <div class="fa-studio-align-row" role="group" aria-label="Text alignment">
          ${["left", "center", "right"].map((al) =>
            `<button type="button" class="fa-viewport-btn${styles.textAlign === al ? " is-active" : ""}" data-action="studio-align" data-align="${al}">${al}</button>`,
          ).join("")}
        </div>
        <button type="button" class="fa-app-primary" data-action="studio-apply-props">Apply Style & Text</button>
      </div>`
    : `<p class="fa-dash-quiet">Click any text, button, or section in the canvas to edit its wording, colours, spacing, or order — or drag sections directly on the page.</p>`;

  const promptPanel = `<div class="fa-studio-prompt-box">
    <h3>Modify with Prompt</h3>
    <p class="fa-dash-quiet">Ask Faraday to update copy, layout, styling, or add features directly in this folder.</p>
    <textarea id="fa-studio-prompt" class="fa-studio-input" rows="3" placeholder="e.g. Make the hero header cobalt blue with a seasonal promo section and contact form...">${escapeHtml(studio.prompt || "")}</textarea>
    <div class="fa-studio-chips">
      <button type="button" class="fa-studio-chip" data-action="studio-prompt-chip" data-prompt="Refine typography, spacing, and add a crisp hero call-to-action button.">Polish hero CTA</button>
      <button type="button" class="fa-studio-chip" data-action="studio-prompt-chip" data-prompt="Add a clean responsive FAQ and contact inquiry section matching the site palette.">Add FAQ & Contact</button>
    </div>
    <button type="button" class="fa-app-primary" data-action="studio-prompt-submit" ${studio.promptBusy ? "disabled" : ""}>${studio.promptBusy ? "Updating site…" : "Apply with Faraday"}</button>
    ${studio.promptStatus ? `<p class="fa-dash-line">${escapeHtml(studio.promptStatus)}</p>` : ""}
    ${studio.promptError ? `<p class="fa-dash-error" role="alert">${escapeHtml(studio.promptError)}</p>` : ""}
  </div>`;

  const stageBody = studio.loading
    ? `<p class="fa-dash-quiet">Loading site workspace…</p>`
    : studio.error
      ? `<p class="fa-dash-error" role="alert">${escapeHtml(studio.error)}</p>`
      : mode === "code"
        ? `<div class="fa-studio-code-wrap">
            <label class="fa-studio-field">
              <span>HTML (${escapeHtml(studio.entry || "index.html")})</span>
              <textarea id="fa-studio-html-code" class="fa-studio-code" rows="16">${escapeHtml(studio.html || "")}</textarea>
            </label>
            ${studio.cssFile ? `<label class="fa-studio-field">
              <span>Stylesheet (${escapeHtml(studio.cssFile)})</span>
              <textarea id="fa-studio-css-code" class="fa-studio-code" rows="10">${escapeHtml(studio.css || "")}</textarea>
            </label>` : ""}
          </div>`
        : `<div class="fa-studio-workspace">
            <aside class="fa-studio-palette" aria-label="Drag and drop blocks">
              <h3>Blocks</h3>
              <p class="fa-dash-quiet">Drag onto page or click to insert.</p>
              <div class="fa-studio-block-list">${toolbox}</div>
            </aside>
            <div class="fa-studio-canvas-col">
              <div class="fa-studio-toolbar">
                <div class="fa-preview-viewports" role="group" aria-label="Viewport size">
                  ${["desktop", "tablet", "mobile"].map((vp) =>
                    `<button type="button" class="fa-viewport-btn${viewport === vp ? " is-active" : ""}" data-action="studio-viewport" data-viewport="${vp}">${vp === "mobile" ? "Phone" : vp[0].toUpperCase() + vp.slice(1)}</button>`,
                  ).join("")}
                </div>
                <button type="button" class="fa-app-secondary" data-action="studio-undo" ${(studio.history || []).length ? "" : "disabled"}>Undo edit</button>
                <button type="button" class="fa-app-secondary" data-action="studio-reload">Reload</button>
              </div>
              ${stageBar}
              ${studio.found
                ? `<div class="fa-app-preview-frame fa-studio-frame" data-viewport="${viewport}">
                    <iframe id="fa-studio-canvas" class="fa-app-preview fa-studio-iframe" title="Site Studio canvas" sandbox="allow-scripts" referrerpolicy="no-referrer" srcdoc="${escapeAttr(srcdoc)}"></iframe>
                  </div>`
                : studio.live?.found
                ? `<div class="fa-app-preview-frame fa-studio-frame" data-viewport="${viewport}">
                    <iframe id="fa-studio-live" class="fa-app-preview fa-studio-iframe" title="Live preview of ${escapeAttr(site.name || "this site")}" sandbox="allow-scripts" referrerpolicy="no-referrer" srcdoc="${escapeAttr(studio.live.html)}"></iframe>
                  </div>
                  <p class="fa-dash-quiet">This is a read-only copy of the page the site is serving now${studio.live.note ? `. ${escapeHtml(studio.live.note)}` : ""}.${studio.stage?.active ? " Prompt edits go to the staging branch and show here after you merge." : " To change it, describe the change in the prompt."}</p>`
                : studio.live && studio.live.found === false
                ? `<div class="fa-studio-empty">
                    <p class="fa-dash-quiet">${escapeHtml(studio.live.note || studio.live.reason || "There is no page to show.")}</p>
                  </div>`
                : `<div class="fa-studio-empty">
                    <p class="fa-dash-quiet">${studio.devServer
                      ? `Dev server detected (${escapeHtml(studio.devServer.command || studio.devServer.entry)}). Use "Modify with Prompt" or "Open in Builder" to edit this app.`
                      : "No static index.html found yet. Use Modify with Prompt to generate a page, then design it visually here."}</p>
                  </div>`}
            </div>
            <aside class="fa-studio-inspector" aria-label="Inspector and prompt">
              <h3>Selected Element</h3>
              <div class="fa-studio-inspector-body">${inspectorHtml}</div>
              ${promptPanel}
            </aside>
          </div>`;

  return `<div class="fa-modal-backdrop" role="presentation">
    <section class="fa-modal fa-studio-modal" role="dialog" aria-modal="true" aria-label="Website and App Studio">
      <header class="fa-modal-head">
        <div class="fa-studio-head-copy">
          <h2>${escapeHtml(site.name || studio.name || "Site Studio")}</h2>
          <div class="fa-studio-meta">
            <span class="fa-dash-badge fa-dash-badge--${serve.live ? "ok" : "muted"}">${serve.live ? `Live${serve.http_status ? ` · HTTP ${serve.http_status}` : ""}` : studio.devServer ? "App" : "Static"}</span>
            ${liveHref ? `<a href="${escapeAttr(liveHref)}" target="_blank" rel="noopener noreferrer" class="fa-studio-link">${escapeHtml(liveHref)}</a>` : ""}
            ${github ? `<a href="${escapeAttr(github)}" target="_blank" rel="noopener noreferrer" class="fa-studio-link">GitHub${repo.branch ? ` (${escapeHtml(repo.branch)})` : ""}</a>` : ""}
          </div>
        </div>
        <div class="fa-studio-head-actions">
          <div class="fa-preview-viewports" role="tablist">
            <button type="button" class="fa-viewport-btn${mode === "design" ? " is-active" : ""}" data-action="studio-mode" data-mode="design">Visual Designer</button>
            <button type="button" class="fa-viewport-btn${mode === "code" ? " is-active" : ""}" data-action="studio-mode" data-mode="code">Code</button>
          </div>
          ${studio.found ? `<button type="button" class="fa-app-primary" data-action="studio-save" ${studio.saving ? "disabled" : ""}>${studio.saving ? "Saving…" : studio.dirty ? "Save Changes *" : "Save Changes"}</button>` : ""}
          <button type="button" class="fa-app-secondary" data-action="studio-open-builder">Open in Builder</button>
          <button type="button" class="fa-icon-btn" data-action="close-modal" aria-label="Close Site Studio">${icon("xmark")}</button>
        </div>
      </header>
      ${studio.notice ? `<p class="fa-dash-line fa-studio-notice">${escapeHtml(studio.notice)}</p>` : ""}
      ${studio.saveError ? `<p class="fa-dash-error" role="alert">${escapeHtml(studio.saveError)}</p>` : ""}
      <div class="fa-studio-body">${stageBody}</div>
    </section>
  </div>`;
}
