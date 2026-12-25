// The one-button link: asks the daemon where Claude Code and Antigravity stand, and follows along while it works.

import { useCallback, useEffect, useRef, useState } from "react";
import type { LinkStatus } from "@faraday/protocol";
import { apiGet, apiPost } from "./api.ts";

export function useLinks(onSettled?: () => void) {
  const [links, setLinks] = useState<LinkStatus[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const busy = useRef(false);
  const settled = useRef(onSettled);
  settled.current = onSettled;

  const take = useCallback((next: LinkStatus[]) => {
    const working = next.some((link) => link.step !== "idle");
    if (busy.current && !working) settled.current?.();
    busy.current = working;
    setLinks(next);
    setError(null);
  }, []);

  const reload = useCallback(async () => {
    try {
      take(await apiGet<LinkStatus[]>("/link"));
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }, [take]);

  useEffect(() => {
    void reload();
  }, [reload]);

  const working = links?.some((link) => link.step !== "idle") === true;
  useEffect(() => {
    if (!working) return;
    const timer = setInterval(() => void reload(), 1500);
    return () => clearInterval(timer);
  }, [working, reload]);

  const press = useCallback(
    async (id: string, action: "start" | "cancel" | "signed-in", body: { install?: boolean } = {}) => {
      try {
        await apiPost(`/link/${id}/${action}`, body);
        busy.current = busy.current || action === "start";
        await reload();
      } catch (err) {
        setError(err instanceof Error ? err.message : String(err));
      }
    },
    [reload],
  );

  return { links, error, press };
}

export type Press = ReturnType<typeof useLinks>["press"];
