export interface PictureBody {
  id: string;
  prompt: string;
  workflow: string;
  width: number;
  height: number;
  seconds: number;
  state: "done" | "stopped" | "failed" | "running";
  file?: string;
  error?: string;
  note?: string;
}

export interface PictureStatus {
  enabled: boolean;
  confirmed: boolean;
  url: string;
  workflow: string;
  workflows: string[];
  checkpoints: string[];
  comfyOnline: boolean;
  timeLimitMinutes: number;
  test: null | { state: "running" } | PictureBody;
  active: null | { id: string; stage: string; startedAt: number; prompt: string };
}

export function parsePictureBody(text: string): PictureBody | null {
  try {
    const value = JSON.parse(text) as Partial<PictureBody> | null;
    if (!value || typeof value.id !== "string" || typeof value.prompt !== "string") return null;
    if (value.state !== "done" && value.state !== "stopped" && value.state !== "failed" && value.state !== "running") return null;
    return value as PictureBody;
  } catch {
    return null;
  }
}
