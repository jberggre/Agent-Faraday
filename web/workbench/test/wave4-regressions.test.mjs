import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

import { renderSettingsModal } from "../components/settings-modal.js";
import { renderStandingGrants } from "../components/approval.js";
import { applyRunEvent, renderApprovalCard, renderBuildPanel, turnFromRun } from "../app-chat.js";
import { renderShell, shellProps } from "../app-shell.js";

const read = (rel) => readFileSync(new URL(`../${rel}`, import.meta.url), "utf8");

test("Settings -> Safety renders Faraday Box card with rungs, profile switcher, receipts, and escaping", () => {
  const html = renderSettingsModal({
    settingsTab: "safety",
    boxStatus: {
      enabled: true,
      profile: "balanced",
      shim_latency_ms: 14.2,
      tools: [
        { id: "claude", name: "claude", rung: "enforced" },
        { id: "agy", name: "agy", rung: "ask_first" },
        { id: "codex", name: "codex", rung: "manual_setup" },
        { id: "cursor", name: "cursor", rung: "off" },
      ],
      doctor: {
        checks: [{ name: "shim_path", ok: true, detail: "Shim active" }],
      },
      recent_receipts: [
        {
          tool: "claude",
          decision: "allowed",
          summary: 'read <script>alert(1)</script> "notes.txt"',
          timestamp: "2026-12-13T18:00:00Z",
        },
      ],
    },
    dashboardData: { settings: {}, settingsSchema: { sections: [] } },
  });

  assert.match(html, /Faraday Box/);
  assert.match(html, /class="fa-app-pill fa-app-pill--ok">Protected</);
  assert.match(html, /class="fa-box-rungs"/);
  assert.match(html, /claude[\s\S]*?>Enforced</);
  assert.match(html, /agy[\s\S]*?>Ask first</);
  assert.match(html, /codex[\s\S]*?>Manual setup</);
  assert.match(html, /cursor[\s\S]*?>Off</);

  assert.match(html, /class="fa-box-profiles"/);
  assert.match(html, /data-action="box-set-profile" data-profile="strict"[^>]*>Strict</);
  assert.match(html, /class="fa-box-profile-btn is-active" aria-pressed="true" data-action="box-set-profile" data-profile="balanced"[^>]*>Balanced</);
  assert.match(html, /data-action="box-set-profile" data-profile="audit"[^>]*>Audit</);

  assert.match(html, /<details class="fa-settings-details">\s*<summary>Health checks &amp; recent receipts<\/summary>/);
  assert.match(html, /Shim latency: <code>14 ms<\/code>/);
  assert.match(html, /shim_path/);
  assert.match(html, /class="fa-box-receipts"/);
  assert.match(html, /&lt;script&gt;alert\(1\)&lt;\/script&gt; &quot;notes\.txt&quot;/);
  assert.doesNotMatch(html, /<script>alert\(1\)<\/script>/);
});

test("Settings -> Safety Faraday Box card renders loading, error retry, off, and unavailable fallbacks", () => {
  const loadingHtml = renderSettingsModal({
    settingsTab: "safety",
    boxLoading: true,
  });
  assert.match(loadingHtml, /Checking Faraday Box protection/);

  const errorHtml = renderSettingsModal({
    settingsTab: "safety",
    boxError: 'Daemon unreachable <img src=x>',
  });
  assert.match(errorHtml, /Daemon unreachable &lt;img src=x&gt;/);
  assert.match(errorHtml, /data-action="box-refresh"[^>]*>Retry</);
  assert.doesNotMatch(errorHtml, /<img src=x>/);

  const offHtml = renderSettingsModal({
    settingsTab: "safety",
    boxStatus: { enabled: false, profile: "audit", tools: {} },
  });
  assert.match(offHtml, /class="fa-app-pill fa-app-pill--muted">Off</);
  assert.match(offHtml, /Faraday Box protection is currently off/);

  const unavailHtml = renderSettingsModal({
    settingsTab: "safety",
    boxStatus: null,
  });
  assert.match(unavailHtml, /class="fa-app-pill fa-app-pill--bad">Unavailable</);
});

test("renderShell and shellProps forward box state and standingGrants to Settings -> Safety", () => {
  const props = shellProps({
    activeModal: "settings",
    settingsTab: "safety",
    boxStatus: { enabled: true, profile: "strict", tools: { claude: "enforced" } },
    boxNotice: "Faraday Box profile set to Strict.",
    standingGrants: [{ id: "g-1", action_kind: "email_send", recipient: "alice@example.com", created_at: "2026-12-13" }],
  });
  const html = renderShell(props);
  assert.match(html, /Protected/);
  assert.match(html, /Faraday Box profile set to Strict\./);
  assert.match(html, /Remembered approvals/);
  assert.match(html, /data-action="revoke-standing-grant" data-grant-id="g-1"/);
});

test("renderStandingGrants always wraps in .fa-settings-group and renders revoke buttons", () => {
  const emptyHtml = renderStandingGrants([]);
  assert.match(emptyHtml, /^<section class="fa-settings-group">\s*<h3>Remembered approvals<\/h3>/);
  assert.match(emptyHtml, /No remembered approvals yet\./);
  assert.match(emptyHtml, /<\/section>$/);

  const filledHtml = renderStandingGrants([
    { id: 'id-"1"', action_kind: "email_send", recipient: 'bob@example.com<script>', created_at: "today" },
  ]);
  assert.match(filledHtml, /<section class="fa-settings-group">\s*<h3>Remembered approvals<\/h3>/);
  assert.match(filledHtml, /data-action="revoke-standing-grant" data-grant-id="id-&quot;1&quot;"/);
  assert.match(filledHtml, /bob@example\.com&lt;script&gt;/);
  assert.doesNotMatch(filledHtml, /<script>/);
});

