import test from "node:test";
import assert from "node:assert/strict";

import { renderApproval, renderStandingGrants } from "../components/approval.js";

test("renderApproval renders unified outward card with action kind, recipients, full content, and don't-ask-again only when allowed", () => {
  const sendHtml = renderApproval({
    id: "ap-send",
    kind: "outward",
    action_kind: "send",
    recipients: ["alice@example.com"],
    content: "Hi Alice, confirming Tuesday.",
    allow_dont_ask_again: true,
    status: "pending",
  }, "run-1");
  assert.match(sendHtml, /send/i);
  assert.match(sendHtml, /alice@example\.com/);
  assert.match(sendHtml, /Hi Alice, confirming Tuesday\./);
  assert.match(sendHtml, /data-grant-standing="true"/);

  // Delete, create_account, and purchase NEVER render don't-ask-again even if flag were passed.
  for (const forbidden of ["delete", "create_account", "purchase", "payment", "money_transfer", "live_trading"]) {
    const html = renderApproval({
      id: `ap-${forbidden}`,
      kind: "outward",
      action_kind: forbidden,
      recipients: ["target@example.com"],
      content: "Sensitive operation",
      item: "1kg PLA",
      store: "Shop",
      total_with_fees: "$24.99",
      payment_method: "One-time card",
      allow_dont_ask_again: true,
      status: "pending",
    }, "run-1");
    assert.doesNotMatch(html, /data-grant-standing="true"/);
    if (forbidden === "purchase") {
      assert.match(html, /1kg PLA/);
      assert.match(html, /\$24\.99/);
      assert.match(html, /One-time card/);
    }
  }
});

test("renderStandingGrants lists active standing grants with revoke buttons", () => {
  const html = renderStandingGrants([
    { id: "g-1", action_kind: "send", recipient: "alice@example.com", created_at: "2026-12-04T19:00:00Z" },
  ]);
  assert.match(html, /alice@example\.com/);
  assert.match(html, /data-action="revoke-standing-grant"/);
  assert.match(html, /data-grant-id="g-1"/);
});
