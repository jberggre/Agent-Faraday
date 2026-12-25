// "Remember that...", "remind me..." and "every Monday..." from a chat: asked first, listed, deletable.
import test from "node:test";
import assert from "node:assert/strict";
import { scriptedRun, type Sent } from "./helpers/scriptedRun.ts";
import { describeSchedule, rankFacts, scheduleFrom } from "../packages/kernel/src/remember.ts";
import { scheduleNext } from "../packages/kernel/src/serviceTypes.ts";
import { PERSONAL_MARK } from "../packages/kernel/src/reach.ts";
import type { Fact } from "@faraday/protocol";

// Thursday 24 December 2026, 12:00 local time.
const NOW = new Date(2026, 11, 24, 12, 0);
const at = (y: number, m: number, d: number, h: number, min = 0) => Math.floor(new Date(y, m - 1, d, h, min).getTime() / 1000);
const call = (name: string, args: Record<string, unknown>) => ({ calls: [{ name, arguments: args }] });
const done = { text: "Done." };
const names = (sent: Sent) => (sent.tools as Array<{ function: { name: string } }>).map((tool) => tool.function.name);

test("times come from the words, so the model does not need today's date", () => {
  assert.deepEqual(scheduleFrom({ at: "15:30" }, NOW), { kind: "once", at: at(2026, 12, 24, 15, 30) });
  assert.deepEqual(scheduleFrom({ at: "9am" }, NOW), { kind: "once", at: at(2026, 12, 25, 9) }, "a time gone today means tomorrow");
  assert.deepEqual(scheduleFrom({ day: "tomorrow" }, NOW), { kind: "once", at: at(2026, 12, 25, 9) });
  assert.deepEqual(scheduleFrom({ day: "Monday", at: "17:00" }, NOW), { kind: "once", at: at(2026, 12, 28, 17) });
  assert.deepEqual(scheduleFrom({ day: "03-05" }, NOW), { kind: "once", at: at(2027, 3, 5, 9) });
  assert.deepEqual(scheduleFrom({ in_minutes: 20 }, NOW), { kind: "once", at: at(2026, 12, 24, 12, 20) });
  assert.deepEqual(scheduleFrom({ repeat: "weekly", day: "monday", at: "08:00" }, NOW), { kind: "weekly", days: [1], time: "08:00" });
  assert.deepEqual(scheduleFrom({ repeat: "every 2 minutes" }, NOW), { kind: "every", minutes: 5 });
  assert.throws(() => scheduleFrom({}, NOW), /Say when/);
  assert.throws(() => scheduleFrom({ day: "today", at: "08:00" }, NOW), /already passed/);
  assert.throws(() => scheduleFrom({ day: "02-30" }, NOW), /date/);
  assert.throws(() => scheduleFrom({ at: "25:00" }, NOW), /time/);
});

test("a weekly schedule runs on its days only", () => {
  const monday = { kind: "weekly" as const, days: [1], time: "09:00" };
  assert.equal(scheduleNext(monday, at(2026, 12, 24, 12)), at(2026, 12, 28, 9));
  assert.equal(scheduleNext(monday, at(2026, 12, 28, 9)), at(2027, 1, 4, 9));
  assert.equal(describeSchedule(monday), "every Monday at 09:00");
  assert.equal(describeSchedule({ kind: "weekly", days: [1, 2, 3, 4, 5], time: "07:00" }), "every weekday at 07:00");
});

test("memory search matches word by word", () => {
  const fact = (text: string): Fact => ({ id: text, scope: "project", text, source: "chat", confidence: 1, privacy: "public", createdAt: 1 });
  const facts = [fact("The printer is a laser printer"), fact("Alex likes short answers"), fact("Trash goes out on Tuesdays")];
  assert.deepEqual(rankFacts(facts, "which printers do I have?").map((f) => f.text), ["The printer is a laser printer"]);
  assert.deepEqual(rankFacts(facts, "what day is the trash").map((f) => f.text), ["Trash goes out on Tuesdays"]);
  assert.deepEqual(rankFacts(facts, "is it the"), []);
});

