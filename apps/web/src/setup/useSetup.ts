import { useCallback, useEffect, useState } from "react";
import type { SetupCategory, SetupFit, SetupState } from "@faraday/protocol";
import { apiGet } from "../api.ts";
import type { Tone } from "../ui.tsx";

export const CATEGORY_ORDER: SetupCategory[] = ["bugs", "code", "tools", "instructions"];

export const CATEGORY_LABEL: Record<SetupCategory, string> = {
  bugs: "Fixes bugs",
  code: "Writes code",
  tools: "Uses tools",
  instructions: "Follows instructions",
};

/** Measured states say so. Estimates are labelled as estimates. */
export const FIT_LABEL: Record<SetupFit, { label: string; tone: Tone; hint: string }> = {
  runs_great: { label: "Runs great", tone: "ok", hint: "Measured: the whole model runs on the graphics card." },
  runs: { label: "Runs", tone: "info", hint: "Measured: it runs, but part of it uses the processor, so it is slower." },
  should_run: { label: "Likely fits", tone: "info", hint: "A guess from its file size and your memory. Not tested yet." },
  slow: { label: "Runs slowly", tone: "warn", hint: "An estimate: it is too big for your graphics card, so part of it would use normal memory." },
  wont_fit: { label: "Probably too big", tone: "bad", hint: "An estimate: it is bigger than your graphics card and memory together." },
  wont_run: { label: "Won't run", tone: "bad", hint: "Measured: loading it failed on this computer." },
  no_tools: { label: "No tool support", tone: "warn", hint: "Chats work, but it cannot use Faraday's tools such as editing files or running commands." },
};

export function gb(mb: number): string {
  return `${(mb / 1024).toFixed(1)} GB`;
}

export function secs(value: number | null | undefined): string {
  if (value === null || value === undefined) return "—";
  return value < 10 ? `${value.toFixed(1)}s` : `${Math.round(value)}s`;
}

/** Backend timestamps are milliseconds. */
export function fmtMs(ms?: number | null): string {
  if (!ms) return "—";
  return new Date(ms).toLocaleString();
}

export function hasResults(state: SetupState): boolean {
  return state.results.models.some((m) => m.mode !== null);
}

/** Models a benchmark can use: anything that may load. */
export function benchableModels(state: SetupState): string[] {
  return state.models.filter((m) => m.fit !== "wont_fit" && m.fit !== "wont_run").map((m) => m.name);
}

/** false only when a tool check failed, or Ollama lists what the model can do and tools are not in it. */
export function mayUseTools(model: { fit: SetupFit; capabilities?: string[] }): boolean {
  return model.fit !== "no_tools" && !(model.capabilities?.length && !model.capabilities.includes("tools"));
}

/** The models ticked for a test at first: not the slow ones or those without tools, unless there is nothing else. */
export function benchedByDefault(state: SetupState): string[] {
  const usable = benchableModels(state);
  const quick = usable.filter((name) => {
    const model = state.models.find((m) => m.name === name);
    return model !== undefined && model.fit !== "slow" && mayUseTools(model);
  });
  return quick.length > 0 ? quick : usable;
}

/** Turns a raw API message into plain words. The raw text stays available for detail. */
export function friendlyError(message: string): string {
  // First, because "Could not reach Hugging Face: fetch failed" must not be read as Ollama being down.
  if (/hugging face|huggingface/i.test(message)) {
    return "Could not reach Hugging Face. Check your internet connection and try again.";
  }
  if (/ollama|ECONNREFUSED|fetch failed|did not answer/i.test(message)) {
    return "Ollama is not running, or Faraday cannot reach it. Start Ollama, then try again.";
  }
  if (/chat run|chat is|still running|active run/i.test(message)) {
    return "A chat is still running. Wait for it to finish, then start the test.";
  }
  if (/already running/i.test(message)) {
    return "A test or download is already running. Wait for it to finish.";
  }
  return message;
}

/**
 * Loads GET /api/setup. While a benchmark or download runs, polls every 2 seconds.
 * The job lives in the daemon, so reopening the page picks up where it is.
 */
export function useSetup() {
  const [state, setState] = useState<SetupState | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      setState(await apiGet<SetupState>("/setup"));
      setLoadError(null);
    } catch (error) {
      setLoadError(error instanceof Error ? error.message : String(error));
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const busy = state?.job.status === "running" || state?.pull.status === "running";
  useEffect(() => {
    if (!busy) return;
    const timer = window.setInterval(() => void load(), 2000);
    return () => window.clearInterval(timer);
  }, [busy, load]);

  return { state, loadError, load };
}
