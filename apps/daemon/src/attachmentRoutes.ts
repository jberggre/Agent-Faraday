// Uploading a file for a chat, and the checks made before a message that carries one is accepted.

import type { IncomingMessage } from "node:http";
import type { RouteName, RunRequest, SessionRecord } from "@faraday/protocol";
import type { FaradayService } from "../../../packages/kernel/src/index.ts";
import { NO_MODEL_MESSAGE } from "../../../packages/kernel/src/models.ts";
import { isLocalModel } from "../../../packages/kernel/src/reach.ts";
import { AttachmentError, MAX_UPLOAD_BYTES, attachmentsFor, saveAttachment } from "../../../packages/kernel/src/attachments.ts";

export async function routeAttachments(service: FaradayService, req: IncomingMessage, url: URL): Promise<{ status: number; body: unknown }> {
  const tooBig = { status: 413, body: { ok: false, error: `That file is larger than ${MAX_UPLOAD_BYTES / 1_000_000} MB, the most Faraday takes.` } };
  const chunks: Buffer[] = [];
  let size = 0;
  // An oversized upload is read to its end and thrown away, so that the browser gets the answer.
  for await (const chunk of req) {
    size += (chunk as Buffer).length;
    if (size <= MAX_UPLOAD_BYTES) chunks.push(chunk as Buffer);
  }
  if (size > MAX_UPLOAD_BYTES) return tooBig;
  try {
    return { status: 200, body: await saveAttachment(service.dataDir, url.searchParams.get("name") ?? "file", Buffer.concat(chunks)) };
  } catch (error) {
    const message = error instanceof Error ? error.message : String(error);
    return { status: error instanceof AttachmentError ? error.status : 500, body: { ok: false, error: message } };
  }
}

/** The model on this computer that would answer a message with files, and whether it can see pictures. */
async function localModel(service: FaradayService, route: RouteName | undefined, privateProject: boolean) {
  const wanted = service.runDefaults({ route }).route;
  let resolved = await service.gateway.resolve(wanted, privateProject || wanted === "private");
  const online = !isLocalModel(resolved.adapter);
  if (online) resolved = await service.gateway.resolve("private", true);
  return { resolved, online };
}

export async function whoAnswers(service: FaradayService, route: RouteName | undefined, workspaceId: string) {
  const { resolved, online } = await localModel(service, route, service.store.getWorkspace(workspaceId)?.private === true);
  const adapter = resolved.adapter;
  return { model: adapter.model, seesImages: (await adapter.seesImages?.()) === true, instead: online };
}

/** Why a message with files is not accepted, or null when it is. Asked before anything is stored. */
export async function refuseAttachments(service: FaradayService, session: SessionRecord, request: RunRequest): Promise<{ status: number; message: string } | null> {
  try {
    const files = attachmentsFor(service.dataDir, request.attachments ?? [], session.id);
    const { resolved } = await localModel(service, request.route, service.store.getWorkspace(session.workspaceId)?.private === true);
    const adapter = resolved.adapter;
    if (service.gateway.isUnaskedDemo(resolved, request.allowDemo)) return { status: 409, message: NO_MODEL_MESSAGE };
    if (!isLocalModel(adapter)) return { status: 409, message: "Attached files only go to a model on this computer, and none is ready. Start Ollama, or remove the files." };
    if (files.some((file) => file.kind === "image") && (await adapter.seesImages?.()) !== true) {
      return { status: 409, message: `${adapter.model} can't see pictures, so this was not sent. Choose a model that can (for example a Gemma or a vision model), or remove the picture.` };
    }
    return null;
  } catch (error) {
    if (error instanceof AttachmentError) return { status: error.status, message: error.message };
    throw error;
  }
}
