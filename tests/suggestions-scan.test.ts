// Proactive help: collecting facts, and turning them into checked, scored ideas. No model, network or real service is used.
import test from "node:test";
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { mkdirSync, mkdtempSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { DatabaseSync } from "node:sqlite";
import { areaLean, checkIdeas, findIdeas, isBlocked, sameSubject } from "../packages/kernel/src/suggestions/ideas.ts";
import { collectFacts, computerFacts, readCommand, type SourceDeps } from "../packages/kernel/src/suggestions/sources.ts";
import type { Observation, Suggestion } from "../packages/kernel/src/suggestions/types.ts";

const NOON = new Date(2026, 11, 22, 12, 0, 0);

function idea(over: Partial<Suggestion>): Suggestion {
  return {
    id: "x", topic: "t", area: "Safety", title: "Fix it", why: "w", offer: "o", maker: "files", project: null, factKeys: ["computer:backup"], facts: ["f"], score: 4,
    autoDraft: false, status: "proposed", note: "", draftDir: null, sessionId: null, createdAt: NOON.getTime(), snoozedUntil: null, updatedAt: NOON.getTime(), ...over,
  };
}

const deps = (over: Partial<SourceDeps>): SourceDeps => ({ exec: async () => "", now: NOON, workspaces: [], sessions: [], runs: [], expiredApprovals: 0, dataDir: "/nowhere/data", ...over });

test("computer facts: a job that cannot start, a crash loop, and an old failure that recovered", async () => {
  const today = new Date();
  const day = (back: number) => new Date(today.getTime() - back * 86_400_000).toISOString().slice(0, 10);
  const show = [
    "Id=backup.service\nActiveState=failed\nDescription=Nightly backup\nNRestarts=0\nExecStart={ path=/gone/python ; argv[]=/gone/python }\nFragmentPath=/u/backup.service\nTriggeredBy=backup.timer",
    "Id=loop.service\nActiveState=active\nDescription=Loop\nNRestarts=500\nExecStart={ path=/gone/loop ; }\nFragmentPath=/u/loop.service",
    "Id=old.service\nActiveState=active\nDescription=Old\nNRestarts=0\nExecStart={ path=/bin/sh ; }\nFragmentPath=/u/old.service",
    "Id=fine.service\nActiveState=active\nDescription=Fine\nNRestarts=1\nExecStart={ path=/bin/sh ; }\nFragmentPath=/u/fine.service",
  ].join("\n\n");
  const log = [`${day(1)}T03:15:01 host systemd[1]: Failed to start backup.service - Nightly backup.`, `${day(0)}T03:15:01 host systemd[1]: Failed to start backup.service - Nightly backup.`, `${day(6)}T03:15:01 host systemd[1]: Failed to start old.service - Old.`].join("\n");
  const facts = await computerFacts({ exec: async (file) => (file === "journalctl" ? log : show) });
  const byKey = new Map(facts.map((f) => [f.key, f.text]));
  assert.match(byKey.get("computer:backup.service") ?? "", /Scheduled job .*could not start on 2 day\(s\).*\/gone\/python no longer exists/);
  assert.match(byKey.get("computer:loop.service") ?? "", /restarted 500 times/);
  assert.equal(byKey.has("computer:old.service"), false);
  assert.equal(byKey.has("computer:fine.service"), false);
});

test("a job that has worked since its last failure, or was switched off, is not reported", async () => {
  const pad = (n: number) => String(n).padStart(2, "0");
  const stamp = (hoursAgo: number) => { const d = new Date(Date.now() - hoursAgo * 3_600_000); return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`; };
  const unit = (id: string, over: Record<string, string>) => Object.entries({ Id: `${id}.service`, ActiveState: "inactive", Description: id, NRestarts: "0", ExecStart: "{ path=/bin/sh ; }", FragmentPath: `/u/${id}.service`, UnitFileState: "static", TriggeredBy: `${id}.timer`, Result: "success", ExecMainStatus: "0", ExecMainStartTimestamp: `Tue ${stamp(1)} MST`, ...over }).map(([k, v]) => `${k}=${v}`).join("\n");
  const show = [
    unit("repaired", {}),
    unit("still-failing", { Result: "exit-code", ExecMainStatus: "1" }),
    unit("not-tried-again", { ExecMainStartTimestamp: `Tue ${stamp(30)} MST` }),
    unit("never-ran", { ExecMainStartTimestamp: "" }),
    unit("switched-off", { UnitFileState: "disabled", TriggeredBy: "", ExecMainStartTimestamp: "", NRestarts: "900" }),
    unit("repaired-but-gone", { ExecStart: "{ path=/gone/python ; }" }),
    unit("looping", { ActiveState: "activating", NRestarts: "900", TriggeredBy: "", UnitFileState: "enabled", DropInPaths: "/u/looping.service.d/a.conf /u/looping.service.d/b.conf" }),
  ].join("\n\n");
  const log = ["repaired", "still-failing", "not-tried-again", "never-ran", "switched-off", "repaired-but-gone"].map((id) => `${stamp(8).replace(" ", "T")} host systemd[1]: Failed to start ${id}.service - x.`).join("\n");
  const facts = await computerFacts({ exec: async (file) => (file === "journalctl" ? log : show) });
  assert.deepEqual(facts.map((f) => f.key).filter((k) => k.endsWith(".service")).sort(), ["looping", "never-ran", "not-tried-again", "repaired-but-gone", "still-failing"].map((id) => `computer:${id}.service`));
  assert.match(facts.find((f) => f.key === "computer:looping.service")?.text ?? "", /Added settings file: \/u\/looping\.service\.d\/a\.conf\. Added settings file: \/u\/looping\.service\.d\/b\.conf\./);
});

test("facts come from every kind of source, drafts are not scanned, and a switched-off source gives none", async () => {
  const root = mkdtempSync(join(tmpdir(), "facts-"));
  const make = (path: string) => {
    mkdirSync(path, { recursive: true });
    execFileSync("git", ["init", "-q", path]);
    writeFileSync(join(path, "a.txt"), "a");
    execFileSync("git", ["-C", path, "add", "."]);
    execFileSync("git", ["-C", path, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "First change"]);
    writeFileSync(join(path, "secret-notes.txt"), "never read this");
  };
  const site = join(root, "site");
  const dataDir = join(root, "data");
  make(site);
  make(join(dataDir, "draft-work"));
  const ws = (id: string, path: string) => ({ id, name: id, path, isGit: true, private: false, createdAt: 0 });
  const at = Math.floor(NOON.getTime() / 1000);
  const input = deps({
    exec: readCommand,
    dataDir,
    workspaces: [ws("site", site), ws("drafts", join(dataDir, "draft-work"))],
    sessions: [{ id: "s1", workspaceId: "site", title: "t", createdAt: at, updatedAt: at, lastMessage: "Here is a plan." }, { id: "s2", workspaceId: "drafts", title: "t", createdAt: at, updatedAt: at, lastMessage: "draft" }],
    runs: [{ id: "r1", sessionId: "s1", workspaceId: "site", status: "done", mode: "plan", access: "auto", route: "private", model: "m", prompt: "Add a projects page", startedAt: at }, { id: "r2", sessionId: "s2", workspaceId: "drafts", status: "done", mode: "build", access: "auto", route: "private", model: "m", prompt: "draft", startedAt: at }] as SourceDeps["runs"],
  });
  const facts = await collectFacts(input, new Set(["computer"]));
  const text = facts.map((f) => f.text).join("\n");
  assert.match(text, /has 1 changed file\(s\)/);
  assert.match(text, /no online copy/);
  assert.deepEqual(facts.find((f) => f.key.endsWith(":recent"))?.done?.map((d) => d.text), ["First change"]);
  assert.match(text, /asked: "Add a projects page".*plan mode/);
  assert.match(text, /Valentine's Day is on 2027-02-14/);
  assert.doesNotMatch(text, /draft-work|never read this/);
  const without = await collectFacts(input, new Set(["computer", "history", "dates", "projects"]));
  assert.deepEqual(without, []);
});

const FACTS: Observation[] = [
  { key: "computer:backup", source: "computer", text: "The backup failed." },
  { key: "project:/p:recent", source: "projects", text: "Project p.", project: "/p" },
  { key: "history:s1", source: "history", text: "They asked for a page.", project: "/p" },
  { key: "date:easter:2027", source: "dates", text: "Easter." },
];
const raw = (over: Record<string, unknown>) => ({ facts: [1], area: "Safety", title: "Fix the backup", why: "It failed.", offer: "A corrected file.", maker: "files", project: "", ...over });

test("ideas must cite real facts, be complete, and not repeat each other", () => {
  assert.equal(checkIdeas([raw({ facts: [9] })], FACTS).length, 0);
  assert.equal(checkIdeas([raw({ facts: [] })], FACTS).length, 0);
  assert.equal(checkIdeas([raw({ offer: "" })], FACTS).length, 0);
  assert.equal(checkIdeas([raw({}), raw({ title: "Same again" })], FACTS).length, 1);
  assert.equal(checkIdeas([raw({ maker: "delete_everything" })], FACTS)[0].maker, "none");
  assert.equal(checkIdeas([raw({ maker: "code" })], FACTS)[0].maker, "files");
  assert.equal(checkIdeas([raw({ facts: [3], maker: "code", project: "/etc" })], FACTS)[0].project, "/p");
});

test("sharing only a background fact does not make two ideas the same", () => {
  assert.equal(sameSubject(["history:s1", "project:/p:recent"], ["history:s2", "project:/p:recent"]), false);
  assert.equal(sameSubject(["history:s1", "project:/p:recent"], ["history:s1"]), true);
});

test("answers are remembered: never stays blocked, a discard fades, and likes and dislikes move an area", () => {
  const now = NOON.getTime();
  const long = now - 90 * 86_400_000;
  assert.equal(isBlocked(["computer:backup"], [idea({ status: "never", updatedAt: long })], now), true);
  assert.equal(isBlocked(["computer:backup"], [idea({ status: "discarded", updatedAt: long })], now), false);
  assert.equal(isBlocked(["computer:backup"], [idea({ status: "discarded" })], now), true);
  assert.equal(areaLean("safety", [idea({ status: "used" }), idea({ status: "used" })]), 0.5);
  assert.equal(areaLean("Safety", Array.from({ length: 9 }, () => idea({ status: "never" }))), -1);
});

test("only well-scored ideas are kept, a guess is dropped, and drafting first needs a high score", async () => {
  const replies = [
    JSON.stringify([raw({}), raw({ facts: [3], title: "Build the page", maker: "code" }), raw({ facts: [4], title: "Easter things", maker: "design" })]),
    JSON.stringify([{ n: 1, useful: 5, certain: 5, timely: 5 }, { n: 2, useful: 4, certain: 4, timely: 3 }, { n: 3, useful: 5, certain: 2, timely: 5 }]),
  ];
  const kept = await findIdeas(async () => replies.shift() ?? "", { facts: FACTS, profile: [], past: [], today: "2026-12-22" }, NOON.getTime());
  assert.deepEqual(kept.map((s) => [s.title, s.autoDraft]), [["Fix the backup", true], ["Build the page", false]]);
});

/** A project with saved changes, and a request that was planned after the first of them. */
const WORKED: Observation[] = [
  { key: "project:/p:recent", source: "projects", text: "Project p. Recent changes: Add all verified listings; Tidy up.", project: "/p", done: [{ at: 300, text: "Add all verified listings" }, { at: 100, text: "Old listing work" }] },
  { key: "history:plan", source: "history", text: 'They asked: "Plan the 71 listings".', project: "/p", at: 200 },
  { key: "history:other", source: "history", text: 'They asked: "Tidy the menu". Built.', project: "/p", at: 250, done: [{ at: 250, text: "Faraday built: Tidy the menu" }] },
  { key: "computer:backup", source: "computer", text: "The backup failed." },
];
const plan = { facts: [2], area: "Site", title: "Fold in the 71 listings", why: "It was planned.", offer: "The change.", maker: "code", project: "/p" };
const fives = (n: number) => JSON.stringify(Array.from({ length: n }, (_, i) => ({ n: i + 1, useful: 5, certain: 5, timely: 5 })));

test("each idea is checked against later work in its project, and dropped when that work already did it", async () => {
  const run = async (answer: string) => {
    const asked: string[] = [];
    const replies = [JSON.stringify([raw({ facts: [4] }), plan]), answer, fives(2)];
    const kept = await findIdeas(async (m) => { asked.push(m.at(-1)?.content ?? ""); return replies[asked.length - 1] ?? "[]"; }, { facts: WORKED, profile: [], past: [], today: "2026-12-22" }, 0);
    return { asked, titles: kept.map((s) => s.title) };
  };
  const done = await run('{"line": 1, "same": true}');
  assert.deepEqual(done.titles, ["Fix the backup"]);
  assert.match(done.asked[1], /Fold in the 71 listings/);
  assert.match(done.asked[1], /1\. .*Add all verified listings/);
  assert.match(done.asked[1], /2\. .*Tidy the menu/);
  assert.doesNotMatch(done.asked[1], /Old listing work/, "work from before the request cannot have done it");
  assert.doesNotMatch(done.asked[2], /Fold in the 71/);
  for (const answer of ['{"line": 0, "same": false}', '{"line": 9, "same": true}', "not sure"]) assert.equal((await run(answer)).titles.length, 2, answer);
});

test("later work with the same number and main words means it is done, without asking the model", async () => {
  const kept = async (title: string, commit: string, at = 300) => {
    const facts: Observation[] = [
      { key: "project:/srv/toy-shop:recent", source: "projects", text: "Project toy-shop.", project: "/srv/toy-shop", done: [{ at, text: commit }] },
      { key: "history:plan", source: "history", text: 'They asked: "Plan it".', project: "/srv/toy-shop", at: 200 },
    ];
    const asked: string[] = [];
    // The model always says "not the same", as it did in the test on the owner's computer.
    const chat = async (m: Array<{ content: string }>) => {
      asked.push(m.at(-1)?.content ?? "");
      if (asked.length === 1) return JSON.stringify([{ ...plan, title, project: "/srv/toy-shop" }]);
      return /"same"/.test(asked.at(-1) ?? "") ? '{"line": 0, "same": false}' : fives(1);
    };
    return (await findIdeas(chat, { facts, profile: [], past: [], today: "2026-12-22" }, 0)).length === 1;
  };
  const commit = "Add 71 verified catalog listings, search/filter UI, and reference-guided renders";
  for (const title of ["Begin migrating the 71 website listings", "Begin folding in the 71 listings", "Add the 71 verified listings to the toy shop"]) assert.equal(await kept(title, commit), false, title);
  assert.equal(await kept("Begin folding in the 71 listings", commit, 100), true, "work from before the request");
  assert.equal(await kept("Add photos to the 71 listings", commit), true, "another job on the same things");
  assert.equal(await kept("Set prices for the 71 listings", commit), true, "another job on the same things");
  assert.equal(await kept("Fold in the 17 listings", commit), true, "another number");
  assert.equal(await kept("Design the 2027 calendar", "Add 2027 calendar page"), true, "a year is not a count");
  assert.equal(await kept("Add the 71", commit), true, "a number alone says nothing");
  assert.equal(await kept("Fold in the new listings", commit), true, "no number, so the model decides");
});

test("an idea the owner would not understand is dropped, and the model is told to use plain words", async () => {
  const asked: string[] = [];
  const replies = [
    JSON.stringify([raw({}), raw({ facts: [3], title: "Retry the failed handoff audit task" })]),
    JSON.stringify([{ n: 1, useful: 5, certain: 5, timely: 5, clear: 5 }, { n: 2, useful: 5, certain: 5, timely: 5, clear: 2 }]),
  ];
  const kept = await findIdeas(async (m) => { asked.push(m.at(-1)?.content ?? ""); return replies.shift() ?? ""; }, { facts: FACTS, profile: [], past: [], today: "2026-12-22" }, NOON.getTime());
  assert.deepEqual(kept.map((s) => s.title), ["Fix the backup"]);
  assert.match(asked[0], /what the thing is/);
  assert.match(asked[1], /"clear"/);
});

test("a model that rambles is asked once more, then gives no ideas", async () => {
  let calls = 0;
  const kept = await findIdeas(async () => { calls += 1; return "I think you should rest."; }, { facts: FACTS, profile: [], past: [], today: "2026-12-22" }, 0);
  assert.equal(calls, 2);
  assert.deepEqual(kept, []);
});
