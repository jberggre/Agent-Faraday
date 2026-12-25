export type LocalBackendPresetId =
  | "llama-swap"
  | "llama.cpp"
  | "vllm"
  | "lm-studio"
  | "jan";

export interface LocalBackendPreset {
  readonly id: LocalBackendPresetId;
  readonly label: string;
  readonly defaultBaseUrl: string;
  readonly protocol: "openai-compatible";
  readonly notes: string;
}

export const LOCAL_BACKEND_PRESETS: readonly LocalBackendPreset[] = [
  {
    id: "llama-swap",
    label: "llama-swap",
    defaultBaseUrl: "http://127.0.0.1:8080/v1",
    protocol: "openai-compatible",
    notes: "Model-swapping proxy for llama.cpp and other local inference servers.",
  },
  {
    id: "llama.cpp",
    label: "llama.cpp",
    defaultBaseUrl: "http://127.0.0.1:8080/v1",
    protocol: "openai-compatible",
    notes: "Default llama-server OpenAI-compatible endpoint.",
  },
  {
    id: "vllm",
    label: "vLLM",
    defaultBaseUrl: "http://127.0.0.1:8000/v1",
    protocol: "openai-compatible",
    notes: "High-throughput local serving engine with OpenAI-compatible API.",
  },
  {
    id: "lm-studio",
    label: "LM Studio",
    defaultBaseUrl: "http://127.0.0.1:1234/v1",
    protocol: "openai-compatible",
    notes: "Desktop app local server with OpenAI-compatible endpoints.",
  },
  {
    id: "jan",
    label: "Jan",
    defaultBaseUrl: "http://127.0.0.1:1337/v1",
    protocol: "openai-compatible",
    notes: "Offline-first desktop client exposing a local OpenAI-compatible API.",
  },
] as const;

export function findLocalPreset(id: string): LocalBackendPreset | undefined {
  return LOCAL_BACKEND_PRESETS.find((preset) => preset.id === id);
}
