// Deleting a finished private chat, with the pictures and files that belong to it. Other chats are kept, as before.
import { rmSync } from "node:fs";
import { join } from "node:path";
import type { FaradayService } from "@faraday/kernel";
import { removeAttachment, sessionAttachments } from "../../../packages/kernel/src/attachments.ts";
import { pictureDirFor } from "../../../packages/kernel/src/pictureComfy.ts";
import { isPictureId } from "../../../packages/kernel/src/pictureRender.ts";
import { isPersonalChat } from "../../../packages/kernel/src/reachRun.ts";
import { forgetInCopies } from "./safetyCopy.ts";

export function isPrivateChat(service: FaradayService, sessionId: string): boolean {
  const session = service.sessions.getSession(sessionId);
  if (!session) return false;
  return (
    service.store.getWorkspace(session.workspaceId)?.private === true ||
    isPersonalChat(service.store, sessionId) ||
    service.store.listSessionRuns(sessionId).some((run) => run.route === "private")
  );
}

/** Returns why the chat stays, or null once it is gone. */
export function deletePrivateChat(service: FaradayService, sessionId: string, rendering: boolean): { status: number; error: string } | null {
  if (!service.sessions.getSession(sessionId)) return { status: 404, error: "Session not found." };
  if (!isPrivateChat(service, sessionId)) return { status: 409, error: "Only private chats can be deleted." };
  if (rendering || service.store.listSessionRuns(sessionId).some((run) => !["done", "failed", "cancelled"].includes(run.status))) {
    return { status: 409, error: "This chat is still working. Stop it or wait for it to finish." };
  }
  const dir = pictureDirFor(service.config.configDir);
  for (const artifact of service.store.listArtifacts(sessionId)) {
    if ((artifact.kind as string) !== "picture") continue;
    let id = "";
    try {
      id = String((JSON.parse(artifact.body) as { id?: unknown }).id);
    } catch {
      continue;
    }
    if (isPictureId(id)) for (const end of ["png", "json"]) rmSync(join(dir, `${id}.${end}`), { force: true });
  }
  for (const file of sessionAttachments(service.dataDir, sessionId)) removeAttachment(service.dataDir, file.id);
  service.store.deleteSession(sessionId);
  forgetInCopies(service.dataDir, sessionId);
  const scrubbed = service.store.scrub();
  service.audit("session.delete", `Deleted private chat ${sessionId}${scrubbed ? "" : ". The database was busy, so some of its text may stay in the file until the next private chat is deleted"}`);
  return null;
}
