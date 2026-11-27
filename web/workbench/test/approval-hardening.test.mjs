import test from "node:test";
import assert from "node:assert/strict";

import { renderApproval } from "../components/approval.js";
import { sectionCard } from "../ui.js";

test("a network approval shows a visible network-on badge, its reason and arguments", () => {
  const html = renderApproval(
    {
      id: "ap-1",
      status: "pending",
      tool: "shell_run",
      kind: "shell",
      target: "curl https://example.com",
      network: true,
      sandbox: "workspace-write",
      reason: "shell_run would run this (sandbox: workspace-write, network on)",
      arguments: { argv: ["curl", "https://example.com"], network: true },
    },
    "run-1",
  );
  assert.match(html, /fw-approval-badge[^>]*>network on</);
  assert.match(html, /shell_run would run this/);
  assert.match(html, /&quot;network&quot;: true/);
  assert.doesNotMatch(html, />no sandbox</);
});

test("an unsandboxed shell approval shows a no-sandbox badge and the fallback note", () => {
  const html = renderApproval(
    {
      id: "ap-2",
      status: "pending",
      tool: "shell_run",
      kind: "shell",
      target: "make",
      network: false,
      sandbox: "off",
      sandbox_note: "sandbox workspace-write is configured but bwrap is unavailable",
    },
    "run-1",
  );
  assert.match(html, /fw-approval-badge[^>]*>no sandbox</);
  assert.match(html, /bwrap is unavailable/);
  assert.doesNotMatch(html, />network on</);
});

test("approval text from the model is escaped", () => {
  const html = renderApproval({
    id: "ap-3",
    tool: "web_fetch",
    kind: "network",
    target: "https://x/<img src=x onerror=alert(1)>",
    network: true,
    reason: "<b>r</b>",
    arguments: { url: "<script>" },
  });
  assert.doesNotMatch(html, /<img|<script>|<b>r/);
});

test("sectionCard escapes meta by default and accepts explicit markup", () => {
  const escaped = sectionCard("T", "", { meta: "<img src=x onerror=alert(1)>" });
  assert.doesNotMatch(escaped, /<img/);
  assert.match(escaped, /&lt;img/);
  const markup = sectionCard("T", "", { metaHtml: "<b>ok</b>" });
  assert.match(markup, /<b>ok<\/b>/);
});