test("modals.css defines Faraday Box styles using valid theme tokens", () => {
  const modalsCss = read("styles/modals.css");
  for (const cls of [".fa-box-panel", ".fa-box-rungs", ".fa-box-profiles", ".fa-box-receipts"]) {
    assert.ok(modalsCss.includes(cls), `expected ${cls} in styles/modals.css`);
  }
  assert.doesNotMatch(modalsCss, /var\(--fa-radius\)/);
  assert.doesNotMatch(modalsCss, /var\(--fa-mono\b/);
});

test("app-chat stores route_banner and route_explanation and renders privacy boundary pills", () => {
  const turns = applyRunEvent([], {
    id: 1,
    kind: "run.started",
    run_id: "run-b1",
    data: {
      prompt: "Summarize notes",
      route: "private",
      model: "qwen3:8b",
      private: true,
      route_banner: "Running locally with Qwen 3",
      route_explanation: { boundary: "local", summary: "Stays on this computer" },
    },
  });
  assert.equal(turns[0].routeBanner, "Running locally with Qwen 3");
  assert.deepEqual(turns[0].routeExplanation, { boundary: "local", summary: "Stays on this computer" });

  const reattached = turnFromRun({
    run: {
      id: "run-b2",
      prompt: "Draft email",
      status: "succeeded",
      route_banner: "Using Microsoft 365 connector",
      route_explanation: { privacy_boundary: "microsoft_365" },
    },
    events: [],
  });
  assert.equal(reattached.routeBanner, "Using Microsoft 365 connector");
  assert.deepEqual(reattached.routeExplanation, { privacy_boundary: "microsoft_365" });

  const localHtml = renderBuildPanel({ project: { name: "P", path: "/p" }, turns });
  assert.match(localHtml, /class="fa-app-turn-routed"[^>]*>[\s\S]*Private on this PC[\s\S]*Running locally with Qwen 3/);

  const m365Html = renderBuildPanel({ project: { name: "P", path: "/p" }, turns: [reattached] });
  assert.match(m365Html, /Microsoft 365/);
  assert.match(m365Html, /Using Microsoft 365 connector/);

  const cloudHtml = renderBuildPanel({
    project: { name: "P", path: "/p" },
    turns: [{
      id: "run-b3",
      prompt: "Help",
      status: "done",
      text: "Done",
      routeBanner: "Sent to Claude <script>bad</script>",
      routeExplanation: { boundary: "external_cloud" },
    }],
  });
  assert.match(cloudHtml, /Cloud helper/);
  assert.match(cloudHtml, /Sent to Claude &lt;script&gt;bad&lt;\/script&gt;/);
  assert.doesNotMatch(cloudHtml, /<script>bad<\/script>/);
});

test("renderApprovalCard attaches data-action-digest on Approve, Deny, and Skip buttons", () => {
  const writeHtml = renderApprovalCard(
    { id: "ap-1", run_id: "run-1", kind: "write", tool: "fs_write", target: "a.js", status: "pending", action_digest: "sha256:abc" },
    "run-1",
  );
  assert.match(writeHtml, /data-action-digest="sha256:abc" data-action="build-approve" data-approved="true"/);
  assert.match(writeHtml, /data-action-digest="sha256:abc" data-action="build-approve" data-approved="false"/);
  assert.match(writeHtml, /data-action-digest="sha256:abc" data-action="build-approve" data-approved="true" data-grant-run="true"/);

  const screenHtml = renderApprovalCard(
    { id: "ap-2", run_id: "run-1", kind: "screen", target: "Click Save", status: "pending", action_digest: "sha256:scr" },
    "run-1",
  );
  assert.match(screenHtml, /data-action-digest="sha256:scr" data-action="build-approve" data-approved="true"/);
  assert.match(screenHtml, /data-action-digest="sha256:scr" data-action="build-approve" data-approved="false"/);

  const questionHtml = renderApprovalCard(
    { id: "ap-3", run_id: "run-1", kind: "question", target: "Pick one", status: "pending", action_digest: "sha256:q" },
    "run-1",
  );
  assert.match(questionHtml, /data-action-digest="sha256:q" data-action="build-skip"/);
});

test("app-main wires Box endpoints, standing grant revocation, route banners, and 409 digest mismatch handling", () => {
  const mainJs = read("app-main.js");
  assert.match(mainJs, /api\.get\("\/box\/status"\)/);
  assert.match(mainJs, /api\.post\("\/box\/profile",\s*\{\s*profile:\s*chosen\s*\}\)/);
  assert.match(mainJs, /api\.get\("\/workbench\/standing-grants"\)/);
  assert.match(mainJs, /api\.post\("\/workbench\/standing-grants\/revoke",\s*\{\s*grant_id:\s*grantId\s*\}\)/);
  assert.doesNotMatch(mainJs, /standingGrants\s*=.*\.filter\(/);

  assert.match(mainJs, /\[data-action="box-refresh"\],\s*\[data-action="box-set-profile"\]/);
  assert.match(mainJs, /action_digest:\s*digest/);
  assert.match(mainJs, /error\?\.status === 409 \|\| error\?\.code === "digest_mismatch"/);
  assert.match(mainJs, /This action changed since approval was requested — please review the updated details\./);
  assert.match(mainJs, /loadBuildRun\(state\.activeRun\)/);
});
