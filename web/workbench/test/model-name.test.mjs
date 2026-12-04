import test from "node:test";
import assert from "node:assert/strict";

import { describeModel } from "../components/model-name.js";
import { modelLabel } from "../team-draft.js";

test("dense and MoE Gemma 4 read differently", () => {
  const dense = describeModel("gemma4:12b");
  const moe = describeModel("gemma4:26b-a4b");
  assert.equal(dense.text, "Gemma 4 · 12B dense");
  assert.equal(moe.text, "Gemma 4 · 26B MoE (4B active)");
  assert.equal(dense.kind, "dense");
  assert.equal(moe.kind, "moe");
  assert.notEqual(dense.text, moe.text);
});

test("the provider prefix and quantisation do not change the label", () => {
  assert.equal(describeModel("ollama:gemma4:12b").text, "Gemma 4 · 12B dense");
  assert.equal(describeModel("gemma4:12b-it-q4_K_M").text, "Gemma 4 · 12B dense");
  assert.equal(describeModel("qwen3.6:35b-a3b").text, "Qwen 3.6 · 35B MoE (3B active)");
});

test("a tag with no size keeps only the family; hosted ids pass through", () => {
  assert.equal(describeModel("gemma4:latest").text, "Gemma 4");
  assert.equal(describeModel("gemma4").text, "Gemma 4");
  assert.equal(describeModel("claude-sonnet-4").text, "claude-sonnet-4");
  assert.equal(describeModel("").text, "");
  assert.equal(describeModel("none").text, "");
});

test("team cards use the same label and still say local or cloud", () => {
  assert.equal(modelLabel("gemma4:12b", []), "Gemma 4 · 12B dense · local");
  assert.equal(modelLabel("gemma4:26b-a4b", []), "Gemma 4 · 26B MoE (4B active) · local");
  assert.equal(modelLabel("none", []), "no model");
});

test("hf.co GGUF tags show readable family, size, and dense/MoE instead of raw paths", () => {
  assert.equal(describeModel("hf.co/unsloth/gemma-4-12b-it-GGUF:Q4_K_M").text, "Gemma 4 · 12B dense");
  assert.equal(describeModel("hf.co/unsloth/gemma-4-26b-a4b-it-GGUF:Q4_K_M").text, "Gemma 4 · 26B MoE (4B active)");
  assert.equal(describeModel("hf.co/bartowski/Qwen3-30B-A3B-GGUF:Q4_K_M").text, "Qwen 3 · 30B MoE (3B active)");
});
