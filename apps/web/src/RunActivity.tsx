import { useEffect, useState } from "react";
import type { FaradayEvent } from "@faraday/protocol";
import { activityText } from "./runActivity.ts";

/** The line under a running task. It counts every second, so a slow step does not look stuck. */
export function RunActivity({ events, runId }: { events: readonly FaradayEvent[]; runId: string }) {
  const [now, setNow] = useState(() => Date.now() / 1000);
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now() / 1000), 1000);
    return () => clearInterval(timer);
  }, []);
  return <span>{activityText(events, runId, now)}</span>;
}
