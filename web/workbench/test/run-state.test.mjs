import test from "node:test";
import assert from "node:assert/strict";

import {
  ACTIVE_RUN_STATUSES,
  isActiveRunStatus,
  mergeApproval,
  runStatusForApproval,
} from "../state.js";
import { renderApprovals } from "../components/approval.js";
import { renderChat } from "../views/chat.js";
import { renderRuns } from "../views/runs.js";
import { statusTone } from "../ui.js";

test("only live run statuses keep a stream open", () => {
  assert.deepEqual([...ACTIVE_RUN_STATUSES], ["queued", "running", "awaiting_approval"]);
  for (const status of ["queued", "running", "awaiting_approval", "RUNNING"]) {
    assert.equal(isActiveRunStatus(status), true, status);
  }
  for (const status of ["succeeded", "failed", "cancelled", "", null, undefined, "weird"]) {
    assert.equal(isActiveRunStatus(status), false, String(status));
  }
});

test("red run badges are reserved for failures, not owner decisions or expiry", () => {
  assert.equal(statusTone("failed"), "bad");
  assert.equal(statusTone("error"), "bad");
  assert.equal(statusTone("cancelled"), "muted");
  assert.equal(statusTone("denied"), "muted");
  assert.equal(statusTone("expired"), "warn");
  assert.equal(statusTone("waiting"), "muted");
});

test("a pending approval is added once and a decision updates it in place", () => {
  let approvals = mergeApproval([], {
    approval_id: "ap-1",
    tool: "fs_write",
    target: "note.txt",
    diff: "+x",
  });
  assert.equal(approvals.length, 1);
  assert.equal(approvals[0].id, "ap-1");
  assert.equal(approvals[0].status, "pending");
  assert.equal(approvals[0].tool, "fs_write");
  assert.match(renderApprovals(approvals, "run-1"), /data-action="approve"/);

  approvals = mergeApproval(approvals, { approval_id: "ap-1", status: "approved" });
  assert.equal(approvals.length, 1);
  assert.equal(approvals[0].status, "approved");
  assert.equal(approvals[0].tool, "fs_write");
  assert.equal(approvals[0].diff, "+x");
  const html = renderApprovals(approvals, "run-1");
  assert.match(html, /Approval approved/);
  assert.doesNotMatch(html, /data-action="approve"/);
});

test("expired or unrelated approvals are not invented", () => {
  const start = [{ id: "ap-1", status: "pending" }];
  assert.deepEqual(mergeApproval(start, { approval_id: "ap-2", status: "expired" }), start);
  assert.deepEqual(mergeApproval(start, {}), start);
  assert.deepEqual(mergeApproval(start, { approval_id: "ap-1", status: "expired" }), [
    { id: "ap-1", status: "expired" },
  ]);
  assert.deepEqual(start, [{ id: "ap-1", status: "pending" }]);
});

test("a decided approval stays visible with its updated status", () => {
  const html = renderApprovals(
    [{ id: "ap-1", status: "approved", target: "note.txt", tool: "fs_write", diff: "+x" }],
    "run-1"
  );
  assert.match(html, /Approval approved/);
  assert.match(html, /data-status="approved"/);
  assert.doesNotMatch(html, /data-action="approve"/);
  assert.doesNotMatch(html, /Nothing runs until you approve/);
});

test("a pending approval still renders its actions", () => {
  const html = renderApprovals(
    [{ id: "ap-2", status: "pending", target: "note.txt", tool: "fs_write", expires_at: "2026-01-01T00:00:00Z" }],
    "run-1"
  );
  assert.match(html, /Approval required/);
  assert.match(html, /data-action="approve"/);
  assert.match(html, /Nothing runs until you approve/);
});

test("stored approval rows render through the run and chat views", () => {
  const pending = {
    id: "ap-pending",
    kind: "write",
    target: "note.txt",
    status: "pending",
    created_at: "2026-01-01T00:00:00Z",
    expires_at: "2026-01-01T00:05:00Z",
    tool: "fs_write",
    diff: "+x",
    command: [],
  };
  const approved = { ...pending, id: "ap-approved", status: "approved" };
  const conversation = {
    session_id: "fs-0123456789ab",
    record: { title: "Approval test", transcript: [], updated_at: "2026-01-01T00:00:00Z" },
  };
  const run = (status, approvals) => ({
    run: { id: "run-1", status, agent: "builder", mode: "build", perms: "smart", workspace: "/tmp", prompt: "x" },
    events: [],
    approvals,
  });

  for (const html of [
    renderApprovals([pending], "run-1"),
    renderRuns({ run: run("awaiting_approval", [pending]) }),
    renderChat({ conversation, run: run("awaiting_approval", [pending]) }),
  ]) {
    assert.match(html, /data-status="pending"/);
    assert.match(html, /data-action="approve"/);
    assert.match(html, /Nothing runs until you approve/);
  }

  for (const html of [
    renderApprovals([approved], "run-1"),
    renderRuns({ run: run("succeeded", [approved]) }),
    renderChat({ conversation, run: run("succeeded", [approved]) }),
  ]) {
    assert.match(html, /Approval approved/);
    assert.match(html, /data-status="approved"/);
    assert.doesNotMatch(html, /data-action="approve"/);
    assert.doesNotMatch(html, /Nothing runs until you approve/);
  }
});

test("a refused run shows the daemon reason in its row and terminal event", () => {
  const reason = "gpu at 90C is at or above the 72C start ceiling";
  const run = {
    id: "run-thermal",
    status: "failed",
    agent: "builder",
    mode: "build",
    perms: "smart",
    workspace: "/tmp/refusal",
    prompt: "must refuse",
    refused: true,
    reason,
    budget: { minutes: 12.91, cap: 90, run_minutes: 0 },
  };
  const rowOnly = renderRuns({ run: { run, events: [] } });
  assert.ok(rowOnly.includes(reason));
  assert.match(rowOnly, /fw-badge--muted">waiting/);
  assert.match(rowOnly, /12\.91 \/ 90 min/);
  const eventOnly = renderRuns({
    run: {
      run: { ...run, reason: "", budget: {} },
      events: [
        {
          id: 1,
          kind: "run.failed",
          data: {
            status: "failed",
            refused: true,
            reason,
            text: `Run refused: ${reason}`,
            budget: { minutes: 12.91, cap: 90 },
          },
        },
      ],
    },
  });
  assert.ok(eventOnly.includes(reason));
  assert.ok(eventOnly.includes(`Run refused: ${reason}`));
  assert.match(eventOnly, /12\.91 \/ 90 min/);
});

test("a desk-busy refusal is waiting instead of a failed run", () => {
  const html = renderRuns({
    run: {
      run: {
        id: "run-busy",
        status: "failed",
        reason: "desk busy: interactive lease held",
      },
      events: [],
    },
  });

  assert.match(html, /fw-badge--muted">waiting/);
  assert.doesNotMatch(html, /fw-badge--bad">failed/);
});

test("approval status maps to the run status the owner sees", () => {
  assert.equal(runStatusForApproval("pending"), "awaiting_approval");
  assert.equal(runStatusForApproval("approved"), "running");
  assert.equal(runStatusForApproval("denied"), "");
  assert.equal(runStatusForApproval("expired"), "");
});
