// Files in the chat box: picking, dropping and pasting them, the chips that show them, and the chips on sent messages.

import { useEffect, useRef, useState } from "react";
import type { AttachmentMeta, AttachmentRef, RouteName } from "@faraday/protocol";
import { apiDelete, apiGet, apiUpload } from "./api.ts";
import { beforeSending, fileSize, refusedHere, type Answerer } from "./attachmentModel.ts";
import { Icon } from "./ui.tsx";

export interface PendingFile {
  key: number;
  name: string;
  size: number;
  image: boolean;
  meta?: AttachmentMeta;
  error?: string;
}

export interface PendingFiles {
  items: PendingFile[];
  ids: string[];
  add: (files: Iterable<File>) => void;
  remove: (key: number) => void;
  /** Drops the chips after a message carried them. */
  sent: (chat: string) => void;
  blocked: boolean;
  lines: string[];
}

let nextKey = 1;

/** The files waiting to be sent, kept apart for each chat so that none goes to the wrong one. */
export function usePendingFiles(chat: string, where: { route: RouteName; workspaceId: string; model: string }): PendingFiles {
  const [byChat, setByChat] = useState<Record<string, PendingFile[]>>({});
  const items = byChat[chat] ?? [];
  const count = useRef<Record<string, number>>({});
  count.current[chat] = items.length;
  const removed = useRef(new Set<number>());
  const change = (key: string, next: (list: PendingFile[]) => PendingFile[]) => setByChat((all) => ({ ...all, [key]: next(all[key] ?? []) }));

  const add = (files: Iterable<File>) => {
    for (const file of files) {
      const key = nextKey++;
      const already = count.current[chat] ?? 0;
      const refused = refusedHere(file.name, file.size, already);
      count.current[chat] = already + 1;
      change(chat, (list) => [...list, { key, name: file.name, size: file.size, image: /^image\//.test(file.type), ...(refused ? { error: refused } : {}) }]);
      if (refused) continue;
      const settle = (patch: Partial<PendingFile>) => change(chat, (list) => list.map((item) => (item.key === key ? { ...item, ...patch } : item)));
      void apiUpload<AttachmentMeta>(`/attachments?name=${encodeURIComponent(file.name)}`, file).then(
        (meta) => {
          // Removed while it was still uploading.
          if (removed.current.has(key)) void apiDelete(`/attachments/${meta.id}`).catch(() => undefined);
          else settle({ meta, image: meta.kind === "image" });
        },
        (error: unknown) => settle({ error: error instanceof Error ? error.message : String(error) }),
      );
    }
  };

  const remove = (key: number) => {
    removed.current.add(key);
    const meta = items.find((item) => item.key === key)?.meta;
    change(chat, (list) => list.filter((item) => item.key !== key));
    if (meta) void apiDelete(`/attachments/${meta.id}`).catch(() => undefined);
  };

  const [answerer, setAnswerer] = useState<Answerer | null>(null);
  const any = items.length > 0;
  useEffect(() => {
    setAnswerer(null);
    if (!any) return;
    let alive = true;
    apiGet<Answerer>(`/attachments/can-see?route=${where.route}&workspaceId=${encodeURIComponent(where.workspaceId)}`)
      .then((result) => alive && setAnswerer(result))
      .catch(() => undefined);
    return () => {
      alive = false;
    };
  }, [any, where.route, where.workspaceId, where.model]);

  const state = {
    ready: items.some((item) => item.meta),
    uploading: items.some((item) => !item.meta && !item.error),
    failed: items.some((item) => item.error),
    hasImage: items.some((item) => item.image && !item.error),
  };
  return {
    items,
    ids: items.flatMap((item) => item.meta?.id ?? []),
    add,
    remove,
    sent: (key) => change(key, () => []),
    ...beforeSending(state, answerer),
  };
}

export function PendingChips({ files }: { files: PendingFiles }) {
  if (files.items.length === 0) return null;
  return (
    <div className="fa-attach" aria-live="polite">
      <ul className="fa-chips">
        {files.items.map((item) => (
          <li key={item.key} className={`fa-chip ${item.error ? "is-error" : ""}`}>
            <span className="fa-chip-name" title={item.name}>{item.name}</span>
            <span className="fa-chip-note">{item.error ? "not added" : item.meta ? fileSize(item.size) : "adding…"}</span>
            <button type="button" onClick={() => files.remove(item.key)} aria-label={`Remove ${item.name}`} title="Remove">
              <Icon name="x" size={14} />
            </button>
          </li>
        ))}
      </ul>
      {files.items.map((item) => item.error && <p key={item.key} className="fa-field-error" role="alert">{item.error}</p>)}
      {files.lines.map((line) => <p key={line} className="fa-attach-line">{line}</p>)}
    </div>
  );
}

/** The files a sent message carried. Removing one deletes Faraday's copy. */
export function SentChips({ refs, kept, onRemoved }: { refs: AttachmentRef[]; kept: string[]; onRemoved: () => void }) {
  if (refs.length === 0) return null;
  return (
    <ul className="fa-chips fa-chips-sent">
      {refs.map((ref) => (
        <li key={ref.id} className="fa-chip">
          <span className="fa-chip-name" title={ref.name}>{ref.name}</span>
          {kept.includes(ref.id) ? (
            <button type="button" aria-label={`Delete Faraday's copy of ${ref.name}`} title="Delete Faraday's copy. It is left out of later messages." onClick={() => void apiDelete(`/attachments/${ref.id}`).then(onRemoved, onRemoved)}>
              <Icon name="trash" size={14} />
            </button>
          ) : (
            <span className="fa-chip-note">removed</span>
          )}
        </li>
      ))}
    </ul>
  );
}

/** A file dropped beside the chat box must not replace Faraday's page with the file. */
export function useNoStrayDrops(): void {
  useEffect(() => {
    const stop = (event: DragEvent) => {
      if (event.dataTransfer?.types.includes("Files")) event.preventDefault();
    };
    window.addEventListener("dragover", stop);
    window.addEventListener("drop", stop);
    return () => {
      window.removeEventListener("dragover", stop);
      window.removeEventListener("drop", stop);
    };
  }, []);
}
