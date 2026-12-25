// Installed Ollama models for the setup wizard: capabilities, fit estimate, load measurement and tool probe.
// Estimates are labelled as estimates until a real load (GET /api/ps) or tool probe has run.

import type { ModelFitRecord, OllamaModelInfo, SetupFit, SetupMachine, SetupModel } from "@faraday/protocol";
import { listOllamaModels } from "../models.ts";

const MIB = 1024 * 1024;
/** RAM and VRAM kept free for the OS and the app when estimating whether a model fits. */
export const HEADROOM_MB = 6 * 1024;
/** Graphics memory a model needs besides its file, for the conversation and the desktop. */
export const GPU_HEADROOM_MB = 1536;

export interface InstalledModel {
  name: string;
  digest: string;
  sizeMb: number;
  parameterSize?: string;
  quantization?: string;
  contextLength?: number;
  capabilities: string[];
}

/** Embedding-only models cannot chat, so they are not offered. Unknown capabilities are kept. */
export function isChatModel(capabilities: string[]): boolean {
  if (capabilities.length === 0) return true;
  return capabilities.includes("completion");
}

export async function showCapabilities(baseUrl: string, name: string, timeoutMs: number): Promise<string[] | undefined> {
  try {
    const res = await fetch(`${baseUrl}/api/show`, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ model: name }),
      signal: AbortSignal.timeout(timeoutMs),
    });
    if (!res.ok) return undefined;
    const data = (await res.json()) as { capabilities?: unknown };
    if (!Array.isArray(data.capabilities)) return undefined;
    return data.capabilities.filter((c): c is string => typeof c === "string");
  } catch {
    return undefined;
  }
}

/** Lists installed chat-capable models. Capabilities come from /api/show, falling back to /api/tags. */
export async function listInstalledModels(baseUrl: string, timeoutMs = 2500): Promise<InstalledModel[]> {
  const base = baseUrl.replace(/\/$/, "");
  const tags: OllamaModelInfo[] = await listOllamaModels(base, timeoutMs);
  const capsList = await Promise.all(tags.map((model) => showCapabilities(base, model.name, timeoutMs)));
  const models: InstalledModel[] = [];
  tags.forEach((model, index) => {
    const capabilities = capsList[index] ?? model.capabilities;
    if (!isChatModel(capabilities)) return;
    models.push({
      name: model.name,
      digest: model.digest ?? `name:${model.name}`,
      sizeMb: Math.round(model.size / MIB),
      parameterSize: model.parameterSize,
      quantization: model.quantization,
      contextLength: model.contextLength,
      capabilities,
    });
  });
  return models;
}

/**
 * Estimate only, from the file size. Fits on the graphics card: should_run. Fits only with normal memory added: slow.
 * Without a card everything runs on the processor, so there it is should_run or wont_fit. MoE models can be faster than this says.
 */
export function estimateFit(sizeMb: number, machine: Pick<SetupMachine, "gpu" | "ramMb">): { fit: "should_run" | "slow" | "wont_fit"; detail: string } {
  const vram = machine.gpu?.vramMb ?? 0;
  const budget = vram + machine.ramMb - HEADROOM_MB;
  const size = `${(sizeMb / 1024).toFixed(1)} GB`;
  if (vram > 0 && sizeMb <= vram - GPU_HEADROOM_MB) {
    return { fit: "should_run", detail: `Should fit on the graphics card: ${size} of ${(vram / 1024).toFixed(1)} GB. Not tested yet.` };
  }
  if (vram > 0 && sizeMb <= budget) {
    return { fit: "slow", detail: `Too big for the graphics card: the model is ${size} and also needs about ${(GPU_HEADROOM_MB / 1024).toFixed(1)} GB of working space, and the card has ${(vram / 1024).toFixed(1)} GB. The rest would use normal memory, so expect it to be slow. Not tested yet.` };
  }
  if (sizeMb <= budget) {
    return {
      fit: "should_run",
      detail: `Estimated to fit: file is ${sizeMb} MB, and about ${Math.max(budget, 0)} MB of memory is free for it. Not tested yet.`,
    };
  }
  return { fit: "wont_fit", detail: `Estimated too large: ${sizeMb} MB file, about ${Math.max(budget, 0)} MB usable.` };
}

