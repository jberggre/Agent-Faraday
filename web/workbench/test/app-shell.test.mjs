import test from "node:test";
import assert from "node:assert/strict";

import { appRouteHash, parseAppRoute, quotaParts, renderShell } from "../app-shell.js";

const projectPath = "/work/project";

test("parses each App route", () => {
  assert.deepEqual(parseAppRoute("#/build"), { tab: "build", project: "" });
  assert.deepEqual(parseAppRoute("#/build/%2Fhome%2Fowner%2Fproject"), {
    tab: "build",
    project: "/home/owner/project",
  });
  assert.deepEqual(parseAppRoute("#/dashboard"), { tab: "dashboard", project: "" });
  assert.deepEqual(parseAppRoute("#/addons"), { tab: "addons", project: "" });
});

test("addons route round-trips through appRouteHash and parseAppRoute", () => {
  const hash = appRouteHash({ tab: "addons" });
  assert.equal(hash, "#/addons");
  assert.deepEqual(parseAppRoute(hash), { tab: "addons", project: "" });
});

test("empty, unknown and malformed App routes fall back to Build", () => {
  for (const hash of ["", "#", "#/unknown", "#/dashboard/extra", "#/addons/extra", "#/build/%", "#/build/%E0%A4%A"]) {
    assert.deepEqual(parseAppRoute(hash), { tab: "build", project: "" }, hash);
  }
});

test("project paths with spaces and slashes round-trip in the hash", () => {
  const project = "/home/owner/my project/source";
  const hash = appRouteHash({ tab: "build", project });
  assert.equal(hash, "#/build/%2Fhome%2Fowner%2Fmy%20project%2Fsource");
  assert.deepEqual(parseAppRoute(hash), { tab: "build", project });
});

test("renderShell marks exactly one tab current", () => {
  const build = renderShell({
    route: { tab: "build", project: "/work/project" },
    projects: [{ name: "Project", path: "/work/project", exists: true }],
  });
  assert.equal((build.match(/aria-current="page"/g) || []).length, 1);
  assert.match(build, /class="fa-app-tab is-active" data-tab="build" aria-current="page"/);

  const dashboard = renderShell({ route: { tab: "dashboard", project: "" } });
  assert.equal((dashboard.match(/aria-current="page"/g) || []).length, 1);
  assert.match(dashboard, /class="fa-app-tab is-active" data-tab="dashboard" aria-current="page"/);

  const addons = renderShell({ route: { tab: "addons", project: "" } });
  assert.equal((addons.match(/aria-current="page"/g) || []).length, 1);
  assert.match(addons, /class="fa-app-tab is-active" data-tab="addons" aria-current="page"/);
});

test("Add-ons tab renders the add-ons mount and puts skills and services inside a closed Advanced details", () => {
  const html = renderShell({
    route: { tab: "addons", project: "" },
    marketState: { found: [{ name: "sample-skill", description: "Skill desc", source: "faraday", ok: true }], enabled: [] },
  });
  assert.match(html, /class="fa-app-tab is-active" data-tab="addons" aria-current="page"/);
  assert.equal((html.match(/aria-current="page"/g) || []).length, 1);
  assert.match(html, /id="fa-app-addons"/);
  assert.doesNotMatch(html, /fa-app-dash-nav/);
  const detailsMatch = html.match(/<details\b([^>]*)>\s*<summary>Advanced<\/summary>([\s\S]*?)<\/details>/);
  assert.ok(detailsMatch, "expected closed <details> with summary Advanced");
  assert.doesNotMatch(detailsMatch[1], /\bopen\b/);
  assert.match(detailsMatch[2], /class="fa-market"/);
  assert.match(detailsMatch[2], /sample-skill/);
  assert.match(detailsMatch[2], /id="fa-app-services-mount"/);
  assert.ok(html.indexOf('href="/faraday/live.html"') < html.indexOf('data-tab="addons"'));
});

