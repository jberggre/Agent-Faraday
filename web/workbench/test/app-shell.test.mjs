import test from "node:test";
import assert from "node:assert/strict";

import { appRouteHash, parseAppRoute, renderShell } from "../app-shell.js";

test("parses each App route", () => {
  assert.deepEqual(parseAppRoute("#/build"), { tab: "build", project: "" });
  assert.deepEqual(parseAppRoute("#/build/%2Fhome%2Fowner%2Fproject"), {
    tab: "build",
    project: "/home/owner/project",
  });
  assert.deepEqual(parseAppRoute("#/dashboard"), { tab: "dashboard", project: "" });
});

test("empty, unknown and malformed App routes fall back to Build", () => {
  for (const hash of ["", "#", "#/unknown", "#/dashboard/extra", "#/build/%", "#/build/%E0%A4%A"]) {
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
});

test("dashboard renders the existing page in a restricted iframe", () => {
  const html = renderShell({ route: { tab: "dashboard", project: "" } });
  assert.match(html, /<iframe[^>]+src="\/faraday\/"[^>]+title="Dashboard"[^>]+sandbox="allow-scripts allow-same-origin allow-forms allow-popups"/);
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
