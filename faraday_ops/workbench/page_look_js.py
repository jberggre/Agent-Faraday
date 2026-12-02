"""JavaScript to run in headless Chrome for a page look report."""

MEASURE_JS = r"""(() => {
  // --- helpers ---------------------------------------------------------------

  function elTag(e) {
    if (!e || !e.tagName) return "";
    var s = e.tagName.toLowerCase();
    if (e.id) s += "#" + e.id;
    var cls = (e.className || "").toString().split(/\s+/).filter(Boolean);
    for (var i = 0; i < Math.min(cls.length, 2); i++) s += "." + cls[i];
    return s;
  }

  function first80(text) {
    if (!text) return "";
    var t = text.replace(/\s+/g, " ").trim();
    return t.length > 80 ? t.slice(0, 80) : t;
  }

  // Convert a CSS colour string to [r,g,b,a] (0-255 or 0-1 for a).
  function parseColor(css) {
    if (!css || css === "transparent" || css === "inherit" || css === "initial") return null;
    var c = document.createElement("canvas");
    c.width = 1; c.height = 1;
    var ctx = c.getContext("2d");
    try { ctx.clearRect(0, 0, 1, 1); ctx.fillStyle = css; ctx.fillRect(0, 0, 1, 1); } catch(e) { return null; }
    var d = ctx.getImageData(0, 0, 1, 1).data;
    return [d[0], d[1], d[2], d[3] / 255];
  }

  // Relative luminance (WCAG 2.0).
  function lum(r, g, b) {
    var a = [r, g, b].map(function(v) {
      v = v / 255;
      return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4);
    });
    return 0.2126 * a[0] + 0.7152 * a[1] + 0.0722 * a[2];
  }

  function contrastRatio(c1, c2) {
    var l1 = lum(c1[0], c1[1], c1[2]);
    var l2 = lum(c2[0], c2[1], c2[2]);
    var lighter = Math.max(l1, l2);
    var darker = Math.min(l1, l2);
    return (lighter + 0.05) / (darker + 0.05);
  }

  // Composite background colour from element upward until opaque.
  function effectiveBg(el) {
    var stack = [];
    for (var node = el; node && node.nodeType === 1; node = node.parentElement) {
      var bg = getComputedStyle(node).backgroundColor;
      var col = parseColor(bg);
      if (col) stack.push({ color: col, alpha: col[3], hasImage: false });
    }
    // Start from white.
    var r = 255, g = 255, b = 255, a = 1;
    for (var i = stack.length - 1; i >= 0; i--) {
      var s = stack[i];
      if (s.alpha <= 0) continue;
      r = Math.round(r * (1 - s.alpha) + s.color[0] * s.alpha);
      g = Math.round(g * (1 - s.alpha) + s.color[1] * s.alpha);
      b = Math.round(b * (1 - s.alpha) + s.color[2] * s.alpha);
      a = a * s.alpha;
    }
    return [r, g, b];
  }

  // Check if any ancestor up to opaque-bg has a background-image.
  function bgImageOnPath(el) {
    for (var node = el; node && node.nodeType === 1; node = node.parentElement) {
      var bg = getComputedStyle(node).backgroundImage;
      if (bg && bg !== "none") return true;
      var col = parseColor(getComputedStyle(node).backgroundColor);
      if (col && col[3] >= 0.99) break; // opaque stop
    }
    return false;
  }

  // Effective opacity of an element (product of computed opacity up ancestors).
  function effOpacity(el) {
    var p = 1;
    for (var node = el; node && node.nodeType === 1; node = node.parentElement) {
      var v = parseFloat(getComputedStyle(node).opacity);
      p *= isNaN(v) ? 1 : v;
    }
    return p;
  }

  // --- main ------------------------------------------------------------------

  var hidden = [];       // elements whose text is not shown
  var textLines = [];    // visible text blocks (strings)
  var blockToIdx = new Map(); // maps block element to index in textLines
  var allContentRects = []; // page-coord rects for blank-band detection
  var seenEls = new Set();

  function walk(node) {
    if (!node) return;
    if (node.nodeType === 3 && node.parentElement) {
      var txt = node.textContent || "";
      if (!txt.trim()) return;
      var el = node.parentElement;
      // skip script/style/noscript/template
      var tag = el.tagName ? el.tagName.toLowerCase() : "";
      if (["script", "style", "noscript", "template"].indexOf(tag) >= 0) return;

      var style = getComputedStyle(el);
      var display = style.display;
      if (display === "none") return; // not listed as hidden

      var opacity = effOpacity(el);
      var vis = style.visibility;
      var rect = el.getBoundingClientRect();
      var w = Math.max(rect.width, 0);
      var h = Math.max(rect.height, 0);
      var left = rect.left;
      var right = rect.right;
      var top = rect.top;
      var bottom = rect.bottom;

      // --- detect hidden reasons -------------------------------------------
      var why = [];
      if (opacity < 0.1) why.push("opacity " + opacity.toFixed(2));
      if (vis === "hidden") why.push("visibility hidden");

      // zero-size: own rect or any ancestor with overflow hidden/clip and zero size
      var zeroSize = false;
      if ((w < 1 || h < 1) && display !== "none") {
        zeroSize = true;
      } else {
        for (var anc = el.parentElement; anc && anc.nodeType === 1; anc = anc.parentElement) {
          var as = getComputedStyle(anc);
          var ao = as.overflow || "" || as.overflowX || "" || as.overflowY || "";
          if (ao.indexOf("hidden") >= 0 || ao.indexOf("clip") >= 0) {
            var ar = anc.getBoundingClientRect();
            if (ar.width < 1 || ar.height < 1) { zeroSize = true; break; }
          }
        }
      }
      if (zeroSize) why.push("zero size");

      var iw = window.innerWidth;
      if (right <= 0 || left >= iw || bottom + window.scrollY <= 0) {
        why.push("off screen");
      }

      // contrast check
      var fgRaw = style.color;
      var fg = parseColor(fgRaw);
      if (fg) {
        var effA = fg[3] * opacity;
        if (effA > 0.01) {
          var bg = effectiveBg(el);
          var hasImg = bgImageOnPath(el);
          if (!hasImg) {
            var cr = contrastRatio(fg, bg);
            if (cr < 3) why.push("contrast " + cr.toFixed(1) + ":1");
          }
        }
      }

      if (why.length > 0) {
        hidden.push({ el: elTag(el), text: first80(txt), why: why });
        // Faint text is still on the page and still read; only text nobody can see is left out.
        if (why.some(function (w) { return w.indexOf("contrast") !== 0; })) return;
      }

      // --- collect visible text --------------------------------------------
      var pageTop = top + window.scrollY;
      allContentRects.push({ from: Math.round(pageTop), to: Math.round(bottom + window.scrollY) });

      // group by nearest ancestor whose display is not inline/inline-block/contents
      var blockAncestor = el;
      for (var ba = el.parentElement; ba && ba.nodeType === 1; ba = ba.parentElement) {
        var bd = getComputedStyle(ba).display;
        if (bd !== "inline" && bd !== "inline-block" && bd !== "contents") break;
        blockAncestor = ba;
      }
      // Use a Map from block element to its index in textLines.
      if (!blockToIdx.has(blockAncestor)) {
        blockToIdx.set(blockAncestor, textLines.length);
        textLines.push(txt.trim());
      } else {
        var idx = blockToIdx.get(blockAncestor);
        textLines[idx] += " " + txt.trim();
      }
    }
    var ch = node.firstChild;
    while (ch) { walk(ch); ch = ch.nextSibling; }
  }

  // Walk all elements for hidden detection and visible text.
  walk(document.body || document.documentElement);

  // Merge short text lines (<=200 chars each, at most 200 lines).
  var merged = [];
  for (var i = 0; i < textLines.length && merged.length < 200; i++) {
    var t = textLines[i].slice(0, 200);
    if (t) merged.push(t);
  }

  // --- offenders -----------------------------------------------------------
  var scrollW = document.documentElement.scrollWidth;
  var innerW = window.innerWidth;
  var offenders = [];
  if (scrollW > innerW) {
    var allEls = document.querySelectorAll("*");
    for (var i2 = 0; i2 < allEls.length; i2++) {
      var r2 = allEls[i2].getBoundingClientRect();
      if (r2.right > innerW) {
        offenders.push({ el: elTag(allEls[i2]), right: Math.round(r2.right) });
      }
    }
    offenders.sort(function(a, b) { return b.right - a.right; });
    offenders = offenders.slice(0, 6);
  }

  // --- blank bands ---------------------------------------------------------
  var pageH = document.documentElement.scrollHeight;
  allContentRects.sort(function(a, b) { return a.from - b.from; });
  // merge overlapping rects
  var mergedRects = [];
  for (var i3 = 0; i3 < allContentRects.length; i3++) {
    var cr = allContentRects[i3];
    if (mergedRects.length === 0) { mergedRects.push({ from: cr.from, to: cr.to }); continue; }
    var last = mergedRects[mergedRects.length - 1];
    if (cr.from <= last.to) { last.to = Math.max(last.to, cr.to); }
    else { mergedRects.push({ from: cr.from, to: cr.to }); }
  }
  // find gaps > 600px
  var bands = [];
  if (mergedRects.length > 0) {
    if (mergedRects[0].from > 600) {
      bands.push({ from: 0, to: mergedRects[0].from });
    }
    for (var i4 = 1; i4 < mergedRects.length; i4++) {
      var gap = mergedRects[i4].from - mergedRects[i4 - 1].to;
      if (gap > 600) bands.push({ from: mergedRects[i4 - 1].to, to: mergedRects[i4].from });
    }
    var lastEnd = mergedRects[mergedRects.length - 1].to;
    if (pageH - lastEnd > 600) bands.push({ from: lastEnd, to: pageH });
  }

  // --- viewport meta -------------------------------------------------------
  var vp = document.querySelector("meta[name='viewport']");
  var noVp = !vp;

  return {
    title: document.title,
    no_viewport_meta: noVp,
    page_height: Math.round(pageH),
    scroll_width: Math.round(scrollW),
    inner_width: Math.round(innerW),
    text: merged.slice(0, 200),
    hidden: hidden.slice(0, 40),
    offenders: offenders,
    blank_bands: bands
  };
})()"""
