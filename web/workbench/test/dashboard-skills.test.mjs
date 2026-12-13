import test from "node:test";
import assert from "node:assert/strict";

import { appRouteHash, parseAppRoute, renderShell } from "../app-shell.js";
import { DASHBOARD_SECTIONS, dashboardSection, renderDashboardSkills } from "../views/dashboard.js";
import { createDashboardWorkbenchController } from "../components/dashboard-workbench.js";

test("dashboard routes recognize #/dashboard/skills", () => {
  assert.equal(dashboardSection("skills"), "skills");
  assert.deepEqual(parseAppRoute("#/dashboard/skills"), { tab: "dashboard", project: "", section: "skills" });
  assert.equal(appRouteHash({ tab: "dashboard", section: "skills" }), "#/dashboard/skills");
  assert.ok(DASHBOARD_SECTIONS.some(([id]) => id === "skills"));
});

test("renderDashboardSkills renders declared skills, editor, diff preview, and revisions inside renderShell", () => {
  const skills = {
    at: "2026-12-04T19:00:00Z",
    skills: [{ agent: "dispatcher", name: "route-request", exists: true, tasks: ["route"], tools: [] }],
  };
  const skill = { agent: "dispatcher", name: "route-request", path: "skills/route.md", text: "---\nname: route-request\n---\n" };
  const preview = { preview_id: "p-1", diff: "+updated", confirm: "APPLY SKILL" };
  const html = renderDashboardSkills({ skills, selected: "dispatcher/route-request", skill, preview });
  assert.match(html, /fa-dash-workbench/);
  assert.match(html, /route-request/);
  assert.match(html, /id="fw-skill-form"/);
  assert.match(html, /id="fw-skill-apply"/);
  assert.match(html, /APPLY SKILL/);

  const shellHtml = renderShell({
    route: { tab: "dashboard", project: "", section: "skills" },
    wbSkills: skills,
    wbSkillSelected: "dispatcher/route-request",
    wbSkill: skill,
    wbSkillPreview: preview,
  });
  assert.match(shellHtml, /aria-label="Skills"/);
  assert.match(shellHtml, /APPLY SKILL/);
});

test("controller loads skills, selects skill, previews, applies, and reverts customization revision", async () => {
  const calls = [];
  const state = { route: { tab: "dashboard", project: "", section: "skills" } };
  const api = {
    async get(path) {
      calls.push({ method: "GET", path });
      if (path === "/workbench/customization/skills") {
        return { skills: [{ agent: "dispatcher", name: "route-request", exists: true }] };
      }
      if (path === "/workbench/customization/revisions") {
        return { confirm: "REVERT CUSTOMIZATION", revisions: [{ id: "rev-1", kind: "skill", target: "route-request", applied: true }] };
      }
      if (path === "/workbench/customization/skills/dispatcher/route-request") {
        return { agent: "dispatcher", name: "route-request", text: "# Original\n" };
      }
      return {};
    },
    async post(path, body) {
      calls.push({ method: "POST", path, body });
      if (path === "/workbench/customization/skills/preview") {
        return { preview_id: "prev-42", diff: "+# Updated", confirm: "APPLY SKILL" };
      }
      return { ok: true };
    },
  };
  const ctl = createDashboardWorkbenchController({
    state,
    api,
    render: () => {},
    prompt: () => "REVERT CUSTOMIZATION",
  });

  assert.equal(ctl.handles("skills"), true);

  await ctl.loadSection("skills");
  assert.equal(state.wbSkills.skills.length, 1);
  assert.equal(state.wbSkillRevisions.revisions.length, 1);

  await ctl.selectSkill("dispatcher", "route-request");
  assert.equal(state.wbSkillSelected, "dispatcher/route-request");
  assert.equal(state.wbSkillDraft, "# Original\n");

  await ctl.previewSkillEdit("# Updated\n");
  assert.equal(state.wbSkillPreview.preview_id, "prev-42");

  await ctl.applySkillEdit("prev-42", "APPLY SKILL");
  assert.ok(calls.some((c) => c.method === "POST" && c.path === "/workbench/customization/skills/apply" && c.body.preview_id === "prev-42"));
  assert.equal(state.wbSkillPreview, null);

  await ctl.revertCustomization("rev-1");
  assert.ok(calls.some((c) => c.method === "POST" && c.path === "/workbench/customization/revert" && c.body.revision === "rev-1"));
});

test("skill load, preview, apply, and revert failures populate wbSkillsError rather than wbSkillsNotice", async () => {
  const state = { route: { tab: "dashboard", project: "", section: "skills" } };
  const api = {
    async get() {
      throw new Error("read failed");
    },
    async post(path) {
      throw new Error(`post failed: ${path}`);
    },
  };
  const ctl = createDashboardWorkbenchController({
    state,
    api,
    render: () => {},
    prompt: () => "REVERT CUSTOMIZATION",
  });

  ctl.selectSkill("dispatcher", "route-request");
  await new Promise((r) => setTimeout(r, 10));
  assert.match(state.wbSkillsError, /read failed/);
  assert.equal(state.wbSkillsNotice, "");

  await ctl.previewSkillEdit("# Draft");
  assert.match(state.wbSkillsError, /post failed: \/workbench\/customization\/skills\/preview/);
  assert.equal(state.wbSkillsNotice, "");

  await ctl.applySkillEdit("prev-1", "APPLY SKILL");
  assert.match(state.wbSkillsError, /post failed: \/workbench\/customization\/skills\/apply/);
  assert.equal(state.wbSkillsNotice, "");

  await ctl.revertCustomization("rev-1");
  assert.match(state.wbSkillsError, /post failed: \/workbench\/customization\/revert/);
  assert.equal(state.wbSkillsNotice, "");
});