test("dashboard renders natively with no iframe", () => {
  const html = renderShell({ route: { tab: "dashboard", project: "" } });
  assert.match(html, /<section class="fa-app-dashboard-native" aria-label="Dashboard">/);
  assert.ok(!html.includes('<iframe class="fa-app-dashboard"'));
  assert.ok(!html.includes("<iframe"));
  assert.match(html, /id="fa-app-dashboard-mount"/);
});

test("dashboard renders summary cards and sub-sections from data", () => {
  const dashboardData = {
    bootstrap: { version: "1.2", counts: { open_approvals: 2, runs: 3, conversations: 4 } },
    plugins: [{ id: "<b>x</b>", status: "ok" }],
    settings: { theme: "calm", api_token: "hunter2" },
  };
  const route = { tab: "dashboard", project: "" };
  const overview = renderShell({ route, dashboardData, quotas: { ok: true, spend: { usd: 1, cap: 5 } } });
  assert.match(overview, /System &amp; services/);
  assert.match(overview, /Needs you/);
  assert.match(overview, /<strong>2<\/strong> approvals are waiting/);
  assert.match(overview, /Spent \$1\.00 of \$5\.00/);
  assert.doesNotMatch(overview, /data-dash-section="addons"/);
  assert.match(overview, /data-dash-section="overview"/);
  assert.match(overview, /data-dash-section="settings"/);
  const oldAddons = renderShell({ route, dashboardData, dashboardSection: "addons" });
  assert.match(oldAddons, /System &amp; services/);
  assert.match(oldAddons, /data-dash-section="overview" aria-current="true"/);
  assert.doesNotMatch(oldAddons, /id="fa-app-services-mount"/);
  const settings = renderShell({ route, dashboardData, dashboardSection: "settings" });
  assert.match(settings, /theme/);
  assert.ok(!settings.includes("hunter2"));
});

test("project values are escaped and a missing folder is marked", () => {
  const name = '<img src=x onerror=alert(1)>';
  const path = '/home/owner/"project"';
  const html = renderShell({
    route: { tab: "build", project: path },
    projects: [{ name, path, exists: false }],
    status: { remaining: 15 },
  });
  assert.ok(html.includes("&lt;img src=x onerror=alert(1)&gt;"));
  assert.ok(html.includes('title="/home/owner/&quot;project&quot;"'));
  assert.ok(!html.includes("<img src=x"));
  assert.match(html, /folder missing/);
});

test("status strip handles a normal, zero and missing budget", () => {
  const render = (status) => renderShell({ route: { tab: "build", project: "" }, status });
  assert.match(render({ remaining: 18.7 }), /18 min left today/);
  assert.match(render({ remaining: 0 }), /0 min left today/);
  assert.match(render(null), /GPU budget unavailable/);
});

test("Build renders the add-project form and a safely escaped Remove control", () => {
  const path = '/work/"<script>alert(1)</script>';
  const html = renderShell({
    route: { tab: "build", project: "" },
    projects: [
      { name: "Example", path, exists: true },
      { name: "Another project", path: "/work/another", exists: true },
    ],
  });
  assert.match(html, /<form class="fa-app-add" data-action="add-project">/);
  assert.match(html, /name="path" placeholder="\/path\/to\/your\/project" autocomplete="off" aria-label="Project folder path"/);
  assert.match(html, /<button type="submit">Add<\/button>/);
  assert.match(html, /data-action="remove-project" data-path="\/work\/&quot;&lt;script&gt;alert\(1\)&lt;\/script&gt;" aria-label="Remove Example"/);
  assert.match(html, /data-action="remove-project" data-path="\/work\/another" aria-label="Remove Another project"/);
  assert.equal((html.match(/data-action="remove-project"/g) || []).length, 2);
  assert.ok(!html.includes('<script>alert(1)</script>'));
});

test("Dashboard does not render the add-project form", () => {
  const html = renderShell({ route: { tab: "dashboard", project: "" } });
  assert.ok(!html.includes('data-action="add-project"'));
});

test("Build empty state keeps the add-project form", () => {
  const html = renderShell({ route: { tab: "build", project: "" }, projects: [] });
  assert.match(html, /<form class="fa-app-add" data-action="add-project">/);
  assert.match(html, /No projects yet\./);
});

