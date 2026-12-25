// An approved "services" command reaches the printer and nothing else, and every one is asked for.

import test from "node:test";
import assert from "node:assert/strict";
import { commandArgs } from "../apps/sys/src/index.ts";
import { outOfReach } from "../apps/sys/src/reachSandbox.ts";
import { commandAccess, judgeCall, strictReach } from "../packages/kernel/src/reachRun.ts";

test("the services view holds the printer's socket and nothing else of /run", () => {
  const args = commandArgs(process.cwd(), "true", false, { view: "services", folders: [], hidden: [] });
  const fromRun = args.filter((arg, i) => args[i - 1]?.startsWith("--ro-bind") && (arg === "/run" || arg.startsWith("/run/")) && !arg.endsWith("resolv.conf"));
  assert.deepEqual(fromRun, ["/run/cups"]);
});

test("a yes to the printer is used up by the command it was given for", () => {
  const state = strictReach();
  const args = { command: "lpstat -p", reach: "services" };
  const first = judgeCall(process.cwd(), "run_command", args, state)!;
  assert.equal(first.verdict?.verdict, "ask");
  assert.match(first.verdict!.reason, /printer/);
  first.approve();
  commandAccess(process.cwd(), args, state);
  assert.equal(judgeCall(process.cwd(), "run_command", args, state)!.verdict?.verdict, "ask");
  assert.throws(() => commandAccess(process.cwd(), args, state), /not approved/);
});

test("other services are not offered", () => {
  const none = { view: "project" as const, folders: [], hidden: [] };
  assert.match(outOfReach("systemctl --user restart x", process.cwd(), none) ?? "", /Give the owner/);
  assert.match(outOfReach("lpstat -p", process.cwd(), none) ?? "", /reach "services"/);
});
