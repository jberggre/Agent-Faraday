import test from "node:test";
import assert from "node:assert/strict";

import { appRouteHash, parseAppRoute, quotaParts, renderShell, formatRemaining } from "../app-shell.js";

const projectPath = "/work/project";

test("parses each App route", () => {
  assert.deepEqual(parseAppRoute("#/build"), { tab: "build", project: "" });
  assert.deepEqual(parseAppRoute("#/build/%2Fhome%2Fowner%2Fproject"), {
    tab: "build",
    project: "/home/owner/project",
  });
  assert.deepEqual(parseAppRoute("#/dashboard"), { tab: "dashboard", project: "", section: "overview" });
  assert.deepEqual(parseAppRoute("#/connections"), { tab: "connections", project: "" });
  assert.deepEqual(parseAppRoute("#/addons"), { tab: "connections", project: "" });
});

test("connections route round-trips through appRouteHash and parseAppRoute", () => {
  const hash = appRouteHash({ tab: "addons" });
  assert.equal(hash, "#/connections");
  assert.deepEqual(parseAppRoute(hash), { tab: "connections", project: "" });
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

test("renderShell marks the active sidebar navigation destination", () => {
  const connections = renderShell({ route: { tab: "connections", project: "" } });
  assert.match(connections, /class="fa-sidebar-nav-btn is-active" data-action="open-connections"/);

  const build = renderShell({
    route: { tab: "build", project: "/work/project" },
    projects: [{ name: "Project", path: "/work/project", exists: true }],
  });
  assert.doesNotMatch(build, /open-connections"[^>]*is-active/);
  assert.match(build, /class="fa-app-project is-active" data-project-path="\/work\/project"/);
});

test("Connections hub renders AI Assistants, Apps & Tools mount, and progressive Developer & MCP tab", () => {
  const hiddenDev = renderShell({
    route: { tab: "connections", project: "" },
    connectionsTab: "developer",
    setup: { experience_level: "never_coded" },
    showDevTools: false,
  });
  assert.match(hiddenDev, /fa-connections-hub/);
  assert.doesNotMatch(hiddenDev, /id="fa-app-services-mount"/);

  const tools = renderShell({
    route: { tab: "connections", project: "" },
    connectionsTab: "tools",
  });
  assert.match(tools, /id="fa-app-addons"/);

  const dev = renderShell({
    route: { tab: "connections", project: "" },
    connectionsTab: "developer",
    showDevTools: true,
    marketState: { found: [{ name: "sample-skill", description: "Skill desc", source: "faraday", ok: true }], enabled: [] },
  });
  assert.match(dev, /id="fa-app-directories"/);
  assert.match(dev, /class="fa-market"/);
  assert.match(dev, /sample-skill/);
  assert.match(dev, /id="fa-app-services-mount"/);
  assert.ok(dev.indexOf('href="/faraday/live.html"') > -1);
});

test("Settings modal opens natively with no iframe for usage and safety", () => {
  const html = renderShell({ activeModal: "settings", settingsTab: "usage" });
  assert.match(html, /fa-settings-modal/);
  assert.ok(!html.includes("<iframe"));
  assert.match(html, /Quotas &amp; computer time/);
});

test("Settings modal renders Usage stats, allowances, and redacts secret keys in Safety", () => {
  const dashboardData = {
    bootstrap: { version: "1.2", counts: { open_approvals: 2, runs: 3, conversations: 4 } },
    plugins: [{ id: "<b>x</b>", status: "ok" }],
    settings: { theme: "calm", api_token: "hunter2" },
  };
  const usage = renderShell({ activeModal: "settings", settingsTab: "usage", dashboardData, quotas: { ok: true, spend: { usd: 1, cap: 5 } } });
  assert.match(usage, /Quotas &amp; computer time/);
  assert.match(usage, /3 runs · 4 conversations/);
  assert.match(usage, /\$1\.00 of \$5\.00 this month/);

  const safety = renderShell({ activeModal: "settings", settingsTab: "safety", dashboardData });
  assert.match(safety, /theme/);
  assert.ok(!safety.includes("hunter2"));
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
  assert.match(html, /missing/);
});

test("status indicator handles normal, zero and missing budget calmly", () => {
  const render = (status) => renderShell({ route: { tab: "build", project: "" }, status });
  assert.match(render({ remaining: 18.7 }), /18 min left/);
  assert.match(render({ remaining: 0 }), /0 min left/);
  // Before the first answer it is still checking; after a failed check it says so.
  assert.match(render(null), />Checking</);
  assert.doesNotMatch(render(null), />Ready</);
  const failed = renderShell({ route: { tab: "build", project: "" }, status: null, errors: { status: "Faraday is not answering" } });
  assert.match(failed, />Unavailable</);
});

test("formatRemaining shows hours+minutes for large values and minutes only under an hour", () => {
  assert.equal(formatRemaining(1439), "23 h 59 min left");
  assert.equal(formatRemaining(60), "1 h left");
  assert.equal(formatRemaining(45), "45 min left");
  assert.equal(formatRemaining(0), "0 min left");
});

test("Import modal renders the add-project form and sidebar renders a safely escaped Remove control", () => {
  const path = '/work/"<script>alert(1)</script>';
  const html = renderShell({
    route: { tab: "build", project: "" },
    activeModal: "import",
    projects: [
      { name: "Example", path, exists: true },
      { name: "Another project", path: "/work/another", exists: true },
    ],
  });
  assert.match(html, /<form class="fa-app-add" data-action="add-project">/);
  assert.match(html, /name="path" placeholder="\/path\/to\/your\/project" autocomplete="off" aria-label="Project folder path"/);
  assert.match(html, /<button type="submit"[^>]*>Add<\/button>/);
  assert.match(html, /data-action="remove-project" data-path="\/work\/&quot;&lt;script&gt;alert\(1\)&lt;\/script&gt;" aria-label="Remove Example"/);
  assert.match(html, /data-action="remove-project" data-path="\/work\/another" aria-label="Remove Another project"/);
  assert.equal((html.match(/data-action="remove-project"/g) || []).length, 2);
  assert.ok(!html.includes('<script>alert(1)</script>'));
});

test("Connections route without modal does not render the add-project form", () => {
  const html = renderShell({ route: { tab: "connections", project: "" } });
  assert.ok(!html.includes('data-action="add-project"'));
});

test("Build empty state stays prompt-first and starts a chat, not a project", () => {
  const html = renderShell({ route: { tab: "build", project: "" }, projects: [] });
  // A message on the landing page starts a chat; it no longer creates a project folder.
  assert.doesNotMatch(html, /create your first project automatically/);
  assert.match(html, /No projects yet\./);
  assert.match(html, /What would you like to build today\?/);
  assert.match(html, /data-action="build-send"/);
  assert.ok(!html.includes('data-action="add-project"'));
});

test("Import modal offers creating a project and scanning existing projects", () => {
  const html = renderShell({ route: { tab: "build", project: "" }, activeModal: "import", projects: [] });
  assert.match(html, /New or import project/);
  assert.match(html, /<form class="fa-settings-group" data-action="create-project">/);
  assert.match(html, /name="name" placeholder="Name your project, e\.g\. My bakery site"/);
  assert.match(html, /value=""/);
  assert.match(html, /<button type="submit" class="fa-app-primary">Create project<\/button>/);
  assert.match(html, /data-action="find-projects">Scan folders<\/button>/);
});

test("Creating and finding states disable and relabel actions in Import modal", () => {
  const html = renderShell({ activeModal: "import", creating: true, finding: true, newName: "My bakery site" });
  assert.match(html, /value="My bakery site"/);
  assert.match(html, /<button type="submit" class="fa-app-primary" disabled>Create project<\/button>/);
  assert.match(html, /data-action="find-projects" disabled>Looking…<\/button>/);
  const idle = renderShell({ activeModal: "import" });
  assert.match(idle, /<button type="submit" class="fa-app-primary">Create project<\/button>/);
  assert.match(idle, /Scan folders/);
});

test("Discovered projects show plain kinds, names, paths and Add buttons", () => {
  const found = [
    { path: "/work/git-project", name: "Git project", kind: "git" },
    { path: "/work/node-project", name: "Node project", kind: "node" },
    { path: "/work/python-project", name: "Python project", kind: "python" },
    { path: "/work/web-project", name: "Web project", kind: "web" },
    { path: "/work/other-project", name: "Other project", kind: "other" },
  ];
  const html = renderShell({ activeModal: "import", found });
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
    activeModal: "import",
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
  const html = renderShell({ activeModal: "import", found: [], findNote: 'No "projects" found & ready <yet>' });
  assert.match(html, /No &quot;projects&quot; found &amp; ready &lt;yet&gt;/);
  assert.ok(!html.includes("<yet>"));
});

test("Advanced path form is collapsed inside Import modal", () => {
  const html = renderShell({ activeModal: "import", addPath: '/work/"safe"' });
  assert.match(html, /<details class="fa-app-advanced">\s*<summary>Add a folder by path \(advanced\)<\/summary>\s*<form class="fa-app-add" data-action="add-project">/);
  assert.match(html, /value="\/work\/&quot;safe&quot;"/);
  assert.ok(!/<details[^>]*\bopen\b/.test(html));
});

test("An empty discovery result shows the note", () => {
  const html = renderShell({ activeModal: "import", found: [], findNote: "No projects found yet." });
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
  assert.ok(!html.includes("New or import project"));
  assert.ok(!html.includes('data-action="create-project"'));
});

test("the Import modal explains which folders Scan folders reads before running", () => {
  const html = renderShell({ route: {}, projects: [], activeModal: "import" });
  assert.match(html, /Desktop, Documents, Projects, and code folders/i);
  assert.match(html, /nothing is added until you click Add/i);
});

test("the header shows Faraday when no project is selected and the project name when open", () => {
  const empty = renderShell({ route: { tab: "build", project: "" }, projects: [] });
  assert.match(empty, /<strong class="fa-app-project-title">Faraday<\/strong>/);

  const opened = renderShell({
    route: { tab: "build", project: projectPath },
    projects: [{ name: "Example", path: projectPath, exists: true }],
  });
  assert.match(opened, /<strong class="fa-app-project-title">Example<\/strong>/);
});

test("setup needs render calmly and escape labels", () => {
  const setup = {
    steps: [],
    needs: [{ id: "signin:copilot", kind: "signin", label: 'Copilot <script>needs</script> you', how: "Run copilot & sign in." }],
  };
  const empty = renderShell({ setup });
  assert.match(empty, /Copilot &lt;script&gt;needs&lt;\/script&gt; you/);
  assert.match(empty, /Run copilot &amp; sign in\./);
  assert.ok(!empty.includes("<script>needs</script>"));

  const selected = renderShell({
    route: { tab: "build", project: projectPath },
    projects: [{ name: "Example", path: projectPath }],
    setup,
  });
  assert.match(selected, /Open Connections/);
});

test("null setup leaves the landing and selected-project panels unchanged", () => {
  const empty = renderShell({ setup: null });
  assert.doesNotMatch(empty, /Open Connections</);
  assert.match(empty, /What would you like to build today\?/);
  const selected = renderShell({
    route: { tab: "build", project: projectPath },
    projects: [{ name: "Example", path: projectPath }],
    setup: null,
  });
  assert.match(selected, /What should we build in Example\?/);
});

test("quotaParts formats measured figures and omits unmeasured pools", () => {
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
    "Monthly spend: $0.50 of $20.00 this month",
    "copilot: 61% left",
  ].map((s) => s.replace("Monthly spend: ", "Spent ")));
  assert.deepEqual(quotaParts(null), []);
  assert.deepEqual(quotaParts({ ok: false }), []);
});

test("allowances are rendered inside Settings Usage, not leaked into the topbar status dot, and escape HTML", () => {
  const quotas = {
    ok: true,
    gpu: { remaining_minutes: 90 },
    allowance: {
      ok: true,
      rows: [
        { name: "Copilot <b>", used_percent: 100, window: "Premium", resets_at: "2027-01-01T00:00:00+00:00", old: false, problem: "", unlimited: false },
        { name: "Claude", used_percent: null, window: "", resets_at: "", old: false, problem: "sign in again", unlimited: false },
        { name: "Cursor", used_percent: null, window: "", resets_at: "", old: false, problem: "", unlimited: true },
      ],
    },
  };
  const html = renderShell({ activeModal: "settings", settingsTab: "usage", dashboardData: { bootstrap: {} }, quotas });
  assert.match(html, /<strong>Copilot &lt;b&gt;<\/strong>\s*<span>100% used \(Premium\), resets 2027-01-01<\/span>/);
  assert.match(html, /<strong>Claude<\/strong>\s*<span>sign in again<\/span>/);
  assert.match(html, /<strong>Cursor<\/strong>\s*<span>no limit<\/span>/);
  const topbar = html.match(/<header class="fa-app-topbar">[\s\S]*?<\/header>/)[0];
  assert.doesNotMatch(topbar, /Copilot/);
  const off = renderShell({
    activeModal: "settings",
    settingsTab: "usage",
    dashboardData: { bootstrap: {} },
    quotas: { ...quotas, allowance: { ok: false, reason: "off", rows: [] } },
  });
  assert.doesNotMatch(off, /Copilot/);
});

test("dashboard sections round-trip, and the old automations link lands in the Dashboard", () => {
  for (const section of ["overview", "deploy", "automations", "system", "usage"]) {
    const route = { tab: "dashboard", project: "", section };
    assert.deepEqual(parseAppRoute(appRouteHash(route)), route, section);
  }
  assert.equal(appRouteHash({ tab: "dashboard" }), "#/dashboard");
  assert.deepEqual(parseAppRoute("#/automations"), { tab: "dashboard", project: "", section: "automations" });
});

test("the Dashboard has its own menu and no project list", () => {
  const html = renderShell({ route: { tab: "dashboard", project: "", section: "system" }, projects: [{ path: "/p/shop", name: "Shop" }] });
  assert.match(html, /data-action="go-home">(?:(?!<\/button>)[\s\S])*Back to the App<\/button>/);
  for (const section of ["overview", "deploy", "automations", "system", "usage"]) {
    assert.match(html, new RegExp(`data-action="dashboard-section" data-section="${section}"`));
  }
  assert.match(html, /class="fa-sidebar-nav-btn is-active" data-action="dashboard-section" data-section="system"/);
  assert.doesNotMatch(html, /fa-project-list/);
  assert.doesNotMatch(html, /Shop/);
});

test("the App's own menu keeps building things and points to the Dashboard for the rest", () => {
  const html = renderShell({ route: { tab: "build", project: "" } });
  assert.match(html, /data-action="open-dashboard"/);
  assert.match(html, /data-action="open-connections"/);
  assert.match(html, /data-action="open-settings"/);
  assert.match(html, /fa-project-list/);
  assert.doesNotMatch(html, /data-action="open-automations"/);
  assert.doesNotMatch(html, /fa-sidebar-nav-btn" data-action="open-usage"/);
});

test("each Dashboard section shows its own page", () => {
  const rows = [{ name: "daily-reflection", unit: "u", description: "d", enabled: true, cadence: { tier: "daily_light", at: "06:30" } }];
  const shell = (section, extra = {}) => renderShell({ route: { tab: "dashboard", project: "", section }, ...extra });
  assert.match(shell("automations", { automationsData: { rows } }), /class="fa-auto-page"/);
  assert.match(shell("automations", { automationsError: "Faraday is not answering" }), /Faraday is not answering/);
  assert.match(shell("deploy"), /class="fa-devices"/);
  assert.match(shell("usage", { dashboardData: { bootstrap: {} } }), /Quotas &amp; computer time/);
  assert.match(shell("overview"), /fa-dash-overview/);
  assert.match(shell("system"), /fa-dash-system/);
  assert.doesNotMatch(shell("overview"), /fa-settings-modal/);
});

test("Preview & files drawer uses plain labels, routes Plugins to Dashboard, and hides setup banner on Connections", () => {
  const app = renderShell({
    route: { tab: "build", project: projectPath },
    projects: [{ path: projectPath, name: "Example", exists: true }],
    drawerOpen: true,
    sideTab: "preview",
  });
  assert.match(app, />[^<]*Preview &amp; files/);
  assert.match(app, /data-side="preview"[^>]*>Preview<\/button>/);
  assert.match(app, /data-action="dashboard-section" data-section="plugins"/);
  assert.doesNotMatch(app, /Subagents|Background Tasks/);

  const connections = renderShell({
    route: { tab: "connections", project: "" },
    setup: { needs: [{ id: "signin:copilot", label: "Copilot needs you", how: "Sign in." }] },
  });
  assert.doesNotMatch(connections, /Copilot needs you/);
});