test("Build start card offers creating a project and finding existing projects", () => {
  const html = renderShell({ route: { tab: "build", project: "" }, projects: [] });
  assert.match(html, /<h1>Start something<\/h1>/);
  assert.match(html, /<form class="fa-app-create" data-action="create-project">/);
  assert.match(html, /name="name" placeholder="Name your project, for example My bakery site"/);
  assert.match(html, /aria-label="Project name" value=""/);
  assert.match(html, /<button type="submit" class="fa-app-primary">Create project<\/button>/);
  assert.match(html, /<button type="button" class="fa-app-secondary" data-action="find-projects">Find projects already on this computer<\/button>/);
  assert.ok(!html.includes("Open a project to start building"));
});

test("Creating and finding states disable and relabel the actions", () => {
  const html = renderShell({ creating: true, finding: true, newName: "My bakery site" });
  assert.match(html, /value="My bakery site"/);
  assert.match(html, /<button type="submit" class="fa-app-primary" disabled>Create project<\/button>/);
  assert.match(html, /<button type="button" class="fa-app-secondary" data-action="find-projects" disabled>Looking\.\.\.<\/button>/);
  const idle = renderShell();
  assert.match(idle, /<button type="submit" class="fa-app-primary">Create project<\/button>/);
  assert.match(idle, /Find projects already on this computer/);
});

test("Discovered projects show plain kinds, names, paths and Add buttons", () => {
  const found = [
    { path: "/work/git-project", name: "Git project", kind: "git" },
    { path: "/work/node-project", name: "Node project", kind: "node" },
    { path: "/work/python-project", name: "Python project", kind: "python" },
    { path: "/work/web-project", name: "Web project", kind: "web" },
    { path: "/work/other-project", name: "Other project", kind: "other" },
  ];
  const html = renderShell({ found });
  for (const label of ["Code project", "Website or app", "Python project", "Web page", "Project"]) {
    assert.match(html, new RegExp(`>${label}<`));
  }
  assert.match(html, /class="fa-app-found-name">Git project</);
  assert.match(html, /<small class="fa-app-found-path">\/work\/git-project<\/small>/);
  assert.match(html, /data-action="add-found" data-path="\/work\/git-project">Add<\/button>/);
  assert.equal((html.match(/data-action="add-found"/g) || []).length, found.length);
});

test("Names, paths and entered names with markup are escaped", () => {
  const name = '<img src=x onerror=alert(1)>';
  const path = '/work/"<script>alert(1)</script>&';
  const html = renderShell({
    found: [{ name, path, kind: 'web"><' }],
    newName: '"<&',
  });
  assert.match(html, /value="&quot;&lt;&amp;"/);
  assert.match(html, /class="fa-app-found-name">&lt;img src=x onerror=alert\(1\)&gt;</);
  assert.match(html, /data-path="\/work\/&quot;&lt;script&gt;alert\(1\)&lt;\/script&gt;&amp;"/);
  assert.match(html, /<small class="fa-app-found-path">\/work\/&quot;&lt;script&gt;alert\(1\)&lt;\/script&gt;&amp;<\/small>/);
  assert.ok(!html.includes("<script>alert(1)</script>"));
  assert.ok(!html.includes("<img src=x"));
});

test("A note with markup is escaped when nothing was found", () => {
  const html = renderShell({ found: [], findNote: 'No "projects" found & ready <yet>' });
  assert.match(html, /No &quot;projects&quot; found &amp; ready &lt;yet&gt;/);
  assert.ok(!html.includes("<yet>"));
});

test("Advanced path form is collapsed and New project button is available", () => {
  const html = renderShell({ addPath: '/work/"safe"' });
  assert.match(html, /<button type="button" class="fa-app-new-project" data-action="focus-new-project">New project<\/button>/);
  assert.match(html, /<details class="fa-app-advanced">\s*<summary>Add a folder by path \(advanced\)<\/summary>\s*<form class="fa-app-add" data-action="add-project">/);
  assert.match(html, /value="\/work\/&quot;safe&quot;"/);
  assert.ok(!/<details[^>]*\bopen\b/.test(html));
});

