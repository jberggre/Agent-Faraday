import { useEffect, useState } from "react";
import { apiGet, apiPost, apiPut } from "../api.ts";
import type { NotifyFn } from "../types.ts";
import { Button, Card, Toggle } from "../ui.tsx";

interface BrowserStatus {
  enabled: boolean;
  preview: boolean;
  found: string | null;
}

function errorMessage(err: unknown): string {
  return err instanceof Error ? err.message : String(err);
}

export function BrowserCard({ notify }: { notify: NotifyFn }) {
  const [browser, setBrowser] = useState<BrowserStatus | null>(null);
  const [loadError, setLoadError] = useState("");
  const [busy, setBusy] = useState(false);

  const load = async () => {
    try {
      const data = await apiGet<{ ok: boolean; browser: BrowserStatus }>("/browser");
      setBrowser(data.browser);
      setLoadError("");
    } catch (err) {
      setLoadError(errorMessage(err));
    }
  };

  useEffect(() => {
    void load();
  }, []);

  const update = async (patch: { enabled?: boolean; preview?: boolean }) => {
    setBusy(true);
    try {
      const data = await apiPut<{ ok: boolean; browser: BrowserStatus }>("/browser", patch);
      setBrowser(data.browser);
    } catch (err) {
      notify(errorMessage(err), "error");
      await load();
    } finally {
      setBusy(false);
    }
  };

  const openWindow = async () => {
    setBusy(true);
    try {
      await apiPost("/browser/open");
    } catch (err) {
      notify(errorMessage(err), "error");
    } finally {
      setBusy(false);
    }
  };

  const notFound = browser !== null && browser.found === null;

  return (
    <Card title="Websites" subtitle="Let Faraday open websites in its own browser window.">
      {!browser && !loadError && <p className="fa-muted fa-small">Checking for a browser...</p>}
      {loadError && <p className="fa-small-note">Could not load the browser settings: {loadError}</p>}

      {browser && (
        <div className="fa-stack-sm">
          <div className="fa-tool-toggle">
            <div>
              <span className="fa-field-title">Let Faraday use websites</span>
              <p className="fa-muted">
                Faraday gets its own empty browser. It never uses your Chrome or its sign-ins, never types passwords or payment details, and asks before anything is sent.
              </p>
            </div>
            <Toggle
              checked={browser.enabled}
              label="Let Faraday use websites"
              disabled={busy}
              onChange={(next) => void update({ enabled: next })}
            />
          </div>

          <p className="fa-small-note">
            Know its limits. It does not catch everything: opening a link or searching can change something on a site without asking, and text it types can reach a site before you approve a form. Uploads, downloads and chat boxes do not work. It needs Chrome or Chromium already installed (Google Chrome is the safer choice). It has had little use on real websites.
          </p>

          {browser.enabled && (
            <>
              <label className="fa-check-line">
                <input
                  type="checkbox"
                  checked={browser.preview}
                  disabled={busy}
                  onChange={(e) => void update({ preview: e.target.checked })}
                />
                Allow it to ask to open my project's preview page
              </label>

              <div className="fa-form-actions">
                <Button variant="primary" size="sm" disabled={busy || notFound} onClick={() => void openWindow()}>
                  Open the window to sign in
                </Button>
              </div>
              <p className="fa-small-note">Sites you sign in to are only shown to models on this computer.</p>
            </>
          )}

          {notFound && (
            <p className="fa-form-error" role="alert">
              No Chrome or Chromium was found on this computer. Install one to use this. Faraday downloads nothing by itself.
            </p>
          )}
        </div>
      )}
    </Card>
  );
}
