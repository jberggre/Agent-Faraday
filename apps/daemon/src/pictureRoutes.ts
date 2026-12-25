// Picture routes: the picture card's status, the one-time setup, Stop for Faraday's own render, and the PNG file.
// The server checks the token before these run. Only the loopback address is ever called.
import { lstatSync, readFileSync } from "node:fs";
import { join } from "node:path";
import type { FaradayService } from "@faraday/kernel";
// Relative imports: the picture modules are not in the package index.
import { createComfyClient, isLoopbackUrl, PROMPT_MAX_CHARS, listCheckpoints, listWorkflowFiles, pictureDirFor, readPictureSettings, writePictureSettings, type PictureSettings } from "../../../packages/kernel/src/pictureComfy.ts";
import { activePicture, addChange, isPictureId, makePictureForConfig, pictureFileExists, stopPicture, type PictureRecord } from "../../../packages/kernel/src/pictureRender.ts";
import { reviewWorkflow, saveWorkflow, workflowNameFrom } from "../../../packages/kernel/src/pictureWorkflow.ts";
import { isPrivateChat } from "./chatDelete.ts";

export interface PictureRouteResult {
  status: number;
  body: Record<string, unknown>;
}

const PROBE_MS = 3000;

async function statusBody(service: FaradayService): Promise<Record<string, unknown>> {
  const configDir = service.config.configDir;
  const settings = readPictureSettings(configDir);
  const comfy = createComfyClient(settings.url, fetch, PROBE_MS);
  const online = await comfy.stats().then(() => true, () => false);
  const checkpoints = online ? listCheckpoints(await comfy.objectInfo().catch(() => ({}))) : [];
  const active = activePicture();
  return {
    ...settings,
    comfyOnline: online,
    checkpoints,
    workflows: ["default", ...listWorkflowFiles(pictureDirFor(configDir))],
    active: active ? { ...active } : null,
    test: lastTest,
  };
}

/** The last test picture from the card, or "running". */
let lastTest: PictureRecord | { state: "running" } | null = null;

function makeTest(service: FaradayService): PictureRouteResult {
  const configDir = service.config.configDir;
  if (!readPictureSettings(configDir).enabled) return { status: 409, body: { ok: false, error: "Pictures are off." } };
  if (activePicture() || lastTest?.state === "running") return { status: 409, body: { ok: false, error: "A picture is already being made. Wait for it, or press Stop." } };
  lastTest = { state: "running" };
  void makePictureForConfig(configDir, { prompt: "a red apple on a wooden table" }, { ollamaUrl: service.config.config.models.ollamaUrl }).then((record) => (lastTest = record));
  return { status: 202, body: { ok: true } };
}

/** Takes a chosen workflow file. Nodes not allowed yet are only named, unless the owner's yes lists every one of them. */
async function takeWorkflow(service: FaradayService, body: Record<string, unknown>): Promise<PictureRouteResult> {
  const configDir = service.config.configDir;
  const settings = readPictureSettings(configDir);
  const refuse = (error: string): PictureRouteResult => ({ status: 400, body: { ok: false, error } });
  if (!settings.enabled) return refuse("Turn pictures on first.");
  if (typeof body.text !== "string" || body.text.length > 500_000) return refuse("That file is too large to be a workflow.");
  const info = await createComfyClient(settings.url, fetch, PROBE_MS).objectInfo().catch(() => null);
  if (!info) return refuse(`ComfyUI is not answering at ${settings.url}. Start it on this computer, then try again.`);
  const review = reviewWorkflow(body.text, info, settings.allowedNodes);
  if (review.problem || !review.workflow) return refuse(review.problem ?? "That file can't be used.");
  const yes = Array.isArray(body.allow) ? body.allow : [];
  if (review.needed.some((node) => !yes.includes(node.name))) return { status: 200, body: { ok: true, needed: review.needed } };
  const name = workflowNameFrom(String(body.fileName ?? ""));
  saveWorkflow(pictureDirFor(configDir), name, review.workflow);
  const added = review.needed.map((node) => node.name);
  writePictureSettings(configDir, { ...readPictureSettings(configDir), workflow: name, ...(added.length ? { allowedNodes: [...(settings.allowedNodes ?? []), ...added] } : {}) });
  service.audit("pictures.workflow", `The owner chose the picture workflow ${name}${added.length ? ` and allowed: ${added.join(", ").slice(0, 400)}` : ""}`);
  lastTest = null;
  return { status: 200, body: { ok: true, saved: name } };
}

/** Chats with a picture being made from a card button. */
export const renderingFor = new Set<string>();