test("An empty discovery result shows the note", () => {
  const html = renderShell({ found: [], findNote: "No projects found yet." });
  assert.match(html, /<p class="fa-app-find-note">No projects found yet\.<\/p>/);
});

test("A selected project shows its own build chat", () => {
  const path = "/work/project";
  const html = renderShell({
    route: { tab: "build", project: path },
    projects: [{ name: "Example", path, exists: true }],
  });
  assert.match(html, /What should we build in Example\?/);
  assert.match(html, /<textarea[^>]*name="prompt"[^>]*><\/textarea>/);
  assert.match(html, /data-action="build-send"/);
  assert.ok(!html.includes("Start something"));
  assert.ok(!html.includes('data-action="create-project"'));
  assert.ok(!html.includes("arrives in the next step"));
});

// --- say what "Find projects" reads before it is pressed (consult on D5, 2026-11-28)
test("the start card says which folders Find projects looks in and that nothing is added until Add", () => {
  const html = renderShell({ route: {}, projects: [] });
  assert.match(html, /Desktop, Documents, Projects, code/);
  assert.match(html, /only reads folder names/i);
  assert.match(html, /nothing is added until you click Add/i);
});

test("the explanation is not shown once a project is selected", () => {
  const html = renderShell({ route: { tab: "build", project: "/work/a" }, projects: [{ name: "a", path: "/work/a" }] });
  assert.doesNotMatch(html, /only reads folder names/i);
});

test("the start card renders the setup checklist for none, some and all completed steps", () => {
  const steps = [
    { id: "project", label: "Add a project", done: false, hint: "Create a project first." },
    { id: "helper", label: "Connect an AI helper", done: false, hint: "Install one of: copilot" },
    { id: "build", label: "Ask for your first build", done: false, hint: "Send a message." },
  ];
  const none = renderShell({ setup: { steps, needs: [] } });
  assert.match(none, /<h2>Get started<\/h2>/);
  assert.equal((none.match(/fa-app-setup-step is-done/g) || []).length, 0);
  assert.equal((none.match(/fa-app-setup-hint/g) || []).length, 3);

  const some = renderShell({
    setup: { steps: [{ ...steps[0], label: "A project is added", done: true }, ...steps.slice(1)], needs: [] },
  });
  assert.match(some, /fa-app-setup-step is-done/);
  assert.match(some, /A project is added/);
  assert.equal((some.match(/fa-app-setup-hint/g) || []).length, 2);

  const all = renderShell({
    setup: {
      steps: steps.map((step) => ({
        ...step,
        label: step.id === "project" ? "A project is added" : step.label,
        done: true,
      })),
      needs: [],
    },
  });
  assert.equal((all.match(/fa-app-setup-step is-done/g) || []).length, 3);
  assert.match(all, /A project is added/);
  assert.doesNotMatch(all, /fa-app-setup-hint/);
});

test("the header says No project selected when empty, Choose a project when added, and the project name when open", () => {
  const empty = renderShell({ route: { tab: "build", project: "" }, projects: [] });
  assert.match(empty, /<strong class="fa-app-project-title">No project selected<\/strong>/);

  const added = renderShell({
    route: { tab: "build", project: "" },
    projects: [{ name: "Example", path: projectPath, exists: true }],
  });
  assert.match(added, /<strong class="fa-app-project-title">Choose a project<\/strong>/);
  assert.doesNotMatch(added, /No project selected/);

  const opened = renderShell({
    route: { tab: "build", project: projectPath },
    projects: [{ name: "Example", path: projectPath, exists: true }],
  });
  assert.match(opened, /<strong class="fa-app-project-title">Example<\/strong>/);
});

