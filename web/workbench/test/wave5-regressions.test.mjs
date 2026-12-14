import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

import { renderBuildPanel } from "../app-chat.js";
import { followUpChipsForTurn } from "../components/experience.js";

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
