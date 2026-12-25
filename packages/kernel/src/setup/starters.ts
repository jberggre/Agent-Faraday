// Models setup offers to someone who has none. Names and sizes are from the Ollama library, December 2026.
// Sizes are rounded up; the download itself shows Ollama's own number.

import type { SetupMachine, SetupStarter, SetupSuggestion } from "@faraday/protocol";
import { estimateFit } from "./models.ts";

export const STARTERS: ReadonlyArray<Pick<SetupStarter, "name" | "sizeMb" | "note">> = [
  { name: "gemma4:12b", sizeMb: 8 * 1024, note: "The model Faraday is tested with most. Best with 12 GB of graphics memory or more." },
  { name: "qwen3.5:4b", sizeMb: 4 * 1024, note: "Smaller, for less memory or no graphics card. Not tested with Faraday yet, so expect weaker results." },
];

/** Graphics memory from which the larger model is the one to begin with. Cards sold as 12 GB report a little less. */
const LARGE_VRAM_MB = 11_500;

export function startersFor(machine: Pick<SetupMachine, "gpu" | "ramMb">): SetupStarter[] {
  const first = (machine.gpu?.vramMb ?? 0) >= LARGE_VRAM_MB ? "gemma4:12b" : "qwen3.5:4b";
  return STARTERS.map((starter) => {
    const { fit, detail } = estimateFit(starter.sizeMb, machine);
    return { ...starter, fit, detail, recommended: starter.name === first && fit !== "wont_fit" };
  });
}

interface Listed extends Pick<SetupSuggestion, "name" | "sizeMb" | "publisher" | "license" | "note"> {
  /** Small models are only listed where the larger ones do not fit. */
  small?: boolean;
}

const gbToMb = (gb: number): number => Math.round(gb * 1024);

/**
 * The built-in list, best first. It needs no search. Names and download sizes are from ollama.com/library and the
 * licenses from each maker's page on Hugging Face, checked December 24, 2026. All of them can use tools.
 */
export const SUGGESTED: ReadonlyArray<Listed> = [
  { name: "gemma4:12b", sizeMb: gbToMb(8), publisher: "Google", license: "Apache 2.0", note: "All-round: chat, writing, code and reading images. The model Faraday is tested with most." },
  { name: "qwen3.5:9b", sizeMb: gbToMb(6.6), publisher: "Qwen (Alibaba)", license: "Apache 2.0", note: "All-round, with many languages and images. Leaves more room on the card. Not tested with Faraday yet." },
  { name: "ministral-3:14b", sizeMb: gbToMb(9.1), publisher: "Mistral AI", license: "Apache 2.0", note: "General chat and writing, European languages and images. Not tested with Faraday yet." },
  { name: "gpt-oss:20b", sizeMb: gbToMb(14), publisher: "OpenAI", license: "Apache 2.0", note: "Thinks problems through before answering. Text only. Not tested with Faraday yet." },
  { name: "qwen3.8:27b", sizeMb: gbToMb(19), publisher: "Qwen (Alibaba)", license: "Apache 2.0", note: "Stronger at hard coding jobs, and needs a large card. Not tested with Faraday yet." },
  { name: "qwen3.5:4b", sizeMb: gbToMb(4), publisher: "Qwen (Alibaba)", license: "Apache 2.0", small: true, note: "Small all-round model for less memory or no graphics card. Expect weaker results." },
  { name: "granite4.1:8b", sizeMb: gbToMb(5.3), publisher: "IBM", license: "Apache 2.0", small: true, note: "Following instructions and using tools. Text only. Not tested with Faraday yet." },
  { name: "granite4.1:3b", sizeMb: gbToMb(2.1), publisher: "IBM", license: "Apache 2.0", small: true, note: "Very small, for short simple jobs. Text only. Expect weak results." },
];

/** "unsloth/Gemma-4-12B-it-qat-GGUF" and "gemma4:12b" both become "gemma412b", to tell copies of one model apart. */
export function familyOf(name: string): string {
  return name
    .slice(name.lastIndexOf("/") + 1)
    .toLowerCase()
    .replace(/[-_.]?gguf$/, "")
    .replace(/-(qat|unquantized|q4)([-_].*)?$/, "")
    .replace(/-(it|instruct)(?=-|$)/, "")
    .replace(/[^a-z0-9]/g, "");
}

export const STARTER_FAMILIES: readonly string[] = SUGGESTED.map((s) => familyOf(s.name));

/** Shortest list that still offers a choice. */
const ENOUGH = 3;
const SHOWN = 6;
const TOO_BIG_SHOWN = 2;

export function suggestionsFor(machine: Pick<SetupMachine, "gpu" | "ramMb">, installed: readonly string[]): SetupSuggestion[] {
  const have = new Set(installed.map((n) => (n.includes(":") ? n : `${n}:latest`)));
  const all = SUGGESTED.map((s) => ({ ...s, ...estimateFit(s.sizeMb, machine), installed: have.has(s.name), recommended: false }));
  const large = (machine.gpu?.vramMb ?? 0) >= LARGE_VRAM_MB;
  const wanted = [...(large ? ["gemma4:12b"] : []), "qwen3.5:4b", "granite4.1:3b"];
  const first = wanted.map((name) => all.find((s) => s.name === name && s.fit === "should_run")).find(Boolean);
  if (first) first.recommended = true;
  const fits = all.filter((s) => s.fit === "should_run");
  const big = fits.filter((s) => !s.small);
  const good = big.length >= ENOUGH ? big : fits;
  const tooBig = all.filter((s) => s.fit !== "should_run" && !s.small).slice(0, TOO_BIG_SHOWN);
  const chosen = good.filter((s) => s !== first).slice(0, SHOWN - tooBig.length - (first ? 1 : 0));
  return [...(first ? [first] : []), ...chosen, ...tooBig].map(({ small: _small, ...suggestion }) => suggestion);
}
