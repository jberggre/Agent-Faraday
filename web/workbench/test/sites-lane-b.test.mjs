import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

import { renderDashboardOverview } from "../views/dashboard.js";
import { renderSiteStudioModal } from "../components/site-studio.js";

const read = (name) => readFileSync(new URL(`../${name}`, import.meta.url), "utf8");

const site = {
  id: "s1",
  name: "Prickly 3D Main",
  folder: "prickly-3d-main",
  kind: "hosted-site",
  path: "/home/o/prickly-3d-main",
  dev_server: { command: "npm run dev" },
  repo: { is_git: true, branch: "main", dirty: false, changes: 0 },
  serve: { live: true, local_url: "http://127.0.0.1:8123/", http_status: 200 },
};

test("a card has a Rename button that is not the card's own open action", () => {
  const html = renderDashboardOverview({ sitesData: { sites: [site] } });
  assert.match(html, /<button[^>]*data-action="site-rename"[^>]*data-site-path="\/home\/o\/prickly-3d-main"/);
});

test("renaming shows an input with the current name and save and cancel, and says the folder is kept", () => {
  const html = renderDashboardOverview({ sitesData: { sites: [site] }, siteRename: { path: site.path, value: "Web app" } });
  assert.match(html, /<input[^>]*data-site-rename-input[^>]*value="Web app"/);
  assert.match(html, /data-action="site-rename-save"/);
  assert.match(html, /data-action="site-rename-cancel"/);
  assert.match(html, /folder is not renamed/i);
});

test("a card shows the display name and the folder it lives in", () => {
  const html = renderDashboardOverview({ sitesData: { sites: [{ ...site, name: "Web app", label: "Web app" }] } });
  assert.match(html, /<strong>Web app<\/strong>/);
  assert.match(html, /prickly-3d-main/);
});

const studio = (extra = {}) => ({
  project: site.path,
  name: site.name,
  site,
  mode: "design",
  viewport: "desktop",
  found: false,
  devServer: { command: "npm run dev" },
  history: [],
  ...extra,
});

test("a locally hosted site shows its live page in a sandboxed frame instead of a blank canvas", () => {
  const html = renderSiteStudioModal(studio({ live: { found: true, html: "<h1>Prickly</h1>" } }));
  assert.match(html, /<iframe[^>]*id="fa-studio-live"[^>]*sandbox="allow-scripts"[^>]*srcdoc="&lt;h1&gt;Prickly&lt;\/h1&gt;"/);
  assert.doesNotMatch(html, /allow-same-origin/);
});

test("when there is no page to show the reason is written out, not left blank", () => {
  const html = renderSiteStudioModal(studio({ live: { found: false, reason: "no_server", note: "Faraday Public has no web server running or declared." } }));
  assert.match(html, /Faraday Public has no web server/);
  assert.doesNotMatch(html, /<iframe[^>]*fa-studio-live/);
});

test("the studio offers a staging branch and says the live site is unchanged", () => {
  const html = renderSiteStudioModal(studio({ found: true, html: "<p>x</p>", css: "", stage: { active: false } }));
  assert.match(html, /data-action="studio-stage-start"/);
  assert.match(html, /staging branch/i);
});

test("while staging, saves go to the branch and Review and merge is offered", () => {
  const html = renderSiteStudioModal(studio({ found: true, html: "<p>x</p>", css: "", stage: { active: true, branch: "faraday/conv-staging" } }));
  assert.match(html, /faraday\/conv-staging/);
  assert.match(html, /data-action="studio-stage-review"/);
  assert.match(html, /live site is not changed/i);
});

test("the merge panel shows the diff first and offers one-click merge with confirmation; it never says push", () => {
  const html = renderSiteStudioModal(studio({
    found: true, html: "<p>x</p>", css: "",
    stage: { active: true, branch: "faraday/conv-staging", review: { files: ["index.html"], diff: "+<h1>New</h1>", digest: "abc" } },
  }));
  assert.match(html, /\+&lt;h1&gt;New&lt;\/h1&gt;/);
  assert.match(html, /data-action="studio-stage-merge"/);
  assert.doesNotMatch(html, /id="fa-studio-merge-confirm"/);
  assert.match(html, /Nothing is pushed/);
  assert.doesNotMatch(html, /Push live/i);
});

test("app-main saves to staging, loads the live page and asks to confirm before merging", () => {
  const main = read("app-main.js");
  assert.match(main, /staging: true/);
  assert.match(main, /\/workbench\/sites\/live/);
  assert.match(main, /\/workbench\/sites\/rename/);
  const merge = main.slice(main.indexOf('else if (action === "merge")'));
  assert.match(merge.slice(0, 700), /confirm\(/);
  assert.match(merge.slice(0, 700), /confirm:\s*true/);
});