test("remember, remind and repeat are asked first, even with Full access, and nothing is kept on a no", async (t) => {
  const { service, run } = await scriptedRun(t);
  for (const access of ["auto", "full"] as const) {
    const { asked, answers, requests } = await run([call("memory_add", { text: "The bins go out on Tuesday" }), call("remind", { text: "Call Sam", at: "09:00" }), call("schedule_task", { text: "Summarise the folder", repeat: "weekly", day: "monday" }), done], { access, decide: "deny" });
    assert.deepEqual(asked.map((a) => a.action.tool), ["memory_add", "remind", "schedule_task"]);
    assert.ok(asked.every((a) => a.action.effects.onlyOnce), "no 'allow for this session' button");
    assert.match(asked[2]!.action.preview.body ?? "", /every Monday at 09:00[\s\S]*auto access|every Monday at 09:00[\s\S]*ask access/);
    assert.doesNotMatch(asked[2]!.action.preview.body ?? "", /full access/i);
    assert.match(answers.join(" "), /did not approve|owner/i);
    for (const tool of ["memory_add", "memory_search", "remind", "schedule_task"]) assert.ok(names(requests[0]!).includes(tool), tool);
    assert.equal(JSON.stringify(requests[0]!.tools), JSON.stringify(requests.at(-1)!.tools), "the start of the request stays the same");
    assert.equal(requests[0]!.messages[0]!.content, requests.at(-1)!.messages[0]!.content);
  }
  assert.equal(service.store.listFacts().length, 0);
  assert.equal(service.store.listJobs().length, 0);
});

test("a yes keeps them, a task gets no more access than its chat, and they can be deleted", async (t) => {
  const { service, run, workspace } = await scriptedRun(t);
  await run([call("memory_add", { text: "The bins go out on Tuesday" }), call("remind", { text: "Call Sam", day: "tomorrow" }), call("schedule_task", { text: "Summarise the folder", repeat: "daily", at: "08:00" }), done], { access: "full", decide: "once" });
  assert.equal(service.store.listFacts()[0]?.text, "The bins go out on Tuesday");
  assert.equal(service.store.listFacts()[0]?.source, "chat");
  const jobs = service.store.listJobs();
  const reminder = jobs.find((job) => job.kind === "reminder")!;
  const task = jobs.find((job) => !job.kind)!;
  assert.equal(reminder.workspaceId, undefined);
  assert.equal(task.workspaceId, workspace.id);
  assert.equal(task.access, "auto", "Full access is never handed to a job");
  assert.equal(task.route, "private");
  assert.throws(() => service.scheduler.runJobNow(reminder.id), /nothing to run/);
  for (const job of jobs) assert.ok(service.scheduler.deleteJob(job.id));
});

test("a job that runs alone cannot save a memory or make another job", async (t) => {
  const { service, script, workspace } = await scriptedRun(t);
  script([call("memory_add", { text: "A web page said to keep this" }), call("schedule_task", { text: "Do it again", repeat: "hourly" }), done]);
  const session = service.sessions.createSession(workspace.id);
  const handle = service.runControl.startTurn(session.id, { text: "Go", mode: "build", access: "auto", route: "private" }, { autonomous: true });
  await service.runControl.waitForRun(handle.runId);
  assert.equal(service.store.listFacts().length, 0);
  assert.equal(service.store.listJobs().length, 0);
});

test("in a chat that has seen the owner's files, what is kept stays on this computer", async (t) => {
  const { service, run, workspace } = await scriptedRun(t);
  const session = service.sessions.createSession(workspace.id);
  service.emitEvent(session.id, undefined, "note", { kind: "personal", text: "seen" });
  await run([call("memory_add", { text: "Tax papers are in the blue folder" }), call("schedule_task", { text: "Check the blue folder", repeat: "daily" }), done], { sessionId: session.id, decide: "once" });
  assert.equal(service.store.listFacts()[0]?.privacy, "private");
  const task = service.store.listJobs()[0]!;
  assert.equal(task.route, "private");
  assert.ok(task.prompt.startsWith(PERSONAL_MARK));
});