/** The card's Make another and Change it: the owner's own act, so it renders without asking a model. */
function makeFromCard(service: FaradayService, body: Record<string, unknown>): PictureRouteResult {
  const configDir = service.config.configDir;
  const sessionId = String(body.sessionId ?? "");
  const session = service.sessions.getSession(sessionId);
  if (!session) return { status: 404, body: { ok: false, error: "That chat is gone." } };
  const given = String(body.prompt ?? "").trim();
  const change = String(body.change ?? "").trim();
  if (!given) return { status: 400, body: { ok: false, error: "Say what the picture should show." } };
  const prompt = change ? addChange(given, change) : given;
  if (prompt.length > PROMPT_MAX_CHARS) return { status: 400, body: { ok: false, error: `The description with this change is longer than ${PROMPT_MAX_CHARS} characters. Ask for the picture again in fewer words.` } };
  if (!readPictureSettings(configDir).enabled) return { status: 409, body: { ok: false, error: "Pictures are off." } };
  if (activePicture()) return { status: 409, body: { ok: false, error: "A picture is already being made. Wait for it, or press Stop." } };
  renderingFor.add(sessionId);
  void makePictureForConfig(configDir, { prompt, ...(typeof body.workflow === "string" && body.workflow ? { workflow: body.workflow } : {}) }, {
    onStart: (info) => service.emitEvent(sessionId, undefined, "note", { kind: "picture-progress", id: info.id, prompt: info.prompt }),
    privateChat: isPrivateChat(service, sessionId),
    ollamaUrl: service.config.config.models.ollamaUrl,
  })
    .then((record) => service.toolCalls.addArtifact(sessionId, undefined, "picture" as never, prompt.slice(0, 80), JSON.stringify(record)))
    .finally(() => renderingFor.delete(sessionId));
  return { status: 202, body: { ok: true } };
}

export async function routePictures(
  service: FaradayService,
  method: string,
  parts: string[],
  body: Record<string, unknown>,
): Promise<PictureRouteResult | null> {
  const configDir = service.config.configDir;
  if (method === "GET" && parts[2] === "status" && !parts[3]) {
    return { status: 200, body: await statusBody(service) };
  }
  if (method === "POST" && parts[2] === "settings" && !parts[3]) {
    const current = readPictureSettings(configDir);
    const next: PictureSettings = { ...current };
    if (typeof body.url === "string") {
      if (!isLoopbackUrl(body.url)) return { status: 400, body: { ok: false, error: "ComfyUI must be on this computer (127.0.0.1 or localhost)." } };
      next.url = body.url.replace(/\/$/, "");
      next.confirmed = false;
    }
    if (typeof body.workflow === "string") next.workflow = body.workflow;
    if (typeof body.checkpoint === "string") next.checkpoint = body.checkpoint.slice(0, 200);
    if (typeof body.timeLimitMinutes === "number") next.timeLimitMinutes = body.timeLimitMinutes;
    if (body.enabled === true) {
      // Turning on checks the address once. Nothing is installed or downloaded.
      const comfy = createComfyClient(next.url, fetch, PROBE_MS);
      const answered = await comfy.stats().then(() => true, () => false);
      if (!answered) return { status: 400, body: { ok: false, error: `ComfyUI is not answering at ${next.url}. Start it on this computer, then try again.` } };
      if (next.workflow !== "default" && !listWorkflowFiles(pictureDirFor(configDir)).includes(next.workflow)) {
        return { status: 400, body: { ok: false, error: `No workflow file named ${next.workflow}.` } };
      }
      next.enabled = true;
      next.confirmed = true;
    } else if (body.enabled === false) {
      next.enabled = false;
    }
    writePictureSettings(configDir, next);
    return { status: 200, body: await statusBody(service) };
  }
  if (method === "POST" && parts[2] === "make" && !parts[3]) return makeFromCard(service, body);
  if (method === "POST" && parts[2] === "workflow" && !parts[3]) return takeWorkflow(service, body);
  if (method === "POST" && parts[2] === "test" && !parts[3]) return makeTest(service);
  if (method === "POST" && parts[2] === "stop" && !parts[3]) {
    const id = typeof body.id === "string" ? body.id : "";
    if (!isPictureId(id)) return { status: 400, body: { ok: false, error: "Unknown picture." } };
    return { status: 200, body: { stopped: stopPicture(id) } };
  }
  return null;
}

/** The PNG of one picture Faraday made, or null. The id is checked so no other file can be named. */
export function pictureFileBytes(service: FaradayService, name: string): Buffer | null {
  const id = name.replace(/\.png$/, "");
  const dir = pictureDirFor(service.config.configDir);
  if (!pictureFileExists(dir, id)) return null;
  const path = join(dir, `${id}.png`);
  // A link is not followed: it could lead to any file.
  if (!lstatSync(path).isFile()) return null;
  const bytes = readFileSync(path);
  return bytes.subarray(0, 8).toString("hex") === "89504e470d0a1a0a" ? bytes : null;
}
