import type { FaradayEvent } from "@faraday/protocol";
import { currentKey } from "./letIn.ts";

declare global {
  interface Window {
    __FARADAY_PORT__?: number;
  }
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const headers = new Headers(init.headers);
  headers.set("authorization", `Bearer ${currentKey()}`);
  if (init.body && !headers.has("content-type")) headers.set("content-type", "application/json");
  const res = await fetch(`/api${path}`, { ...init, headers });
  let data: unknown = null;
  try {
    data = await res.json();
  } catch {
    // empty body
  }
  if (!res.ok) {
    const message =
      typeof data === "object" && data !== null && "error" in data
        ? String((data as { error?: unknown }).error)
        : `Request failed (${res.status})`;
    const error = new Error(message) as Error & { status?: number };
    error.status = res.status;
    throw error;
  }
  return data as T;
}

export function apiGet<T>(path: string): Promise<T> {
  return request<T>(path);
}

export function apiPost<T>(path: string, body: unknown = {}): Promise<T> {
  return request<T>(path, { method: "POST", body: JSON.stringify(body) });
}

/** Sends a file as it is. */
export function apiUpload<T>(path: string, file: Blob): Promise<T> {
  return request<T>(path, { method: "POST", body: file, headers: { "content-type": "application/octet-stream" } });
}

export function apiPut<T>(path: string, body: unknown = {}): Promise<T> {
  return request<T>(path, { method: "PUT", body: JSON.stringify(body) });
}

export function apiPatch<T>(path: string, body: unknown = {}): Promise<T> {
  return request<T>(path, { method: "PATCH", body: JSON.stringify(body) });
}

export function apiDelete<T>(path: string): Promise<T> {
  return request<T>(path, { method: "DELETE" });
}

// Live event stream. Reconnects quietly after a network drop. `onLive` hears false when a retry fails too, which
// is what a stopped Faraday looks like, and true once the stream is back.
export function subscribeEvents(onEvent: (event: FaradayEvent) => void, onLive?: (live: boolean) => void): () => void {
  let controller = new AbortController();
  let closed = false;
  let reconnectTimer: number | undefined;
  let failures = 0;

  const connect = async (): Promise<void> => {
    if (closed) return;
    controller = new AbortController();
    try {
      const res = await fetch("/api/events", {
        headers: { authorization: `Bearer ${currentKey()}` },
        signal: controller.signal,
      });
      if (!res.ok || !res.body) throw new Error("stream unavailable");
      failures = 0;
      onLive?.(true);
      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";
      while (!closed) {
        const { value, done } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        let index = buffer.indexOf("\n\n");
        while (index >= 0) {
          const frame = buffer.slice(0, index);
          buffer = buffer.slice(index + 2);
          for (const line of frame.split("\n")) {
            if (line.startsWith("data: ")) {
              try {
                onEvent(JSON.parse(line.slice(6)) as FaradayEvent);
              } catch {
                // ignore malformed frame
              }
            }
          }
          index = buffer.indexOf("\n\n");
        }
      }
    } catch {
      // fall through to reconnect
    }
    if (closed) return;
    failures += 1;
    if (failures >= 2) onLive?.(false);
    reconnectTimer = window.setTimeout(() => void connect(), 1500);
  };

  void connect();
  return () => {
    closed = true;
    controller.abort();
    if (reconnectTimer) window.clearTimeout(reconnectTimer);
  };
}