/** Turns an /api/ps entry into a measured fit. Fully on GPU is runs_great, anything else that loaded is runs. */
export function measureLoaded(entry: { size: number; size_vram: number }): { fit: "runs_great" | "runs"; detail: string } {
  const sizeMb = Math.round(entry.size / MIB);
  if (entry.size > 0 && entry.size_vram >= entry.size) {
    return { fit: "runs_great", detail: `Loaded fully on the GPU (${sizeMb} MB).` };
  }
  const vramPart = Math.round(entry.size_vram / MIB);
  return {
    fit: "runs",
    detail: entry.size_vram > 0 ? `Loaded partly on the GPU: ${vramPart} MB of ${sizeMb} MB.` : `Loaded on the CPU (${sizeMb} MB). Works, but slower.`,
  };
}

export async function readLoaded(baseUrl: string, timeoutMs = 2500): Promise<Array<{ name: string; digest?: string; size: number; size_vram: number }>> {
  const res = await fetch(`${baseUrl.replace(/\/$/, "")}/api/ps`, { signal: AbortSignal.timeout(timeoutMs) });
  if (!res.ok) return [];
  const data = (await res.json()) as { models?: Array<{ name?: string; model?: string; digest?: string; size?: number; size_vram?: number }> };
  return (data.models ?? []).map((m) => ({
    name: m.name ?? m.model ?? "",
    digest: m.digest,
    size: typeof m.size === "number" ? m.size : 0,
    size_vram: typeof m.size_vram === "number" ? m.size_vram : 0,
  }));
}

/** One-shot tool probe. A model passes only if it returns a lookup_count call with value 7. */
export async function probeToolCall(baseUrl: string, model: string, timeoutMs = 60_000): Promise<{ ok: boolean; detail: string }> {
  const body = {
    model,
    stream: false,
    think: false,
    messages: [{ role: "user", content: "Call the lookup_count tool with value 7. Do not answer in text. Return only the tool call." }],
    tools: [
      {
        type: "function",
        function: {
          name: "lookup_count",
          description: "Return a count for a value.",
          parameters: { type: "object", properties: { value: { type: "number" } }, required: ["value"] },
        },
      },
    ],
    options: { temperature: 0, num_ctx: 4096 },
  };
  try {
    const res = await fetch(`${baseUrl.replace(/\/$/, "")}/api/chat`, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify(body),
      signal: AbortSignal.timeout(timeoutMs),
    });
    if (!res.ok) return { ok: false, detail: `Tool probe got HTTP ${res.status}.` };
    const data = (await res.json()) as { message?: { tool_calls?: Array<{ function?: { name?: string; arguments?: Record<string, unknown> } }>; content?: string } };
    const call = (data.message?.tool_calls ?? []).find((c) => c.function?.name === "lookup_count");
    const value = call?.function?.arguments?.value;
    if (call && (value === 7 || value === "7")) return { ok: true, detail: "Tool call passed." };
    return { ok: false, detail: call ? "Model called the tool with wrong arguments." : "Model did not call the tool." };
  } catch (error) {
    return { ok: false, detail: `Tool probe failed: ${error instanceof Error ? error.message : String(error)}` };
  }
}

/** Combines installed info, the machine estimate and any stored measurement into one SetupModel. */
export function classifyModel(model: InstalledModel, machine: Pick<SetupMachine, "gpu" | "ramMb">, stored?: ModelFitRecord): SetupModel {
  const tools = model.capabilities.includes("tools");
  const base = { name: model.name, digest: model.digest, sizeMb: model.sizeMb, parameterSize: model.parameterSize, quantization: model.quantization, contextLength: model.contextLength, capabilities: model.capabilities, tools };
  if (stored && stored.digest === model.digest) {
    return { ...base, fit: stored.fit as SetupFit, measured: true, detail: stored.detail };
  }
  if (model.capabilities.length > 0 && !tools) {
    return { ...base, fit: "no_tools", measured: false, detail: "Ollama reports no tool support for this model." };
  }
  const est = estimateFit(model.sizeMb, machine);
  return { ...base, fit: est.fit, measured: false, detail: est.detail };
}

const FIT_ORDER: SetupFit[] = ["runs_great", "should_run", "runs", "slow", "no_tools", "wont_fit", "wont_run"];

/** Models that suit this computer first. Within one kind the order stays as Ollama gave it. */
export function bestFitFirst(models: SetupModel[]): SetupModel[] {
  return [...models].sort((a, b) => FIT_ORDER.indexOf(a.fit) - FIT_ORDER.indexOf(b.fit));
}
