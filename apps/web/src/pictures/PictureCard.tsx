import { useEffect, useState } from "react";
import { apiGet, apiPost } from "../api.ts";
import { currentKey } from "../letIn.ts";
import { Button } from "../ui.tsx";
import { PictureSetup } from "./PictureSetup.tsx";
import { parsePictureBody, type PictureStatus } from "./pictureModel.ts";
import "./picture.css";

/** The image route needs the key in a header, so the bytes are fetched and shown from an object URL. */
export function usePictureUrl(id: string | undefined): { url: string; failed: boolean } {
  const [url, setUrl] = useState("");
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    if (!id) return;
    const controller = new AbortController();
    let made = "";
    setFailed(false);
    fetch(`/api/pictures/file/${encodeURIComponent(id)}.png`, {
      headers: { authorization: `Bearer ${currentKey()}` },
      signal: controller.signal,
    })
      .then(async (res) => {
        if (!res.ok) throw new Error("missing");
        const blob = await res.blob();
        if (controller.signal.aborted) return;
        made = URL.createObjectURL(blob);
        setUrl(made);
      })
      .catch(() => {
        if (!controller.signal.aborted) setFailed(true);
      });
    return () => {
      controller.abort();
      if (made) URL.revokeObjectURL(made);
      setUrl("");
    };
  }, [id]);
  return { url, failed };
}

export function PictureCard({ title, body, sessionId }: { title: string; body: string; sessionId: string }) {
  const picture = parsePictureBody(body);
  const id = picture?.id;
  const image = usePictureUrl(picture?.state === "done" ? id : undefined);
  const [status, setStatus] = useState<PictureStatus | null>(null);
  const [stopping, setStopping] = useState(false);
  const [stopError, setStopError] = useState("");
  // The words of a change being typed, or null while the box is closed.
  const [change, setChange] = useState<string | null>(null);
  const active = status?.active && status.active.id === id ? status.active : null;

  const loadStatus = () => {
    apiGet<PictureStatus>("/pictures/status")
      .then(setStatus)
      .catch(() => undefined);
  };
  useEffect(loadStatus, [id]);
  // A progress card polls while its render runs; once the status shows no active render, the card stops polling.
  const progressEnded = picture?.state === "running" && status !== null && !status.active;
  useEffect(() => {
    if (progressEnded || (!active && picture?.state !== "running")) return;
    const timer = window.setInterval(loadStatus, 2000);
    return () => window.clearInterval(timer);
  }, [Boolean(active), picture?.state, progressEnded]);

  if (!picture) return <div className="fa-note fa-note-quiet">Picture saved: {title} (details could not be read)</div>;
  // A progress card goes away once its render has ended; the finished picture has its own card.
  if (picture.state === "running" && !active) return null;

  const stop = async () => {
    setStopping(true);
    setStopError("");
    try {
      await apiPost("/pictures/stop", { id: picture.id });
      loadStatus();
    } catch (cause) {
      setStopError(cause instanceof Error ? cause.message : String(cause));
    } finally {
      setStopping(false);
    }
  };

  // Renders straight away. No model is asked, so none can say it made a picture when it did not.
  const make = async (changed?: string) => {
    setStopError("");
    try {
      await apiPost("/pictures/make", { sessionId, prompt: picture.prompt, ...(changed ? { change: changed } : {}), workflow: picture.workflow });
      setChange(null);
    } catch (cause) {
      setStopError(cause instanceof Error ? cause.message : String(cause));
    }
  };

  return (
    <div className="fa-card fa-picture-card">
      <div className="fa-card-body">
        {image.url && <img className="fa-picture-image" src={image.url} alt={picture.prompt} width={picture.width || undefined} height={picture.height || undefined} />}
        {image.failed && <p className="fa-muted fa-small">The picture file could not be loaded.</p>}
        <p className="fa-picture-prompt">{picture.prompt}</p>
        {picture.state !== "done" && !active && <p className="fa-muted fa-small">{picture.error || "Stopped."}</p>}
        {active && <p className="fa-muted fa-small" role="status">{active.stage}</p>}
        {picture.note && <p className="fa-muted fa-small">{picture.note}</p>}
        {stopError && <p className="fa-picture-error fa-small" role="alert">{stopError}</p>}
        <div className="fa-picture-actions">
          {active && (
            <Button size="sm" variant="danger" disabled={stopping} onClick={() => void stop()}>
              Stop
            </Button>
          )}
          {picture.state !== "running" && (
            <>
              <Button size="sm" onClick={() => void make()}>
                Make another
              </Button>
              <Button size="sm" onClick={() => setChange(change === null ? "" : null)}>
                Change it
              </Button>
            </>
          )}
        </div>
        {change !== null && (
          <form
            className="fa-picture-setup"
            onSubmit={(event) => {
              event.preventDefault();
              void make(change);
            }}
          >
            <p className="fa-muted fa-small">Say what should be different. It is added to the description above and makes a new picture; this one is not edited.</p>
            <textarea aria-label="What to change" rows={2} value={change} onChange={(event) => setChange(event.target.value)} />
            <div className="fa-picture-actions">
              <Button type="submit" size="sm" variant="primary" disabled={!change.trim()}>
                Make new picture
              </Button>
            </div>
          </form>
        )}
        {status && !status.enabled && <PictureSetup onReady={setStatus} />}
      </div>
    </div>
  );
}
