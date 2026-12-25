// Reminders that have come due, at the top of every page until the owner says they have seen them.
import { useEffect } from "react";
import type { BootstrapState } from "@faraday/protocol";
import { apiPatch } from "./api.ts";
import type { NotifyFn } from "./types.ts";
import { Button } from "./ui.tsx";

export function DueReminders({ state, refresh, notify }: { state: BootstrapState; refresh: () => Promise<void>; notify: NotifyFn }) {
  const reminders = state.jobs.filter((job) => job.kind === "reminder");
  const due = reminders.filter((job) => job.lastStatus === "due");
  const waiting = reminders.some((job) => job.enabled);

  // A reminder coming due sends no live event, so the page looks again while one is waiting.
  useEffect(() => {
    if (!waiting) return;
    const timer = window.setInterval(() => void refresh(), 30_000);
    return () => window.clearInterval(timer);
  }, [waiting, refresh]);

  const seen = async (id: string) => {
    try {
      await apiPatch(`/jobs/${id}`, { seen: true });
      await refresh();
    } catch (error) {
      notify(error instanceof Error ? error.message : String(error), "error");
    }
  };

  if (due.length === 0) return null;
  return (
    <div className="fa-due">
      {due.map((job) => (
        <div className="fa-setup-notice fa-setup-notice-warn fa-due-item" role="alert" key={job.id}>
          <span>
            <strong>Reminder:</strong> {job.prompt}
          </span>
          <Button variant="subtle" size="sm" onClick={() => void seen(job.id)}>
            Done
          </Button>
        </div>
      ))}
    </div>
  );
}
