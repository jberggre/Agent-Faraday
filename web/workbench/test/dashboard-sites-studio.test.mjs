import test from "node:test";
import assert from "node:assert/strict";

import { MASCOTS, MascotTutor, renderMascotPreview } from "../components/mascot-tutor.js";
import { NebulaFace, gridFor } from "../live/nebula-face.js";
import { renderDashboardOverview } from "../views/dashboard.js";
import {
  STUDIO_BLOCKS,
  buildDesignerSrcdoc,
  renderSiteStudioModal,
  stripDesignerHtml,
} from "../components/site-studio.js";

test("Nebula, Sparky, and Vesper popup avatars use high-density particle grids without clobbering live storage", () => {
  const fine = gridFor(120, 120, 1, { fontPx: 4.1, minCellW: 2.5, minCellH: 4.2 });
  assert.ok(fine.cols >= 40 && fine.rows >= 24, `expected dense particle grid, got ${fine.cols}x${fine.rows}`);

  const glyphs = [];
  const canvas = {
    getBoundingClientRect: () => ({ left: 0, top: 0, width: 120, height: 120 }),
    getContext: () => ({
      setTransform() {},
      fillRect() {},
      createRadialGradient: () => ({ addColorStop() {} }),
      fillText: (ch, x, y) => glyphs.push([ch, x, y]),
    }),
  };
  let writes = 0;
  const storage = { getItem: () => "vesper", setItem: () => { writes += 1; } };
  for (const persona of ["nebula", "sparky", "vesper"]) {
    glyphs.length = 0;
    const face = new NebulaFace(canvas, {
      autostart: false,
      storage,
      persist: false,
      persona,
      fontPx: 4.1,
      minCellW: 2.5,
      minCellH: 4.2,
    });
    assert.equal(face.persona, persona);
    face.step(100);
    face.step(200);
    assert.ok(glyphs.length > 1000, `${persona} should draw rich particle art (${glyphs.length})`);
  }
  assert.equal(writes, 0, "compact mascot instances must not overwrite live.face storage");

  const cardPreview = renderMascotPreview(MASCOTS.vesper);
  assert.match(cardPreview, /class="fa-mascot-canvas" data-mascot-canvas="vesper"/);

  const nodes = [];
  const doc = {
    createElement: (tag) => {
      const n = {
        tagName: tag, className: "", hidden: false, style: {}, children: [], attrs: new Map(),
        setAttribute(k, v) { this.attrs.set(k, String(v)); },
        getAttribute(k) { return this.attrs.get(k) ?? null; },
        appendChild(c) { this.children.push(c); return c; },
        addEventListener() {},
        remove() {},
      };
      nodes.push(n);
      return n;
    },
  };
  const tutor = new MascotTutor({ document: doc });
  tutor.attach({ children: [], appendChild() {}, removeChild() {} });
  // The tip bubble no longer carries its own avatar: the mascot is the roaming particle canvas.
  tutor.update({ enabled: true, mascot: "vesper", tipId: "welcome_done", open: true });
  assert.equal(tutor.el.getAttribute("data-mascot"), "vesper");
  assert.equal(tutor.orb, undefined);
  assert.equal(tutor.roamer.mascot, "vesper");
  tutor.update({ enabled: true, mascot: "sparky", tipId: "welcome_done", open: true });
  assert.equal(tutor.roamer.mascot, "sparky");
});

