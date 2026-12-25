// Virtual desktop panel on the Connect page. Hidden unless the daemon runs with FARADAY_DESKTOP=1.
// With the experimental switch off it is one small toggle row. While the desktop runs, the banner,
// the countdown and the Stop button stay in view. All words come from desktopModel.ts.
import { useCallback, useEffect, useState } from "react";
import { apiGet, apiPost, apiPut } from "./api.ts";
import { clampMinutes, desktopView, type DesktopStatusShape } from "./desktopModel.ts";
import type { NotifyFn } from "./types.ts";
import { Button, Card, Toggle } from "./ui.tsx";

const POLL_MS = 1000;

export function DesktopPanel({ notify }: { notify: NotifyFn }) {
  const [status, setStatus] = useState<DesktopStatusShape | null>(null);
  const [now, setNow] = useState(() => new Date().toISOString());
  const [minutes, setMinutes] = useState<number | null>(null);
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    try {
      setStatus(await apiGet<DesktopStatusShape>("/desktop/status"));
    } catch {
      setStatus(null);
    }
    setNow(new Date().toISOString());
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  // Poll once a second while running, so the countdown moves and a grant that ends is seen.
  useEffect(() => {
    if (!status?.running) return undefined;
    const timer = window.setInterval(() => void load(), POLL_MS);
    return () => window.clearInterval(timer);
  }, [status?.running, load]);

  const act = async (run: () => Promise<DesktopStatusShape>) => {
    setBusy(true);
    try {
      setStatus(await run());
      setNow(new Date().toISOString());
    } catch (err) {
      notify(err instanceof Error ? err.message : String(err), "error");
    } finally {
      setBusy(false);
    }
  };

  const view = desktopView(status, now);
  if (!view.show) return null;
  const chosen = clampMinutes(minutes ?? view.defaultMinutes, view.maxMinutes, view.defaultMinutes);

  return (
    <Card tone={view.banner ? "warn" : undefined}>
      {view.banner && (
        <p className="fa-small-note" role="status" aria-live="polite">
          <strong>{view.banner}</strong>
          {view.display ? ` (display ${view.display})` : ""}. {view.countdown}
        </p>
      )}
      <div className="fa-form-actions">
        <Toggle
          checked={view.toggleOn}
          label={view.toggleLabel}
          disabled={busy}
          onChange={(next) => void act(() => apiPut<DesktopStatusShape>("/desktop/settings", { enabled: next }))}
        />
        <span>{view.toggleLabel}</span>
        {view.showStop && (
          <Button variant="danger" size="sm" disabled={busy} onClick={() => void act(() => apiPost<DesktopStatusShape>("/desktop/stop"))}>
            Stop
          </Button>
        )}
      </div>
      <p className="fa-small-note" id="desktop-warning">
        {view.warning}
      </p>

      {view.showControls && (
        <div className="fa-stack-sm">
          {view.showStart && (
            <>
              <label className="fa-field">
                <span>Time limit in minutes (1 to {view.maxMinutes})</span>
                <input
                  type="number"
                  min={1}
                  max={view.maxMinutes}
                  value={chosen}
                  onChange={(event) => setMinutes(Number(event.target.value))}
                  aria-describedby="desktop-grant-warning"
                />
              </label>
              {view.grantWarning && (
                <p className="fa-small-note" id="desktop-grant-warning">
                  If you plan to open Freebuff or DeepAI Code in this desktop: {view.grantWarning}
                </p>
              )}
              <div className="fa-form-actions">
                <Button variant="primary" size="sm" disabled={busy} onClick={() => void act(() => apiPost<DesktopStatusShape>("/desktop/start", { minutes: chosen }))}>
                  Start the virtual desktop
                </Button>
              </div>
            </>
          )}
          {view.showStop && (
            <>
              {view.targetWarning && (
                <p className="fa-form-error" role="alert">
                  {view.targetWarning}
                </p>
              )}
              <div className="fa-form-actions">
                <span>Viewer: {view.viewerLabel}</span>
                <Button size="sm" disabled={busy || !view.banner} onClick={() => void act(() => apiPost<DesktopStatusShape>("/desktop/takeover"))}>
                  {view.takeoverLabel}
                </Button>
              </div>
              {view.viewerNote && <p className="fa-small-note">{view.viewerNote}</p>}
            </>
          )}
        </div>
      )}
    </Card>
  );
}
