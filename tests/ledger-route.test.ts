import test from "node:test";
import assert from "node:assert/strict";
import { route, type Candidate, type RouteStep } from "../packages/kernel/src/ledger/route.ts";
import type { RoutingConfig } from "../packages/kernel/src/ledger/routingConfigTypes.ts";
import { DEFAULT_SCORE_CONFIG, type WindowState } from "../packages/kernel/src/ledger/score.ts";

const NOW = "2026-12-20T14:00:00.000Z";
const FIVE_H_STARTED_4H_AGO = "2026-12-20T10:00:00.000Z";

// 5h session window: started 4h ago, so 20% of the window is left.
function fiveHour(used: number, startedAt = FIVE_H_STARTED_4H_AGO, ownerReserve = 0): WindowState {
  return {
    name: "5h",
    limit: 100,
    used,
    anchor: { kind: "session", lengthMs: 5 * 3_600_000, startedAt },
    ownerReserve,
  };
}

// Weekly session window: started 14h ago, so 86% of the window is left.
function weekly(used: number): WindowState {
  return {
    name: "week",
    limit: 100,
    used,
    anchor: { kind: "session", lengthMs: 100 * 3_600_000, startedAt: "2026-12-20T00:00:00.000Z" },
    ownerReserve: 0,
  };
}

function cfg(fits: Record<string, number>, floor = 0.2): RoutingConfig {
  return { fit: (_kind, id) => fits[id] ?? 0, floor: () => floor, score: DEFAULT_SCORE_CONFIG };
}

function cand(
  providerId: string,
  pools: Candidate["pools"],
  automatable = true,
): Candidate {
  return { providerId, model: `${providerId}-model`, automatable, pools };
}

const RESEARCH: RouteStep = {
  kind: "research",
  private: false,
  estUnits: { requests: 1, tokensIn: 0, tokensOut: 0, usd: 0 },
  estDurationMs: 60_000,
};

test("a private step is routed to local and never to a provider", () => {
  const r = route(
    { ...RESEARCH, private: true },
    [cand("a", [{ kind: "free", windows: [] }])],
    cfg({ a: 0.9 }),
    NOW,
  );
  assert.equal(r.choice, "local");
});

test("a provider that is not automatable is skipped", () => {
  const r = route(
    RESEARCH,
    [cand("freebuff", [{ kind: "free", windows: [] }], false)],
    cfg({ freebuff: 0.9 }),
    NOW,
  );
  assert.equal(r.choice, "local");
});

test("a provider with fit below the floor for the step kind is skipped", () => {
  const r = route(
    RESEARCH,
    [cand("weak", [{ kind: "free", windows: [] }])],
    cfg({ weak: 0.1 }, 0.2),
    NOW,
  );
  assert.equal(r.choice, "local");
});

test("with no urgency, the best fit wins", () => {
  const r = route(
    RESEARCH,
    [
      cand("a", [{ kind: "free", windows: [] }]),
      cand("b", [{ kind: "free", windows: [] }]),
    ],
    cfg({ a: 0.6, b: 0.9 }),
    NOW,
  );
  assert.equal(r.choice, "b");
});

test("at equal fit, the pool running ahead of pace (u=3) beats the on-pace pool (u=1)", () => {
  const ahead = cand("ahead", [{ kind: "subscription", windows: [fiveHour(40)] }]);
  const onPace = cand("onpace", [{ kind: "subscription", windows: [fiveHour(80)] }]);
  const r = route(RESEARCH, [onPace, ahead], cfg({ ahead: 0.7, onpace: 0.7 }), NOW);
  assert.equal(r.choice, "ahead");
});

test("Review Focus 1: a pool whose weekly window is nearly empty loses to an on-pace pool, even though its 5h window looks wasteful", () => {
  const wasteful = cand("wasteful", [
    { kind: "subscription", windows: [fiveHour(10), weekly(95)] },
  ]);
  const onPace = cand("onpace", [{ kind: "subscription", windows: [fiveHour(80)] }]);
  const r = route(RESEARCH, [wasteful, onPace], cfg({ wasteful: 0.8, onpace: 0.8 }), NOW);
  assert.equal(r.choice, "onpace");
});

