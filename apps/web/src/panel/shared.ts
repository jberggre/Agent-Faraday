import { useEffect, useState } from "react";
import type { Artifact, BootstrapState, RunRecord, SessionRecord } from "@faraday/protocol";
import type { NotifyFn, Page, SessionDetail } from "../types.ts";

export interface PanelContext {
  state: BootstrapState;
  detail: SessionDetail | null;
  refresh: () => Promise<void>;
  notify: NotifyFn;
  navigate: (page: Page) => void;
}

const SIDE_PREFIX = "faraday.sidechat.";
const SIDE_IDS_KEY = "faraday.sidechat.ids";

// Side chats are ordinary sessions. The browser remembers their ids so the main session list can hide them.
export function rememberSideChat(sessionId: string): void {
  try {
    const ids = sideChatIds();
    ids.add(sessionId);
    window.localStorage.setItem(SIDE_IDS_KEY, JSON.stringify([...ids]));
  } catch {
    // storage unavailable: the side chat still works, it just shows in the list
  }
}

export function sideChatIds(): Set<string> {
  const ids = new Set<string>();
  try {
    const stored = JSON.parse(window.localStorage.getItem(SIDE_IDS_KEY) ?? "[]") as unknown;
    if (Array.isArray(stored)) for (const id of stored) if (typeof id === "string") ids.add(id);
    for (let i = 0; i < window.localStorage.length; i += 1) {
      const key = window.localStorage.key(i);
      if (key?.startsWith(SIDE_PREFIX) && key !== SIDE_IDS_KEY) {
        const value = window.localStorage.getItem(key);
        if (value) ids.add(value);
      }
    }
  } catch {
    // ignore unreadable storage
  }
  return ids;
}

// Counts added and removed lines in a unified diff body written by the daemon.
export function countDiffLines(body: string): { added: number; removed: number } {
  let added = 0;
  let removed = 0;
  for (const line of body.split("\n")) {
    if (line.startsWith("+++ ") || line.startsWith("--- ")) continue;
    if (line.startsWith("+")) added += 1;
    else if (line.startsWith("-")) removed += 1;
  }
  return { added, removed };
}

// Per-workspace totals from diff artifacts Faraday recorded. Nothing is estimated.
export function diffTotalsByWorkspace(state: BootstrapState): Map<string, { added: number; removed: number; files: number }> {
  const sessionWorkspace = new Map<string, string>(state.sessions.map((s: SessionRecord) => [s.id, s.workspaceId]));
  const totals = new Map<string, { added: number; removed: number; files: number }>();
  for (const artifact of state.artifacts) {
    if (artifact.kind !== "diff") continue;
    const workspaceId = sessionWorkspace.get(artifact.sessionId);
    if (!workspaceId) continue;
    const counts = countDiffLines(artifact.body);
    const current = totals.get(workspaceId) ?? { added: 0, removed: 0, files: 0 };
    totals.set(workspaceId, { added: current.added + counts.added, removed: current.removed + counts.removed, files: current.files + 1 });
  }
  return totals;
}

export function isRunActive(run: RunRecord): boolean {
  return !["done", "failed", "cancelled"].includes(run.status);
}

export function formatElapsed(ms: number): string {
  const total = Math.max(0, Math.floor(ms / 1000));
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  const seconds = total % 60;
  const pad = (n: number): string => String(n).padStart(2, "0");
  return hours > 0 ? `${hours}:${pad(minutes)}:${pad(seconds)}` : `${minutes}:${pad(seconds)}`;
}

// Ticks once a second while active, so live timers stay current without new data.
export function useNow(active: boolean): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!active) return;
    setNow(Date.now());
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [active]);
  return now;
}

export function sessionTitle(state: BootstrapState, sessionId: string): string {
  return state.sessions.find((s) => s.id === sessionId)?.title ?? "Unknown session";
}

export function latestArtifacts(state: BootstrapState): Artifact[] {
  return state.artifacts.filter((a) => a.kind !== "diff").sort((a, b) => b.createdAt - a.createdAt);
}