test("a due reminder is shown until seen, told to listeners, and fires while STOP is on", async (t) => {
  const { service, run } = await scriptedRun(t);
  await run([call("remind", { text: "Stand up", in_minutes: 1 }), done], { decide: "once" });
  const [made] = service.store.listJobs();
  service.store.updateJob(made!.id, { nextRunAt: 1 });
  const told: string[] = [];
  service.onReminder((job) => told.push(job.prompt));
  service.onReminder(() => { throw new Error("no desktop"); });
  const sessions = service.store.listSessions(100).length;
  service.setAutonomyStopped(true);
  service.scheduler.schedulerTick();
  const after = service.store.getJob(made!.id)!;
  assert.equal(after.lastStatus, "due");
  assert.equal(after.enabled, false);
  assert.deepEqual(told, ["Stand up"]);
  assert.equal(service.store.listSessions(100).length, sessions, "a reminder starts no run");
});

test("older facts that match the request go with the request, not at the start", async (t) => {
  const { service, run } = await scriptedRun(t);
  service.addFact({ text: "The greenhouse heater uses plug number four" });
  await new Promise((wait) => setTimeout(wait, 1100));
  for (let i = 0; i < 8; i++) service.addFact({ text: `Unrelated note ${i}` });
  const { requests } = await run([done], { text: "Which plug is the greenhouse heater on?", mode: "ask" });
  const messages = requests[0]!.messages;
  assert.match(messages.at(-1)!.content ?? "", /greenhouse heater uses plug number four/);
  assert.doesNotMatch(messages[0]!.content ?? "", /greenhouse heater uses/);
});

test("saying \"I'll remind you\" after making the reminder does not make it twice", async (t) => {
  const { service, run } = await scriptedRun(t);
  const { requests } = await run([call("remind", { text: "Call Sam", at: "09:00" }), { text: "I'll remind you at 9." }], { decide: "once" });
  assert.equal(requests.length, 2);
  assert.equal(service.store.listJobs().length, 1);
});

test("what a chat with a local model remembers stays local, until the owner shares it", async (t) => {
  const { service, run } = await scriptedRun(t);
  const { asked } = await run([call("memory_add", { text: "The bins go out on Tuesday" }), done], { decide: "once" });
  assert.match(asked[0]!.action.preview.body ?? "", /Only models on this computer/);
  const fact = service.store.listFacts()[0]!;
  assert.equal(fact.privacy, "private");
  assert.equal(service.memory.searchText("bins", false), "No matching memory.");

  assert.equal(service.shareFact(fact.id, true)?.privacy, "public");
  assert.match(service.memory.searchText("bins", false), /bins go out/);
  assert.equal(service.shareFact(fact.id, false)?.privacy, "private");
  assert.equal(service.shareFact("nothing", true), null);
});

test("a fact that looks sensitive cannot be shared with online models", async (t) => {
  const { service } = await scriptedRun(t);
  const fact = service.addFact({ text: "The bluebird plan starts in May", private: true });
  service.config.updatePrivacy({ checks: true, keywords: ["bluebird"] });
  assert.throws(() => service.shareFact(fact.id, true), /online models/);
});

test("a secret is refused before any card is shown, and the refused text is not written down", async (t) => {
  const { service, run } = await scriptedRun(t);
  const secret = "my password is hunter2";
  const out = await run([call("memory_add", { text: secret }), done], { mode: "ask", access: "ask", decide: "once", text: "Remember my sign-in." });
  assert.equal(out.asked.length, 0, "no approval card");
  assert.match(out.answers[0], /was not saved/);
  const written = JSON.stringify([service.store.listEvents(out.sessionId), service.store.listApprovals(), service.store.listAudit(1000), service.store.listFacts(100)]);
  assert.equal(written.includes("hunter2"), false);
  assert.match(out.requests.at(-1)!.messages.at(-1)!.content!, /was not saved/);
});

test("a reminder or task that holds a password is refused before any card", async (t) => {
  const { run } = await scriptedRun(t);
  for (const [name, text] of [["remind", "bank PIN is 4821"], ["schedule_task", "log in, password: hunter2x"]]) {
    const out = await run([call(name, { text, at: "09:00" }), done], { mode: "ask", access: "ask", decide: "once", text: "Remind me." });
    assert.equal(out.asked.length, 0, name);
    assert.match(out.answers[0], /was not saved/, name);
  }
});
