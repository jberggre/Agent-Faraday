import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

import { renderBuildPanel, friendlyRunError } from "../app-chat.js";
import { followUpChipsForTurn } from "../components/experience.js";
import { createModalController } from "../controllers/modals.js";
import { createSiteStudioController } from "../controllers/site-studio-ctl.js";

test("finished turn renders follow-up chip labels and prompts cleanly without [object Object]", () => {
  const turn = { id: "r1", status: "done", prompt: "Build a page", text: "Built the page." };
  const chips = followUpChipsForTurn(turn, true);
  assert.ok(chips.length >= 2);

  const html = renderBuildPanel({
    project: { path: "/tmp/demo", name: "Demo" },
    turns: [turn],
    experienceLevel: "never_coded",
    showTechnical: false,
    hasPreview: true,
  });

  assert.doesNotMatch(html, /\[object Object\]/);
  for (const chip of chips) {
    assert.ok(html.includes(chip.label), `missing chip label: ${chip.label}`);
    assert.ok(
      html.includes(`data-prompt="${chip.prompt.replace(/"/g, "&quot;")}"`),
      `missing chip data-prompt: ${chip.prompt}`,
    );
  }
});

test("connectors view has no module-level document listeners and dashboard-workbench owns them", () => {
  const connectorsSrc = readFileSync(new URL("../views/connectors.js", import.meta.url), "utf8");
  const workbenchSrc = readFileSync(new URL("../components/dashboard-workbench.js", import.meta.url), "utf8");
  assert.doesNotMatch(connectorsSrc, /document\.addEventListener/);
  assert.match(workbenchSrc, /addConnector/);
  assert.match(workbenchSrc, /toggleConnector/);
  assert.match(workbenchSrc, /removeConnector/);
});

test("extracted modals controller opens/closes modals cleanly and clears transient errors", () => {
  const state = {
    activeModal: "",
    errors: { create: "bad", add: "bad", find: "bad", found: "bad" },
    siteStudio: null,
  };
  let renders = 0;
  const ctl = createModalController({
    root: null,
    state,
    render: () => { renders += 1; },
  });
  ctl.openModal("import");
  assert.equal(state.activeModal, "import");
  assert.equal(ctl.closeActiveModal(), true);
  assert.equal(state.activeModal, "");
  assert.equal(state.errors.create, "");
  assert.ok(renders >= 2);
  ctl.destroy();
});

test("extracted site-studio controller tracks dirty code input and viewport switches cleanly", () => {
  const state = {
    activeModal: "site-studio",
    siteStudio: { project: "/tmp/site", mode: "design", viewport: "desktop", dirty: false, html: "", css: "" },
  };
  let renders = 0;
  const ctl = createSiteStudioController({
    api: {},
    root: null,
    state,
    render: () => { renders += 1; },
    selectedRoute: () => "auto",
    buildRunRequest: (x) => x,
    isActiveRunStatus: () => false,
    openModal: () => {},
    navigate: () => {},
  });
  assert.equal(ctl.onInput({ id: "fa-studio-html-code", value: "<h1>Updated</h1>" }), true);
  assert.equal(state.siteStudio.dirty, true);
  assert.equal(ctl.onClick({ dataset: { action: "studio-viewport", viewport: "mobile" } }), true);
  assert.equal(state.siteStudio.viewport, "mobile");
  assert.ok(renders >= 1);
  ctl.destroy();
});

test("workspace sandbox error explains Settings -> Safety -> Workspaces clearly", () => {
  const mainSrc = readFileSync(new URL("../app-main.js", import.meta.url), "utf8");
  assert.match(mainSrc, /outside your allowed workspaces[\s\S]*Settings → Safety → Workspaces/);
  const runMsg = friendlyRunError(Object.assign(new Error("forbidden"), { code: "workspace_not_allowed" }));
  assert.match(runMsg, /Settings → Safety → Workspaces/);
});