test("Review Focus 2: a high-fit pool early in its window at 30% left loses to an on-pace pool", () => {
  const early = cand("early", [
    { kind: "subscription", windows: [fiveHour(70, "2026-12-20T13:30:00.000Z")] },
  ]);
  const onPace = cand("onpace", [{ kind: "subscription", windows: [fiveHour(80)] }]);
  const r = route(RESEARCH, [early, onPace], cfg({ early: 0.95, onpace: 0.5 }), NOW);
  assert.equal(r.choice, "onpace");
});

test("a pool whose estimated units do not fit the tightest window is skipped", () => {
  const tight = cand("tight", [{ kind: "subscription", windows: [weekly(95)] }]);
  const roomy = cand("roomy", [{ kind: "subscription", windows: [weekly(10)] }]);
  const r = route(
    { ...RESEARCH, estUnits: { requests: 10, tokensIn: 0, tokensOut: 0, usd: 0 } },
    [tight, roomy],
    cfg({ tight: 0.9, roomy: 0.5 }),
    NOW,
  );
  assert.equal(r.choice, "roomy");
});

test("a window that resets before the step's estimated duration ends gives no usable headroom", () => {
  const resetsMidStep: WindowState = {
    name: "5h",
    limit: 100,
    used: 50,
    anchor: { kind: "fixed", start: "2026-12-20T13:00:00.000Z", resetAt: "2026-12-20T14:02:00.000Z" },
    ownerReserve: 0,
  };
  const pool = (): Candidate => cand("fixed", [{ kind: "subscription", windows: [resetsMidStep] }]);
  const other = cand("other", [{ kind: "subscription", windows: [] }]);
  const longStep = route(
    { ...RESEARCH, estDurationMs: 5 * 60_000 },
    [pool(), other],
    cfg({ fixed: 0.9, other: 0.3 }),
    NOW,
  );
  assert.equal(longStep.choice, "other");
  const shortStep = route(
    { ...RESEARCH, estDurationMs: 60_000 },
    [pool(), other],
    cfg({ fixed: 0.9, other: 0.3 }),
    NOW,
  );
  assert.equal(shortStep.choice, "fixed");
});

test("the owner reserve is never spent", () => {
  const reserved = cand("reserved", [{ kind: "subscription", windows: [fiveHour(85, FIVE_H_STARTED_4H_AGO, 0.2)] }]);
  const free = cand("free", [{ kind: "free", windows: [] }]);
  const r = route(RESEARCH, [reserved, free], cfg({ reserved: 0.9, free: 0.5 }), NOW);
  assert.equal(r.choice, "free");
});

test("ties go to the cheaper pool", () => {
  const subscription = cand("sub", [{ kind: "subscription", windows: [] }]);
  const free = cand("free", [{ kind: "free", windows: [] }]);
  const r = route(RESEARCH, [subscription, free], cfg({ sub: 0.7, free: 0.7 }), NOW);
  assert.equal(r.choice, "free");
});

test("a metered pool gets no boost and a cost penalty, so a subscription at lower fit can win", () => {
  const metered = cand("metered", [{ kind: "metered", windows: [] }]);
  const sub = cand("sub", [{ kind: "subscription", windows: [] }]);
  const r = route(RESEARCH, [metered, sub], cfg({ metered: 0.9, sub: 0.8 }), NOW);
  assert.equal(r.choice, "sub");
});

test("the old free-first rule is gone: a paid subscription with higher fit and urgency above 1 beats a free pool with lower fit", () => {
  const paid = cand("paid", [{ kind: "subscription", windows: [fiveHour(40)] }]);
  const free = cand("free", [{ kind: "free", windows: [] }]);
  const r = route(RESEARCH, [free, paid], cfg({ paid: 0.9, free: 0.4 }), NOW);
  assert.equal(r.choice, "paid");
});

test("the reason string names the winning terms in plain words", () => {
  const fixedFiveHour: WindowState = {
    name: "5h",
    limit: 100,
    used: 40,
    anchor: { kind: "fixed", start: "2026-12-20T11:00:00.000Z", resetAt: "2026-12-20T17:00:00.000Z" },
    ownerReserve: 0,
  };
  const r = route(
    RESEARCH,
    [cand("claude", [{ kind: "subscription", windows: [fixedFiveHour] }])],
    cfg({ claude: 0.8 }),
    NOW,
  );
  assert.notEqual(r.choice, "local");
  assert.equal(r.reason, "best fit for research; resets in 3h with 60% left");
});
