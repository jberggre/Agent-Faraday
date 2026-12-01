import test from "node:test";
import assert from "node:assert/strict";
import { daySections, spokenDay } from "../live/day.js";
import { LiveApp } from "../live/live.js";

const now = new Date(2026, 10, 30, 12);
const at = (day, hour) => new Date(2026, 10, day, hour).toISOString();
const brief = {
  ok: false,
  calendar: { ok: true, items: [
    { title: "Trip", start: "2026-11-29", all_day: true },
    { title: "Late call", start: at(30, 23), all_day: false, location: "Home" },
    { title: "Tomorrow", start: "2026-12-01", all_day: true },
    { title: "Broken", start: "soon", all_day: false },
  ] },
  tasks: { ok: true, items: [{ title: "Pay", due: "2026-11-29", overdue: true }, { title: "Call", due: "", overdue: false }] },
  mail: { ok: false, items: [], error: "Google could not be reached." },
};

test("the day is split by the owner's own clock and a failed part says so", () => {
  const [today, later, tasks, mail] = daySections(brief, now);
  assert.equal(today.lines.length, 2);
  assert.equal(today.lines[0], "all day: Trip");
  assert.match(today.lines[1], /Late call \(Home\)/);
  assert.equal(later.lines.length, 1);
  assert.match(later.lines[0], /Tomorrow/);
  assert.deepEqual(tasks.lines, ["Pay (overdue)", "Call"]);
  assert.deepEqual(mail.lines, ["Could not be read: Google could not be reached."]);
});

test("an empty day is not the same as an unread one", () => {
  const empty = { ok: true, items: [] };
  assert.deepEqual(daySections({ calendar: empty, tasks: empty, mail: empty }, now).map((s) => s.lines[0]), [
    "Nothing scheduled.", "Nothing scheduled.", "Nothing to do.", "Nothing unread.",
  ]);
  for (const section of daySections(undefined, now)) assert.match(section.lines[0], /Could not be read/);
});

test("one account failing does not hide the others", () => {
  const some = { ...brief, calendar: { ok: false, error: "Work: no answer", items: [{ title: "Lunch", start: "2026-11-30", all_day: true, account: "Home" }] } };
  assert.deepEqual(daySections(some, now)[0].lines, ["all day: Lunch [Home]", "Could not be read: Work: no answer"]);
  assert.match(spokenDay(some, now), /^You have 1 event today\. I could not read all of your calendar\./);
});

test("speech counts and never reads out subjects or senders", () => {
  assert.equal(spokenDay(brief, now), "You have 2 events today. 2 tasks open, 1 overdue. I could not read your mail.");
  const full = { ...brief, mail: { ok: true, items: Array.from({ length: 8 }, () => ({ subject: "Secret" })) } };
  assert.match(spokenDay(full, now), /At least 8 unread/);
  assert.doesNotMatch(spokenDay(full, now), /Secret/);
});

function app(get) {
  const self = Object.create(LiveApp.prototype);
  const posts = [];
  const node = () => ({ textContent: "", children: [], append(...n) { this.children.push(...n); }, replaceChildren(...n) { this.children = n; } });
  Object.assign(self, {
    posts, document: { createElement: node }, api: { get, post: async (_p, body) => { posts.push(body); return {}; } },
    board: { report() {} }, note: { textContent: "" }, dayButton: { disabled: false, hidden: true }, dayCard: { ...node(), hidden: true },
    voice: { enabled: true, localReady: true, speak(text) { return self.sayPart(text); } },
    voiceSelect: { value: "google" }, voiceChoice: { hidden: false }, face: { persona: "nebula" }, spokenRun: "run-1",
  });
  return self;
}

test("the day is spoken here even when Gemini is chosen", async () => {
  const self = app(async () => brief);
  await self.showDay();
  assert.equal(self.posts.length, 1);
  assert.equal(self.posts[0].engine, undefined);
  assert.equal(self.dayCard.hidden, false);
  assert.equal(self.dayButton.disabled, false);
});

test("a failure is said, and the button works again", async () => {
  const self = app(async () => { throw new Error("no socket"); });
  await self.showDay();
  assert.match(self.note.textContent, /no socket/);
  assert.equal(self.dayButton.disabled, false);
});

test("the button appears only when Google is connected", async () => {
  for (const [answer, hidden] of [[{ connected: true }, false], [{ connected: false }, true], [null, true]]) {
    const self = app(async () => answer);
    await self.loadDayStatus();
    assert.equal(self.dayButton.hidden, hidden);
  }
});
