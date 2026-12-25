import { useState } from "react";
import { apiPost } from "../api.ts";
import { Button } from "../ui.tsx";
import type { PictureStatus } from "./pictureModel.ts";

export function PictureSetup({ onReady }: { onReady: (status: PictureStatus) => void }) {
  const [url, setUrl] = useState("http://127.0.0.1:8188");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const turnOn = async () => {
    setBusy(true);
    setError("");
    try {
      onReady(await apiPost<PictureStatus>("/pictures/settings", { url: url.trim(), enabled: true }));
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : String(cause));
    } finally {
      setBusy(false);
    }
  };

  return (
    <form
      className="fa-picture-setup"
      onSubmit={(event) => {
        event.preventDefault();
        void turnOn();
      }}
    >
      <p className="fa-muted fa-small">Faraday makes pictures with ComfyUI on this computer. Nothing is sent online.</p>
      <div className="fa-picture-actions">
        <input aria-label="ComfyUI address" value={url} onChange={(event) => setUrl(event.target.value)} />
        <Button type="submit" size="sm" variant="primary" disabled={busy || !url.trim()}>
          {busy ? "Testing…" : "Test and turn on"}
        </Button>
      </div>
      {error && <p className="fa-picture-error fa-small" role="alert">{error}</p>}
    </form>
  );
}
