import test from "node:test";
import assert from "node:assert/strict";

import { parseHash } from "../router.js";
import { renderAgents } from "../views/agents.js";
import { renderCustomize } from "../views/customize.js";
import { renderPalette } from "../components/command-palette.js";
import { renderKnowledge } from "../views/knowledge.js";

const roster = {
  at: "2026-11-24T12:00:00+00:00",
  version: "1.0",
  path: "/repo/config/agents.yaml",
  raw: "version: \"1.0\"\ncustom_metadata:\n  keep: yes\nagents:\n  builder: {}\n",
  lint: [],
  owner_only_tools: ["ops_notify"],
  agents: [
    {
      name: "builder",
      display_name: "Builder",
      kind: "model",
      status: "cold",
      mandate: "Implement one task.",
      tools: ["ops_health"],
      tasks: [{ id: "implement", trigger: "a scoped change", tools: ["ops_health"], done_when: "tests pass" }],
    },
  ],
};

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

test("roster customization renders an editor, diff and typed confirmation", () => {
  const html = renderAgents({
    agents: roster,
    customization: roster,
    customizationDraft: roster.raw,
    customizationPreview: {
      preview_id: "p-roster",
      confirm: "APPLY ROSTER",
      diff: "-version: \"1.0\"\n+version: \"1.1\"",
      expires_at: "2026-11-24T12:01:00+00:00",
    },
    customizationRevisions: {
      confirm: "REVERT CUSTOMIZATION",
      revisions: [{ id: "rev-roster", kind: "roster", target: "roster", applied: true }],
    },
  });
  assert.match(html, /id="fw-roster-form"/);
  assert.match(html, /id="fw-roster-draft"/);
  assert.match(html, /Preview roster/);
  assert.match(html, /APPLY ROSTER/);
  assert.match(html, /version: &quot;1\.1&quot;/);
  assert.match(html, /rev-roster/);
  assert.doesNotMatch(html, /do-not-leak/);
});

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

test("customize view labels vesper distinctly and empty palette stops backdrop clicks", () => {
  const html = renderCustomize({ preferences: { wallpaper: "vesper", sidebar: [], home_widgets: [] } });
  assert.match(html, /data-mode="sparky"[^>]*>Sparky</);
  assert.match(html, /data-mode="vesper"[^>]*>Vesper</);

  const emptyPalette = renderPalette({ open: true, query: "zzzz-missing" });
  assert.match(emptyPalette, /aria-modal="true"/);
  assert.match(emptyPalette, /data-stop-click="true"/);
});
