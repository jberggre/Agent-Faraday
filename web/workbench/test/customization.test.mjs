import test from "node:test";
import assert from "node:assert/strict";

import { parseHash } from "../router.js";
import { renderKnowledge } from "../views/knowledge.js";

const skills = {
  at: "2026-11-24T12:00:00+00:00",
  lint: [],
  skills: [
    {
      agent: "builder",
      name: "verified-artifact",
      path: "builder/verified-artifact.md",
      exists: true,
      tasks: ["verified_artifact"],
      tools: ["ops_health"],
      updated_at: "2026-11-24T12:00:00+00:00",
    },
  ],
};

const skill = {
  agent: "builder",
  name: "verified-artifact",
  path: "builder/verified-artifact.md",
  text: "---\nskill: verified-artifact\nagent: builder\ntasks: [verified_artifact]\n---\n# Verify\n\nDo the work.\n",
  body: "# Verify\n\nDo the work.\n",
};

test("knowledge renders declared skills and a validated editor", () => {
  const html = renderKnowledge({
    skills,
    selected: "builder/verified-artifact",
    skill,
    preview: {
      preview_id: "p-skill",
      confirm: "APPLY SKILL",
      diff: "-Do the work.\n+Do the work twice.",
    },
    revisions: {
      confirm: "REVERT CUSTOMIZATION",
      revisions: [{ id: "rev-skill", kind: "skill", target: "builder/verified-artifact", applied: true }],
    },
  });
  assert.match(html, /verified-artifact/);
  assert.match(html, /builder\/verified-artifact/);
  assert.match(html, /id="fw-skill-form"/);
  assert.match(html, /id="fw-skill-draft"/);
  assert.match(html, /Preview edit/);
  assert.match(html, /APPLY SKILL/);
  assert.match(html, /REVERT CUSTOMIZATION/);
  assert.match(html, /Do the work twice/);
  assert.doesNotMatch(html, /do-not-leak/);
});

test("knowledge failures and loading are explicit", () => {
  assert.match(renderKnowledge({ loading: true }), /Reading skill files/);
  assert.match(renderKnowledge({ error: "roster unavailable" }), /roster unavailable/);
  assert.equal(parseHash("#/website/knowledge").sub, "knowledge");
  assert.equal(parseHash("#/knowledge").name, "website");
  assert.equal(parseHash("#/knowledge").sub, "knowledge");
});
