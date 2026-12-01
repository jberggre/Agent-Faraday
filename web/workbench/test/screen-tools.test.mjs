import test from "node:test";
import assert from "node:assert/strict";

import { renderApproval } from "../components/approval.js";
import { renderApprovalCard } from "../app-chat.js";

test("screen approval shows a picture and exact typed content without remember", () => {
  const approval = {
    id: "screen-1",
    kind: "screen",
    tool: "screen_click",
    status: "pending",
    target: '"Settings" window · "Send"',
    picture: "data:image/png;base64,aGVsbG8=",
    whole_window: true,
    text_so_far: '"hello"',
    reason: '"Owner asked to press the button"',
    expires_at: "2026-11-30T18:00:00+00:00",
  };
  const html = renderApproval(approval, "run-1");

  assert.match(html, /data:image\/png;base64,aGVsbG8=/);
  assert.match(html, /Whole window shown/);
  assert.match(html, /&quot;hello&quot;/);
  assert.match(html, /Owner asked to press the button/);
  assert.doesNotMatch(html, /data-action="remember"|Remember this/i);
});

test("chat screen approval has only one-time owner controls", () => {
  const html = renderApprovalCard({
    ...{
      id: "screen-2",
      run_id: "run-2",
      kind: "screen",
      status: "pending",
      picture: "data:image/png;base64,aGVsbG8=",
      target: '"Browser" window',
    },
  });

  assert.match(html, /data:image\/png;base64,aGVsbG8=/);
  assert.match(html, /Allow/);
  assert.doesNotMatch(html, /data-action="remember"|Remember this/i);
});