test("Dashboard Overview renders Websites & Apps with GitHub links, live serves, orders, and VPN telemetry", () => {
  const html = renderDashboardOverview({
    showDevTools: true,
    snapshot: {
      units: { runtime: [{ name: "site", active: "active", pid: 99 }] },
      site: { http: { ok: true, status: 200, ms: 4.1 }, public_http: { ok: true, status: 200, ms: 52.0 } },
      network: {
        tailscale: { available: true, online: true, self: "hub-1", peers: 2 },
        tunnel: { active: true, state: "active", ingress: { hostnames: ["example.com"] } },
        wireguard: { available: true, interfaces: [{ name: "wg0", peers: 1 }] },
        listeners: { rows: [{ port: 8123, process: "node" }] },
        netdev: { interfaces: [{ name: "eth0", rx_bytes: 2048, tx_bytes: 4096 }] },
      },
    },
    sitesData: {
      sites: [
        {
          id: "site-1",
          name: "Portfolio Site",
          kind: "hosted-site",
          path: "/home/user/site",
          designable: true,
          repo: { is_git: true, branch: "main", dirty: false, changes: 0, github_url: "https://github.com/octocat/portfolio" },
          serve: { local_url: "http://127.0.0.1:8123", public_url: "https://example.com", live: true, http_status: 200, latency_ms: 4.1, port: 8123, unit_name: "site.service" },
        },
        {
          id: "site-2",
          name: "Unsafe Link Site",
          kind: "app",
          path: "/home/user/bad",
          repo: { is_git: false, github_url: "javascript:alert(1)" },
          serve: { local_url: "javascript:alert(2)", live: false },
        },
      ],
      telemetry: {
        orders: { available: true, open_count: 2, counts: { pending: 2, done: 5 }, recent: [{ id: "ord-1", status: "pending", item: "Custom Lamp", channel: "web" }] },
        activity: { recent_logs: ["2026-12-04T01:00:00Z ready on :8123"] },
        network: {
          tailscale: { available: true, online: true, self: "hub-1", peers: 2 },
          tunnel: { active: true, state: "active", ingress: { hostnames: ["example.com"] } },
          wireguard: { available: true, interfaces: [{ name: "wg0", peers: 1 }] },
          listeners: [{ port: 8123, process: "node" }],
        },
      },
    },
  });

  assert.match(html, /Websites &amp; Apps/);
  assert.match(html, /Portfolio Site/);
  assert.match(html, /https:\/\/github\.com\/octocat\/portfolio/);
  assert.match(html, /Live · HTTP 200/);
  assert.match(html, /data-action="open-site-studio"/);
  assert.doesNotMatch(html, /javascript:alert/);
  assert.match(html, /Custom Lamp/);
  assert.match(html, /Tailscale VPN/);
  assert.match(html, /Cloudflare Tunnel/);
  assert.match(html, /1 interface\(s\)/);
  assert.match(html, /ready on :8123/);

  const calmHtml = renderDashboardOverview({
    showDevTools: false,
    sitesData: { sites: [], telemetry: { orders: { available: true, counts: {}, recent: [] } } },
  });
  assert.doesNotMatch(calmHtml, /VPN &amp; Network/);
  assert.doesNotMatch(calmHtml, /<h2>Orders<\/h2>/);
  assert.doesNotMatch(calmHtml, /Morning brief runs on schedule/);
});

test("Site Studio builds drag-and-drop canvas markup, strips transient hooks on save, and renders inspector & prompt controls", () => {
  const original = '<!DOCTYPE html><html><head><link rel="stylesheet" href="style.css"></head><body><section><h1>Hello</h1></section></body></html>';
  const srcdoc = buildDesignerSrcdoc(original, "body { color: #fff; }");
  assert.match(srcdoc, /__fa_designer_bridge__/);
  assert.match(srcdoc, /__fa_designer_css__/);

  const dirty = srcdoc.replace("<section>", '<section data-fa-bid="b1" draggable="true" class="__fa_studio_selected__ extra">');
  const cleaned = stripDesignerHtml(dirty);
  assert.doesNotMatch(cleaned, /__fa_designer_/);
  assert.doesNotMatch(cleaned, /data-fa-bid/);
  assert.doesNotMatch(cleaned, /__fa_studio_selected__/);
  assert.match(cleaned, /class="extra"/);
  assert.match(cleaned, /<h1>Hello<\/h1>/);

  const modal = renderSiteStudioModal({
    project: "/home/user/site",
    name: "Portfolio Site",
    found: true,
    entry: "index.html",
    html: original,
    site: {
      name: "Portfolio Site",
      repo: { github_url: "https://github.com/octocat/portfolio", branch: "main" },
      serve: { live: true, http_status: 200, local_url: "http://127.0.0.1:8123" },
    },
    selected: { bid: "b1", tag: "h1", text: "Hello", canMoveUp: false, canMoveDown: true, styles: { color: "#ffffff", fontSize: 32 } },
  });
  assert.ok(STUDIO_BLOCKS.length >= 6);
  assert.match(modal, /data-drag-block="hero"/);
  assert.match(modal, /Modify with Prompt/);
  assert.match(modal, /data-action="studio-save"/);
  assert.match(modal, /sandbox="allow-scripts"/);
});
