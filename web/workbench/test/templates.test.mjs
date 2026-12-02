import test from "node:test";
import assert from "node:assert/strict";

import { renderShell, renderTemplateChips, TEMPLATES } from "../app-shell.js";

test("the template chips offer an empty start plus three starters and mark the chosen one", () => {
  assert.deepEqual(TEMPLATES.map((item) => item.id), ["", "website", "webapp", "python"]);
  const html = renderTemplateChips("webapp");
  assert.equal((html.match(/data-action="pick-template"/g) || []).length, 4);
  assert.match(html, /data-template="webapp"[^>]*aria-checked="true"/);
  assert.match(html, /data-template="website"[^>]*aria-checked="false"/);
});

test("the start screen asks for the name first and offers the starting points below it", () => {
  const html = renderShell({ route: { tab: "build", project: "" }, activeModal: "import", newTemplate: "python" });
  assert.ok(html.indexOf("new-project-name") > -1 && html.indexOf("new-project-name") < html.indexOf("fa-app-templates"));
});
