import assert from "node:assert/strict";
import test from "node:test";

import { createChatController } from "../components/chats.js";
import { buildDesignerSrcdoc, renderSiteStudioModal, stripDesignerHtml } from "../components/site-studio.js";
import { renderTeamTree } from "../views/team-tree.js";
import { renderApiKeys } from "../views/api-keys.js";
import { renderMarket } from "../views/market.js";
import { renderDashboardOverview } from "../views/dashboard.js";

test("chatController search reads payload.rows and surfaces search/trash errors", async () => {
  const state = {
    route: { tab: "build", project: "chat:c1" },
    chats: [{ id: "c1", title: "Demo", session_id: "sess-1", project: "" }],
    errors: { chat: "" },
  };
  const ctl = createChatController({
    state,
    api: {
      async get() { return { ok: true, rows: [{ session_id: "s2", title: "Matched" }] }; },
      async post(path) {
        if (path.endsWith("/trash")) throw new Error("trash failed");
        return { ok: true };
      },
    },
    render: () => {},
    navigate: () => {},
    confirm: () => true,
  });

  await ctl.search("match");
  assert.equal(state.chatSearchResults.length, 1);
  assert.equal(state.chatSearchResults[0].session_id, "s2");
  assert.equal(state.errors.chat, "");

  await ctl.remove("c1");
  assert.match(state.errors.chat, /trash failed/);
});

test("site-studio uses xmark icon, escapes </style, wraps inspector body, and keeps authored draggable", () => {
  const srcdoc = buildDesignerSrcdoc(
    '<html><head></head><body><div draggable="true">Keep me</div></body></html>',
    "body { color: red; } </style><script>alert(1)</script>",
  );
  assert.doesNotMatch(srcdoc, /body \{ color: red; \} <\/style>/i);
  assert.match(srcdoc, /<\\\/style>/);

  const cleaned = stripDesignerHtml(
    '<div draggable="true">Keep</div><section data-fa-designer-drag="1" draggable="true">Remove drag</section>',
  );
  assert.match(cleaned, /<div draggable="true">Keep<\/div>/);
  assert.doesNotMatch(cleaned, /data-fa-designer-drag/);
  assert.match(cleaned, /<section>Remove drag<\/section>/);

  const modal = renderSiteStudioModal({ project: "/tmp/site", found: true, html: "<p>Hi</p>" });
  assert.match(modal, /class="fa-studio-inspector-body"/);
  assert.match(modal, /aria-label="Close Site Studio"><svg[^>]*><path d="M4 4l8 8M12 4l-8 8"/);
});

test("team-tree add-role model select uses name=model without tt-model action", () => {
  const html = renderTeamTree({
    tree: {
      root: "owner",
      routes: {},
      helpers: [],
      positions: [
        { id: "head", name: "Head", reports_to: "owner", reports: [], model: "ollama/qwen", mandate: "Leads work", chat_models: [], hands_to: [] },
      ],
    },
    catalogue: [{ id: "ollama", label: "Ollama", models: [{ id: "ollama/qwen", label: "Qwen" }] }],
    selected: "head",
    addRole: "head",
  });
  const formMatch = html.match(/<form[^>]*data-action="tt-add-role-form"[\s\S]*?<\/form>/);
  assert.ok(formMatch);
  assert.match(formMatch[0], /<select[^>]*name="model"/);
  assert.doesNotMatch(formMatch[0], /data-action="tt-model"/);
});

test("api-keys fixes colspan=6, button types, and busy disabling", () => {
  const html = renderApiKeys({
    keys: [{ name: "OPENAI_API_KEY", used_by: ["chat"], set: true, changed_at: "2026-01-01" }],
    editing: "OPENAI_API_KEY",
    busy: true,
  });
  assert.doesNotMatch(html, /colspan="5"/);
  assert.match(html, /colspan="6"/);
  assert.match(html, /<button[^>]*data-action="key-cancel"[^>]*type="button"[^>]*disabled/);
});

test("market includes not-checked/shared options and auto-expands when filtered by tool", () => {
  const html = renderMarket({
    found: [
      { name: "skill-one", source: "bundled", category: "coding", description: "Skill" },
    ],
    shared: [{ skill: "skill-one", tool: "claude", state: "unverified" }],
    tool: "not-checked",
  });
  assert.match(html, /<option value="shared"/);
  assert.match(html, /<option value="not-checked"[^>]*selected/);
  assert.match(html, /<details class="fa-market-group"[^>]*open/);
});

test("dashboard site card decouples rename input from studio trigger and surfaces setup errors", () => {
  const html = renderDashboardOverview({
    setup: null,
    setupError: "Could not reach control server",
    sitesData: { sites: [{ name: "Demo", path: "/tmp/demo", designable: true }] },
    siteRename: { path: "/tmp/demo", value: "Demo" },
  });
  assert.match(html, /Could not reach control server/);
  assert.match(html, /data-action="dashboard-refresh"/);
  assert.doesNotMatch(html, /<article class="fa-site-card"[^>]*data-action="open-site-studio"/);
});