test("setup checklist text and hints are escaped", () => {
  const html = renderShell({
    setup: {
      steps: [{ id: "project", label: '<img src=x onerror="bad">', done: false, hint: "Do <this> & that" }],
      needs: [],
    },
  });
  assert.match(html, /&lt;img src=x onerror=&quot;bad&quot;&gt;/);
  assert.match(html, /Do &lt;this&gt; &amp; that/);
  assert.doesNotMatch(html, /<img src=x/);
});

test("setup needs render as a card before the start form and a slim strip above selected-project chat", () => {
  const setup = {
    steps: [],
    needs: [{ id: "signin:copilot", kind: "signin", label: "Copilot needs you to sign in", how: "Open a terminal and run copilot once." }],
  };
  const empty = renderShell({ setup });
  assert.match(empty, /<h2>Needs you<\/h2>/);
  assert.match(empty, /Copilot needs you to sign in/);
  assert.ok(empty.indexOf("Needs you") < empty.indexOf('data-action="create-project"'));

  const selected = renderShell({
    route: { tab: "build", project: projectPath },
    projects: [{ name: "Example", path: projectPath }],
    setup,
  });
  assert.match(selected, /class="fa-app-needs fa-app-needs--strip"/);
  assert.ok(selected.indexOf("Needs you") < selected.indexOf("What should we build"));
  assert.doesNotMatch(selected, /<h2>Get started<\/h2>/);
});

test("null setup leaves the existing start and selected-project panels unchanged", () => {
  const empty = renderShell({ setup: null });
  assert.doesNotMatch(empty, /Get started|Needs you/);
  assert.match(empty, /<h1>Start something<\/h1>/);
  const selected = renderShell({
    route: { tab: "build", project: projectPath },
    projects: [{ name: "Example", path: projectPath }],
    setup: null,
  });
  assert.doesNotMatch(selected, /Get started|Needs you/);
  assert.match(selected, /What should we build in Example\?/);
});

test("the quota strip shows only figures that were measured", () => {
  const quotas = {
    ok: true,
    gpu: { remaining_minutes: 42.4 },
    spend: { usd: 0.5, cap: 20 },
    pools: [
      { id: "copilot", measured: true, remaining_pct: 61.2 },
      { id: "antigravity_claude", measured: false, remaining_pct: null },
    ],
  };
  assert.deepEqual(quotaParts(quotas), [
    "Computer time: 42 min left today",
    "Spent $0.50 of $20.00 this month",
    "copilot: 61% left",
  ]);
  assert.deepEqual(quotaParts(null), []);
  assert.deepEqual(quotaParts({ ok: false }), []);
  assert.match(renderShell({ route: { tab: "build", project: "" }, quotas }), /fa-app-quotas/);
  assert.doesNotMatch(renderShell({ route: { tab: "build", project: "" } }), /fa-app-quotas/);
});

test("allowances are on the Dashboard, not in the short line at the top, and as text", () => {
  const quotas = { ok: true, gpu: { remaining_minutes: 90 }, allowance: { ok: true, rows: [
    { name: "Copilot <b>", used_percent: 100, window: "Premium", resets_at: "2027-01-01T00:00:00+00:00", old: false, problem: "", unlimited: false },
    { name: "Claude", used_percent: null, window: "", resets_at: "", old: false, problem: "sign in again", unlimited: false },
    { name: "Cursor", used_percent: null, window: "", resets_at: "", old: false, problem: "", unlimited: true },
  ] } };
  const html = renderShell({ route: { tab: "dashboard", project: "" }, dashboardData: { bootstrap: {} }, quotas });
  assert.match(html, /Copilot &lt;b&gt;: 100% used \(Premium\), resets 2027-01-01/);
  assert.match(html, /Claude: sign in again/);
  assert.match(html, /Cursor: no limit/);
  assert.doesNotMatch(html.match(/<span class="fa-app-quotas"[\s\S]*?<\/span>/)[0], /Copilot/);
  const off = renderShell({ route: { tab: "dashboard", project: "" }, dashboardData: { bootstrap: {} }, quotas: { ...quotas, allowance: { ok: false, reason: "off", rows: [] } } });
  assert.doesNotMatch(off, /Copilot/);
});
