import test from "node:test";
import assert from "node:assert/strict";
import {
  renderCommandDashboard,
  filterDashboardProjects,
  summarizeCommandCenter,
} from "../views/command-dashboard.js";

const project = (over = {}) => ({
  path: "/home/o/shop",
  name: "Shop site",
  exists: true,
  added_at: "2026-11-01T10:00:00+00:00",
  last_opened_at: "2026-12-01T09:00:00+00:00",
  ...over,
});
const two = [project(), project({ path: "/home/o/blog", name: "Blog", kind: "node" })];

test("the dashboard lists every project with a Builder button", () => {
  const html = renderCommandDashboard({ projects: two });
  assert.match(html, /Shop site/);
  assert.match(html, /Blog/);
  assert.equal(html.split('data-action="dashboard-open-builder"').length - 1, 2);
  assert.match(html, /data-path="\/home\/o\/shop"/);
  assert.match(html, /Command Center/);
});

test("search narrows the cards", () => {
  const blog = filterDashboardProjects(two, { query: "blog" });
  assert.equal(blog.length, 1);
  assert.equal(blog[0].name, "Blog");
  assert.equal(filterDashboardProjects(two, { query: "SHOP" })[0].name, "Shop site");
  assert.deepEqual(filterDashboardProjects(two, { query: "zzz" }), []);
  const html = renderCommandDashboard({ projects: two, query: "blog" });
  assert.match(html, /Blog/);
  assert.doesNotMatch(html, /Shop site/);
  assert.match(html, /value="blog"/);
});

test("the Websites and Web Apps filters narrow by kind", () => {
  const kinds = [
    project({ name: "A", kind: "website" }),
    project({ path: "/b", name: "B", kind: "node" }),
    project({ path: "/c", name: "C", kind: "web" }),
  ];
  assert.deepEqual(
    filterDashboardProjects(kinds, { filter: "website" }).map((p) => p.name),
    ["A", "C"],
  );
  assert.deepEqual(
    filterDashboardProjects(kinds, { filter: "webapp" }).map((p) => p.name),
    ["B"],
  );
  assert.equal(filterDashboardProjects(kinds, { filter: "all" }).length, 3);
  assert.match(
    renderCommandDashboard({ projects: kinds, filter: "webapp" }),
    /data-filter="webapp"[^>]*aria-pressed="true"/,
  );
  assert.doesNotMatch(
    renderCommandDashboard({ projects: [project()] }),
    /data-action="dashboard-filter"/,
  );
});

test("no Stop, Live URL, ZIP, Logs or request counts are shown", () => {
  const html = renderCommandDashboard({ projects: two });
  assert.doesNotMatch(html, /app-runtime/);
  assert.doesNotMatch(html, /dashboard-toggle-logs/);
  assert.doesNotMatch(html, /\/apps\//);
  assert.doesNotMatch(html, /Live Requests/);
  assert.doesNotMatch(html, /Live URL/);
  assert.doesNotMatch(html, /ZIP/);
  assert.doesNotMatch(html, /Stop/);
  assert.doesNotMatch(html, /Logs/);
  assert.doesNotMatch(html, /dashboard-open-code/);
  assert.doesNotMatch(html, /Running/);
});

test("no projects shows Add project", () => {
  const html = renderCommandDashboard({ projects: [] });
  assert.match(html, /No projects yet/);
  assert.ok(html.includes("Add project"));
  assert.ok(html.includes('data-action="open-import-modal"'));
  assert.doesNotMatch(html, /fa-cmd-grid/);
});

test("a missing folder says so", () => {
  const html = renderCommandDashboard({ projects: [project({ exists: false })] });
  assert.match(html, /Folder missing/);
  assert.match(html, /data-action="dashboard-open-builder"/);
});

test("the counts come from the lists", () => {
  const summary = summarizeCommandCenter({
    projects: two,
    automations: { rows: [{ enabled: true }, { enabled: false }, {}] },
    timeLeftLabel: "23 h 58 min left",
  });
  assert.deepEqual(summary, {
    projects: 2,
    activeAutomations: 2,
    totalAutomations: 3,
    timeLeftLabel: "23 h 58 min left",
  });

  const none = summarizeCommandCenter({ projects: two, automations: null });
  assert.equal(none.activeAutomations, null);
  assert.equal(none.totalAutomations, null);

  const html = renderCommandDashboard({
    projects: two,
    automations: { rows: [{ enabled: true }, { enabled: false }, {}] },
    timeLeftLabel: "23 h 58 min left",
  });
  assert.match(html, /2 \/ 3/);
  assert.match(html, /23 h 58 min left/);

  const noAuto = renderCommandDashboard({
    projects: two,
    automations: null,
    timeLeftLabel: "23 h 58 min left",
  });
  assert.match(noAuto, /—/);
});

test("names are escaped", () => {
  const html = renderCommandDashboard({ projects: [project({ name: "<img src=x>" })] });
  assert.doesNotMatch(html, /<img src=x>/);
  assert.match(html, /&lt;img/);
});

test("no matches offers Show all", () => {
  const html = renderCommandDashboard({ projects: two, query: "zzz" });
  assert.match(html, /No matching projects/);
  assert.match(html, /data-filter="all"/);
});
