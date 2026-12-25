import test from "node:test";
import assert from "node:assert/strict";
import {
  createThermalGuard,
  DEFAULT_THERMAL_THRESHOLDS,
  evaluateThermal,
  INITIAL_THERMAL_STATE,
} from "../packages/kernel/src/thermalGuard.ts";

test("normal temperatures remain unpaused", () => {
  const next = evaluateThermal(INITIAL_THERMAL_STATE, { gpuC: 55, cpuC: 60 });
  assert.equal(next.paused, false);
  assert.equal(next.reason, undefined);
  assert.equal(next.gpuC, 55);
  assert.equal(next.cpuC, 60);
});

test("GPU pauses at 78C, stays paused at 74C, and resumes at 70C", () => {
  const paused = evaluateThermal(INITIAL_THERMAL_STATE, { gpuC: 78, cpuC: 60 });
  assert.equal(paused.paused, true);
  assert.ok(paused.reason?.includes("GPU 78C >= 78C"));
  assert.equal(paused.gpuC, 78);

  const hysteresis = evaluateThermal(paused, { gpuC: 74, cpuC: 60 });
  assert.equal(hysteresis.paused, true);
  assert.equal(hysteresis.reason, paused.reason);
  assert.equal(hysteresis.gpuC, 74);

  const resumed = evaluateThermal(hysteresis, { gpuC: 70, cpuC: 60 });
  assert.equal(resumed.paused, false);
  assert.equal(resumed.reason, undefined);
  assert.equal(resumed.gpuC, 70);
});

test("CPU pauses at 95C and resumes at 85C", () => {
  const paused = evaluateThermal(INITIAL_THERMAL_STATE, { gpuC: 50, cpuC: 95 });
  assert.equal(paused.paused, true);
  assert.ok(paused.reason?.includes("CPU 95C >= 95C"));

  const stillPaused = evaluateThermal(paused, { gpuC: 50, cpuC: 90 });
  assert.equal(stillPaused.paused, true);

  const resumed = evaluateThermal(stillPaused, { gpuC: 50, cpuC: 85 });
  assert.equal(resumed.paused, false);
  assert.equal(resumed.reason, undefined);
});

test("missing and NaN readings are handled gracefully", () => {
  const empty = evaluateThermal(INITIAL_THERMAL_STATE, {});
  assert.equal(empty.paused, false);
  assert.equal(empty.gpuC, undefined);
  assert.equal(empty.cpuC, undefined);

  const bad = evaluateThermal(INITIAL_THERMAL_STATE, { gpuC: Number.NaN, cpuC: null });
  assert.equal(bad.paused, false);
  assert.equal(bad.gpuC, undefined);
  assert.equal(bad.cpuC, undefined);

  const paused = evaluateThermal(INITIAL_THERMAL_STATE, { gpuC: 80 });
  assert.equal(paused.paused, true);
  const afterMissing = evaluateThermal(paused, { gpuC: Number.NaN, cpuC: undefined });
  assert.equal(afterMissing.paused, true);
  assert.equal(afterMissing.reason, paused.reason);
  const afterNull = evaluateThermal(paused, { gpuC: null, cpuC: null });
  assert.equal(afterNull.paused, true);
});

test("custom thresholds and injected reader work via createThermalGuard", async () => {
  const readings = [{ gpuC: 65 }, { gpuC: 72 }, { gpuC: 68 }, { gpuC: 60 }];
  let i = 0;
  const guard = createThermalGuard({
    reader: () => readings[i++] ?? {},
    thresholds: { gpuPauseC: 70, gpuResumeC: 62 },
  });

  assert.equal(DEFAULT_THERMAL_THRESHOLDS.gpuPauseC, 78);
  assert.equal((await guard.sample()).paused, false);
  assert.equal((await guard.sample()).paused, true);
  assert.equal((await guard.sample()).paused, true);
  assert.equal((await guard.sample()).paused, false);
  assert.equal(guard.getState().gpuC, 60);
  assert.equal(guard.reset().paused, false);
});
