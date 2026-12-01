import test from "node:test";
import assert from "node:assert/strict";
import { INITIAL, describe, nextState } from "../live/node-state.js";

const step = (state, event) => (Array.isArray(event) ? nextState(state, { type: event[0], value: event[1] }) : nextState(state, { type: event }));
const run = (events, from = INITIAL) => events.reduce(step, from);
const phases = (...events) => {
  let state = INITIAL;
  return events.map((event) => (state = step(state, event)).phase);
};
const heard = ["talkDown", "talkUp", ["transcript", "hi"]];

test("it starts ready and empty, and cannot be changed by accident", () => {
  assert.deepEqual(INITIAL, { phase: "ready", transcript: "", waiting: 0, returnTo: "", note: "" });
  assert.throws(() => { INITIAL.phase = "working"; });
});

test("talk, hear, send, work, ready", () => {
  assert.deepEqual(phases("talkDown", "talkUp", ["transcript", "hi"], "send", "runStarted", "runEnded"), ["listening", "listening", "heard", "working", "working", "ready"]);
});

test("a transcript alone never sends", () => {
  const state = run(heard);
  assert.deepEqual([state.phase, state.transcript], ["heard", "hi"]);
  assert.equal(describe(state).send, true);
});

test("sending takes the transcript away, and a second send changes nothing", () => {
  const working = run([...heard, "send"]);
  assert.equal(working.transcript, "");
  assert.equal(step(working, "send"), working);
});

test("talking again while something is heard starts over", () => {
  const state = run([...heard, "talkDown"]);
  assert.deepEqual([state.phase, state.transcript], ["listening", ""]);
});

test("nothing heard goes back to ready and says so, until the next thing", () => {
  const state = run(["talkDown", "talkUp", "noSpeech"]);
  assert.equal(state.phase, "ready");
  assert.match(describe(state).caption, /did not hear anything/i);
  assert.doesNotMatch(describe(step(state, "talkDown")).caption, /did not hear/i);
});

test("an empty transcript is nothing heard", () => {
  for (const text of ["", "   ", null, undefined, 5]) assert.equal(run(["talkDown", "talkUp", ["transcript", text]]).phase, "ready", String(text));
});

test("a transcript that comes late, after leaving listening, is not taken", () => {
  const ready = run(["talkDown", "discard"]);
  assert.equal(step(ready, ["transcript", "late"]), ready);
  const working = run([...heard, "send"]);
  assert.equal(step(working, ["transcript", "late"]), working);
});

test("discard drops what was heard", () => {
  const state = run([...heard, "discard"]);
  assert.deepEqual([state.phase, state.transcript], ["ready", ""]);
});

test("offline keeps the transcript and comes back to it", () => {
  const off = run([...heard, "offline"]);
  assert.deepEqual([off.phase, off.transcript], ["offline", "hi"]);
  const on = step(off, "online");
  assert.deepEqual([on.phase, on.transcript], ["heard", "hi"]);
  assert.equal(step(off, "offline"), off);
});

test("offline while listening comes back to ready, not listening", () => {
  assert.equal(run(["talkDown", "offline", "online"]).phase, "ready");
});

test("offline while working comes back to working, and a run that ended meanwhile to ready", () => {
  assert.equal(run([...heard, "send", "offline", "online"]).phase, "working");
  assert.equal(run([...heard, "send", "offline", "runEnded", "online"]).phase, "ready");
});

test("online when not offline changes nothing", () => {
  assert.equal(step(INITIAL, "online"), INITIAL);
});

test("offline allows no talk, no send and no stop, and says Offline", () => {
  for (const events of [["offline"], [...heard, "offline"], [...heard, "send", "offline"]]) {
    const state = run(events);
    const said = describe(state);
    assert.deepEqual([said.talk, said.send, said.stop], [false, false, false]);
    assert.match(said.caption, /Offline/);
    for (const event of ["talkDown", "send", "stop"]) assert.equal(step(state, event), state, event);
  }
});

test("stop is offered only while working, and stopping is ready", () => {
  assert.deepEqual([INITIAL, run(["talkDown"]), run(heard), run([...heard, "send"])].map((s) => describe(s).stop), [false, false, false, true]);
  assert.equal(run([...heard, "send", "stop"]).phase, "ready");
});

test("a run started elsewhere shows as working, and keeps nothing it did not hear", () => {
  assert.equal(run(["runStarted"]).phase, "working");
});

test("a run that starts while listening does not cut the person off", () => {
  assert.equal(run(["talkDown", "runStarted"]).phase, "listening");
});

test("talk is offered when ready or something is heard, not while listening or working", () => {
  assert.deepEqual([INITIAL, run(["talkDown"]), run(heard), run([...heard, "send"])].map((s) => describe(s).talk), [true, false, true, false]);
});

test("waiting is counted in words, in any phase, and never goes below nothing", () => {
  const words = (n) => describe(step(INITIAL, ["waiting", n])).waiting;
  assert.deepEqual([0, 1, 2, 11].map(words), ["", "1 needs you", "2 need you", "11 need you"]);
  for (const odd of [-1, NaN, "x", null, undefined, 1.5, Infinity]) assert.equal(step(INITIAL, ["waiting", odd]).waiting, 0, String(odd));
  assert.equal(run([...heard, ["waiting", 2], "offline", "online"]).waiting, 2);
  assert.equal(run([["waiting", 2], "talkDown"]).phase, "listening");
});

test("an unknown event, a wrong one for the phase, or no event gives back the same object", () => {
  for (const event of [{ type: "nope" }, { type: "toString" }, { type: "constructor" }, {}, null, undefined, "send"]) assert.equal(nextState(INITIAL, event), INITIAL);
  for (const type of ["talkUp", "send", "stop", "runEnded", "discard", "noSpeech"]) assert.equal(nextState(INITIAL, { type }), INITIAL, type);
});

test("no state is ever changed in place", () => {
  const state = Object.freeze({ ...run(heard) });
  for (const type of ["talkDown", "send", "offline", "discard", "waiting"]) nextState(state, { type, value: 3 });
  assert.equal(state.phase, "heard");
});

test("every phase has a caption, and none is markup", () => {
  for (const state of [INITIAL, run(["talkDown"]), run([...heard.slice(0, 2), ["transcript", "<b>x</b>"]]), run([...heard, "send"]), run(["offline"])]) {
    const said = describe(state);
    assert.ok(said.caption.length > 0 && said.caption.length <= 80);
    assert.doesNotMatch(said.caption, /</);
  }
});

test("a blank transcript says nothing was heard", () => {
  assert.match(describe(run(["talkDown", "talkUp", ["transcript", " "]])).caption, /did not hear anything/i);
});

test("a run that starts elsewhere does not take away what was heard", () => {
  const state = run([...heard, "runStarted"]);
  assert.deepEqual([state.phase, state.transcript], ["heard", "hi"]);
});
