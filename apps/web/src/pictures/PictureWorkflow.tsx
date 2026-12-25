import { useEffect, useState } from "react";
import { apiGet, apiPost } from "../api.ts";
import { Button } from "../ui.tsx";
import { usePictureUrl } from "./PictureCard.tsx";
import type { PictureStatus } from "./pictureModel.ts";

interface Chosen {
  text: string;
  fileName: string;
  needed: Array<{ name: string; addedToComfy: boolean }>;
}

const message = (cause: unknown): string => (cause instanceof Error ? cause.message : String(cause));

/** Which workflow draws the pictures, and a test picture to show that it works. */
export function PictureWorkflow({ status, onStatus }: { status: PictureStatus; onStatus: (status: PictureStatus) => void }) {
  const [chosen, setChosen] = useState<Chosen | null>(null);
  const [error, setError] = useState("");
  const [saved, setSaved] = useState("");
  const test = status.test;
  const testing = test?.state === "running";
  const image = usePictureUrl(test && test.state === "done" ? test.id : undefined);
  const noCheckpoint = status.comfyOnline && status.checkpoints.length === 0;

  const load = () => apiGet<PictureStatus>("/pictures/status").then(onStatus);
  useEffect(() => {
    if (!testing) return;
    const timer = window.setInterval(() => void load().catch(() => undefined), 2000);
    return () => window.clearInterval(timer);
  }, [testing]);

  const run = async (work: () => Promise<unknown>) => {
    setError("");
    try {
      await work();
    } catch (cause) {
      setError(message(cause));
    }
  };

  const send = (file: { text: string; fileName: string }, allow: string[]) =>
    run(async () => {
      setSaved("");
      const out = await apiPost<{ saved?: string; needed?: Chosen["needed"] }>("/pictures/workflow", { ...file, allow });
      if (out.needed) return setChosen({ ...file, needed: out.needed });
      setChosen(null);
      setSaved(out.saved ?? "");
      await load();
    });

  return (
    <div className="fa-picture-setup">
      {status.workflow !== "default" ? (
        <p className="fa-small">Pictures are drawn with your workflow “{status.workflow}”.</p>
      ) : noCheckpoint ? (
        <p className="fa-small">Your ComfyUI has no checkpoint model, so the built-in picture recipe can’t work. You can use your own ComfyUI workflow instead.</p>
      ) : (
        <p className="fa-muted fa-small">Pictures are drawn with the built-in recipe. You can use your own ComfyUI workflow instead.</p>
      )}
      <label className="fa-small">
        Workflow file. In ComfyUI, open your workflow and choose Workflow, Export (API). Older versions call it Save (API Format).
        <input
          type="file"
          accept=".json,application/json"
          onChange={(event) => {
            const file = event.target.files?.[0];
            event.target.value = "";
            setChosen(null);
            if (file) void run(async () => send({ text: await file.text(), fileName: file.name }, []));
          }}
        />
      </label>
      {chosen && (
        <div role="group" aria-label="Allow nodes">
          <p className="fa-small">This workflow uses nodes Faraday does not run without your yes. A node is a small program: it can read, change or send files. Allow only ones you trust.</p>
          <ul className="fa-small">
            {chosen.needed.map((node) => (
              <li key={node.name}>
                <code>{node.name}</code> {node.addedToComfy ? "(added to your ComfyUI)" : "(comes with ComfyUI)"}
              </li>
            ))}
          </ul>
          {chosen.needed.some((node) => node.addedToComfy) && <p className="fa-muted fa-small">Private chats run only nodes that come with ComfyUI, so they will not use this workflow.</p>}
          <div className="fa-picture-actions">
            <Button size="sm" variant="primary" onClick={() => void send(chosen, chosen.needed.map((node) => node.name))}>
              Allow these and use the workflow
            </Button>
            <Button size="sm" onClick={() => setChosen(null)}>
              Cancel
            </Button>
          </div>
        </div>
      )}
      {saved && <p className="fa-small" role="status">Saved. Make a test picture to check that it works.</p>}
      <div className="fa-picture-actions">
        <Button size="sm" disabled={testing} onClick={() => void run(async () => { await apiPost("/pictures/test", {}); await load(); })}>
          Make a test picture
        </Button>
        {testing && status.active && (
          <Button size="sm" variant="danger" onClick={() => void run(() => apiPost("/pictures/stop", { id: status.active?.id }))}>
            Stop
          </Button>
        )}
        {status.workflow !== "default" && !noCheckpoint && (
          <Button size="sm" onClick={() => void run(async () => onStatus(await apiPost<PictureStatus>("/pictures/settings", { workflow: "default" })))}>
            Use the built-in recipe
          </Button>
        )}
      </div>
      {testing && <p className="fa-muted fa-small" role="status">{status.active?.stage ?? "starting"}</p>}
      {test && test.state !== "running" && test.state !== "done" && <p className="fa-picture-error fa-small" role="alert">{test.error || "Stopped."}</p>}
      {image.url && <img className="fa-picture-image" src={image.url} alt="Test picture" />}
      {error && <p className="fa-picture-error fa-small" role="alert">{error}</p>}
    </div>
  );
}
