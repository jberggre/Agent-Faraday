import { useEffect, useState } from "react";
import { apiGet, apiPost } from "../api.ts";
import type { NotifyFn } from "../types.ts";
import { Button, Card } from "../ui.tsx";
import { PictureSetup } from "./PictureSetup.tsx";
import { PictureWorkflow } from "./PictureWorkflow.tsx";
import type { PictureStatus } from "./pictureModel.ts";
import "./picture.css";

const errorMessage = (err: unknown): string => (err instanceof Error ? err.message : String(err));

/** Where pictures are set up. The chat only offers to make one once they are on here. */
export function PictureSettingsCard({ notify }: { notify: NotifyFn }) {
  const [status, setStatus] = useState<PictureStatus | null>(null);

  useEffect(() => {
    apiGet<PictureStatus>("/pictures/status")
      .then(setStatus)
      .catch((err) => notify(errorMessage(err), "error"));
  }, []);

  const turnOff = () => {
    apiPost<PictureStatus>("/pictures/settings", { enabled: false })
      .then(setStatus)
      .catch((err) => notify(errorMessage(err), "error"));
  };

  return (
    <Card title="Pictures" subtitle="Let Faraday make pictures with ComfyUI on this computer.">
      <p className="fa-small-note">
        Know its limits. ComfyUI must already be installed and running; Faraday does not install it. With Auto or Full access, and in scheduled jobs, pictures are made without asking. ComfyUI has no password, so anything that can reach it can see prompts and pictures. "Change it" makes a new picture from words; it does not edit the old one. A render that starts while a model is loaded can run out of graphics memory.
      </p>
      {status?.enabled ? (
        <div className="fa-picture-setup">
        <div className="fa-picture-actions">
          <span className="fa-muted fa-small">On, using {status.url}</span>
          <Button size="sm" onClick={turnOff}>
            Turn off
          </Button>
        </div>
        <PictureWorkflow status={status} onStatus={setStatus} />
        </div>
      ) : (
        status && <PictureSetup onReady={setStatus} />
      )}
    </Card>
  );
}
