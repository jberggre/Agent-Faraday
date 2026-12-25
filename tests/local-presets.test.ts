import assert from "node:assert/strict";
import test from "node:test";
import {
  LOCAL_BACKEND_PRESETS,
  findLocalPreset,
} from "../packages/kernel/src/localPresets.ts";

test("LOCAL_BACKEND_PRESETS includes all 5 expected local servers", () => {
  const expectedLabels = ["llama-swap", "llama.cpp", "vLLM", "LM Studio", "Jan"];
  const labels = LOCAL_BACKEND_PRESETS.map((preset) => preset.label);
  assert.equal(LOCAL_BACKEND_PRESETS.length, 5);
  for (const label of expectedLabels) {
    assert.ok(labels.includes(label), `Missing preset label: ${label}`);
  }
});

test("LOCAL_BACKEND_PRESETS uses unique ids and openai-compatible protocol", () => {
  const ids = LOCAL_BACKEND_PRESETS.map((preset) => preset.id);
  assert.equal(new Set(ids).size, ids.length);
  for (const preset of LOCAL_BACKEND_PRESETS) {
    assert.equal(preset.protocol, "openai-compatible");
    assert.ok(preset.notes.length > 0, `Preset ${preset.id} should have notes`);
  }
});

test("LOCAL_BACKEND_PRESETS uses loopback 127.0.0.1 defaultBaseUrl only", () => {
  for (const preset of LOCAL_BACKEND_PRESETS) {
    const parsed = new URL(preset.defaultBaseUrl);
    assert.equal(parsed.protocol, "http:");
    assert.equal(parsed.hostname, "127.0.0.1");
    assert.equal(parsed.pathname, "/v1");
  }
});

test("findLocalPreset returns matching preset and undefined for unknown id", () => {
  for (const preset of LOCAL_BACKEND_PRESETS) {
    assert.deepEqual(findLocalPreset(preset.id), preset);
  }
  assert.equal(findLocalPreset("unknown-server"), undefined);
  assert.equal(findLocalPreset(""), undefined);
});
