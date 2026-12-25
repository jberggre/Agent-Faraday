// Makes one picture: lets go of Faraday's own local models, waits in ComfyUI's queue for its turn,
// keeps the file, and reports a plain result. It never cancels or deletes a render it did not start.
// Faraday's model loads again on its own at the next call, so nothing needs reloading here.

import { randomBytes } from "node:crypto";
import { existsSync, mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import {
  applyPrompt,
  asPreview,
  canAimInterrupt,
  checkNodes,
  checkWorkflow,
  defaultWorkflow,
  listCheckpoints,
  listWorkflowFiles,
  PROMPT_MAX_CHARS,
  readWorkflowFile,
  removeTempCopy,
  type ApiWorkflow,
  type ComfyClient,
  type PictureSettings,
} from "./pictureComfy.ts";
import { createComfyClient, pictureDirFor, readPictureSettings } from "./pictureComfy.ts";
import { releaseForRender } from "./fastEngine.ts";

export type PictureState = "done" | "stopped" | "failed";

export interface PictureRecord {
  id: string;
  prompt: string;
  workflow: string;
  width: number;
  height: number;
  seconds: number;
  state: PictureState;
  file?: string;
  error?: string;
  /** Something the owner should know about a picture that was made. */
  note?: string;
}

export interface ActivePicture {
  id: string;
  prompt: string;
  stage: string;
  startedAt: number;
}

interface Running extends ActivePicture {
  promptId?: string;
  controller: AbortController;
}

let running: Running | null = null;

export function activePicture(): ActivePicture | null {
  if (!running) return null;
  const { id, prompt, stage, startedAt } = running;
  return { id, prompt, stage, startedAt };
}

/** Stops only Faraday's own render. Returns false when that picture is not running. */
export function stopPicture(id: string): boolean {
  if (!running || running.id !== id) return false;
  running.controller.abort();
  return true;
}

export interface RenderDeps {
  comfy: ComfyClient;
  pictureDir: string;
  settings: PictureSettings;
  /** Frees the card before the job is queued. */
  letGo?: (signal: AbortSignal) => Promise<void>;
  /** The run's own Stop. It stops the picture like the card's Stop does. */
  signal?: AbortSignal;
  /** A private chat, or one that has seen the owner's own files. */
  privateChat?: boolean;
  now?: () => number;
  sleep?: (ms: number) => Promise<void>;
  pollMs?: number;
  /** Polls with no trace of the job in the queue or the history before it is called lost. */
  lostAfterPolls?: number;
  /** Called once, when the job is queued, so the chat can show a card with Stop. */
  onStart?: (info: { id: string; prompt: string }) => void;
}

const ID_PATTERN = /^pic-[a-z0-9]{6,40}$/;

export function isPictureId(id: string): boolean {
  return ID_PATTERN.test(id);
}

function newId(): string {
  return `pic-${randomBytes(6).toString("hex")}`;
}

const wait = (ms: number): Promise<void> => new Promise((resolve) => setTimeout(resolve, ms));

function plainError(error: unknown): string {
  return error instanceof Error ? error.message : "Something went wrong.";
}

function failed(base: Omit<PictureRecord, "state">, error: string): PictureRecord {
  return { ...base, state: "failed", error };
}

/** Never throws: every outcome, including a failure, comes back as a record the chat can show. */
export async function makePicture(input: { prompt: string; workflow?: string }, deps: RenderDeps): Promise<PictureRecord> {
  const now = deps.now ?? Date.now;
  const sleep = deps.sleep ?? wait;
  const pollMs = deps.pollMs ?? 1000;
  const lostAfter = deps.lostAfterPolls ?? 8;
  const started = now();
  const prompt = input.prompt.trim();
  // A model that asks for "default" means the usual one, which is the owner's own once they have chosen it.
  const asked = input.workflow?.trim();
  const workflowName = (asked === "default" ? "" : asked) || deps.settings.workflow || "default";
  const base = { id: newId(), prompt, workflow: workflowName, width: 0, height: 0, seconds: 0 };
  const elapsed = (): number => Math.round((now() - started) / 1000);

  if (!deps.settings.enabled) return failed(base, "Pictures are off. Turn them on in the picture card first.");
  if (!prompt) return failed(base, "Say what the picture should show.");
  if (prompt.length > PROMPT_MAX_CHARS) return failed(base, `The prompt is longer than ${PROMPT_MAX_CHARS} characters.`);
  if (running) return failed(base, "A picture is already being made. Wait for it, or press Stop.");

  const controller = new AbortController();
  running = { id: base.id, prompt, stage: "checking ComfyUI", startedAt: started, controller };
  const stop = (): void => controller.abort();
  deps.signal?.addEventListener("abort", stop, { once: true });
  if (deps.signal?.aborted) stop();
  let submitted: string | undefined;
  const stopped = (): PictureRecord => ({ ...base, state: "stopped", seconds: elapsed() });
  try {
    let canAim = false;
    try {
      canAim = canAimInterrupt(await deps.comfy.stats());
    } catch {
      return failed(base, `ComfyUI is not answering at ${deps.comfy.url}. Start ComfyUI on this computer, then try again.`);
    }

    let workflow: ApiWorkflow;
    try {
      const info = await deps.comfy.objectInfo();
      const checkpoints = listCheckpoints(info);
      const checkpoint = checkpoints.includes(deps.settings.checkpoint) ? deps.settings.checkpoint : checkpoints[0] ?? "";
      if (workflowName === "default") {
        // A workflow of the owner's own brings its own models, which need not be checkpoints.
        if (checkpoints.length === 0) return failed(base, "ComfyUI has no checkpoint for the default picture. Add one in ComfyUI, or use your own workflow file.");
        const built = defaultWorkflow({ objectInfo: info, checkpoint, prompt });
        if (!built) return failed(base, "ComfyUI is missing a node the default picture needs. Use your own workflow file instead.");
        workflow = built;
      } else {
        // The name comes from the model: only a file that is really in the workflows folder, never a path.
        if (!listWorkflowFiles(deps.pictureDir).includes(workflowName)) return failed(base, `There is no workflow file named ${workflowName.slice(0, 80)}.`);
        const raw = readWorkflowFile(deps.pictureDir, workflowName);
        const problem = checkWorkflow(raw, deps.settings.allowedNodes);
        if (problem) return failed(base, problem);
        workflow = applyPrompt(raw as ApiWorkflow, prompt);
      }
      const refused = checkNodes(workflow, info, deps.privateChat === true);
      if (refused) return failed(base, refused);
      if (deps.privateChat) workflow = asPreview(workflow);
    } catch {
      // The error's own words can quote the file, so they are not passed on.
      return failed(base, "Could not read the workflow. Check that ComfyUI answers and the file is a saved API workflow.");
    }

    running.stage = "letting go of Faraday's model";
    await deps.letGo?.(controller.signal).catch(() => undefined);
    if (controller.signal.aborted) return stopped();

    const promptId = await deps.comfy.submit(workflow, `faraday-${base.id}`);
    submitted = promptId;
    running.promptId = promptId;
    running.stage = "waiting for its turn in ComfyUI";
    deps.onStart?.({ id: base.id, prompt });
    const limitMs = deps.settings.timeLimitMinutes * 60_000;
    let unseen = 0;

    /** Cancels our own job only. Returns a note when it has to be left running. */
    const cancelOwn = async (): Promise<string> => {
      // Off the waiting line first, so it cannot start after the look below. Both calls name only our own job.
      await deps.comfy.deleteQueued(promptId);
      const queue = await deps.comfy.queue().catch(() => null);
      if (!queue) return "ComfyUI did not answer, so the job may still finish there.";
      if (!queue.queue_running.some((entry) => entry[1] === promptId)) return "";
      if (!canAim) return "This ComfyUI cannot stop one job without risking another program's, so this one will finish in ComfyUI. Version 0.3.57 or later can.";
      await deps.comfy.interrupt(promptId);
      return "";
    };

    for (;;) {
      if (controller.signal.aborted) {
        const left = await cancelOwn();
        return { ...stopped(), ...(left ? { error: `Stopped waiting. ${left}` } : {}) };
      }
      if (now() - started > limitMs) {
        const left = await cancelOwn();
        return failed({ ...base, seconds: elapsed() }, `Stopped at the ${deps.settings.timeLimitMinutes}-minute limit.${left ? ` ${left}` : ""}`);
      }

      const done = await deps.comfy.history(promptId).catch(() => null);
      if (done) {
        if (done.status?.status_str === "error") return failed({ ...base, seconds: elapsed() }, "ComfyUI reported an error while rendering. See the ComfyUI window.");
        const image = Object.values(done.outputs ?? {}).flatMap((out) => out.images ?? [])[0];
        if (!image) return failed({ ...base, seconds: elapsed() }, "ComfyUI finished without a picture.");
        const bytes = await deps.comfy.view(image.filename, image.subfolder, image.type);
        if (bytes.subarray(0, 8).toString("hex") !== "89504e470d0a1a0a") {
          return failed({ ...base, seconds: elapsed() }, "ComfyUI returned a file that is not a PNG.");
        }
        mkdirSync(deps.pictureDir, { recursive: true });
        const file = `${base.id}.png`;
        writeFileSync(join(deps.pictureDir, file), bytes);
        writeFileSync(join(deps.pictureDir, `${base.id}.json`), `${JSON.stringify({ prompt, workflow: workflowName, createdAt: new Date(now()).toISOString() }, null, 2)}\n`);
        let note: string | undefined;
        if (deps.privateChat) {
          const temp = image.type === "temp" ? await deps.comfy.tempDir().catch(() => null) : null;
          if (!temp || !removeTempCopy(temp, image.subfolder, image.filename, bytes)) note = "ComfyUI still holds its own temporary copy until it restarts.";
        }
        return { ...base, ...(note ? { note } : {}), state: "done", file, seconds: elapsed(), width: sizeOf(workflow).width, height: sizeOf(workflow).height };
      }

      const queue = await deps.comfy.queue().catch(() => null);
      if (queue && queue.queue_running.some((entry) => entry[1] === promptId)) {
        running.stage = "rendering";
        unseen = 0;
      } else if (queue && queue.queue_pending.some((entry) => entry[1] === promptId)) {
        const ahead = queue.queue_pending.findIndex((entry) => entry[1] === promptId);
        running.stage = ahead === 0 ? "next in ComfyUI's queue" : `waiting for ${ahead} other job${ahead === 1 ? "" : "s"} in ComfyUI's queue`;
        unseen = 0;
      } else {
        unseen += 1;
        if (unseen >= lostAfter) return failed({ ...base, seconds: elapsed() }, "ComfyUI lost the job. Try again.");
      }
      await (deps.sleep ?? sleep)(pollMs);
    }
  } catch (error) {
    return failed({ ...base, seconds: elapsed() }, plainError(error));
  } finally {
    deps.signal?.removeEventListener("abort", stop);
    // ComfyUI's history holds the prompt, and anything that can reach ComfyUI can read it.
    if (deps.privateChat && submitted) await deps.comfy.forget(submitted).catch(() => undefined);
    running = null;
  }
}

/** The size the workflow asks for, when it is in the plain default layout. Other workflows report 0. */
function sizeOf(workflow: ApiWorkflow): { width: number; height: number } {
  const latent = Object.values(workflow).find((n) => n.class_type === "EmptyLatentImage");
  return { width: Number(latent?.inputs.width) || 0, height: Number(latent?.inputs.height) || 0 };
}

export function pictureFileExists(pictureDir: string, id: string): boolean {
  return isPictureId(id) && existsSync(join(pictureDir, `${id}.png`));
}

/** The entry the tools use: reads the owner's settings, then makes one picture. */
export function makePictureForConfig(
  configDir: string,
  input: { prompt: string; workflow?: string },
  run: Pick<RenderDeps, "onStart" | "signal" | "privateChat"> & { ollamaUrl: string },
): Promise<PictureRecord> {
  const settings = readPictureSettings(configDir);
  const { ollamaUrl, ...rest } = run;
  return makePicture(input, { comfy: createComfyClient(settings.url), pictureDir: pictureDirFor(configDir), settings, letGo: (signal) => releaseForRender(ollamaUrl, signal), ...rest });
}

/** Failures that asking again can fix. Any other one is for the owner, so it ends the run. */
export function canTryAgain(record: PictureRecord): boolean {
  return record.error === "Say what the picture should show." || (record.error ?? "").startsWith("The prompt is longer");
}

/** "Change it": the description so far, then what is different. Nothing is dropped, however often it is changed. */
export function addChange(description: string, change: string): string {
  const before = description.trim().replace(/[\s.,;]+$/, "");
  return before ? `${before}. ${change.trim()}` : change.trim();
}
