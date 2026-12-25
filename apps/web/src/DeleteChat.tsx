import { useState } from "react";
import { apiDelete } from "./api.ts";
import type { NotifyFn } from "./types.ts";
import { Button } from "./ui.tsx";

/** For a private chat: two presses, because it cannot be undone. */
export function DeleteChat({ sessionId, notify, onGone }: { sessionId: string; notify: NotifyFn; onGone: () => void }) {
  const [sure, setSure] = useState(false);
  const remove = () => {
    apiDelete(`/sessions/${sessionId}?everything=1`)
      .then(onGone)
      .catch((err) => notify(err instanceof Error ? err.message : String(err), "error"));
  };
  return (
    <div className="fa-form-actions">
      <Button size="sm" variant={sure ? "danger" : "subtle"} onClick={() => (sure ? remove() : setSure(true))}>
        {sure ? "Yes, delete it for good" : "Delete this private chat"}
      </Button>
      {sure && <span className="fa-muted fa-small">Removes the messages, its pictures and attached files. This cannot be undone.</span>}
    </div>
  );
}
