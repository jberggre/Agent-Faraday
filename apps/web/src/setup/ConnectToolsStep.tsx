// "Connect your tools", shown under the benchmark in the same wizard step.
// It is independent of the benchmark, so the benchmark keeps running while the
// owner connects tools. Skipping only hides this section.

import { useState } from "react";
import { HelperLinkCard } from "../HelperLink.tsx";
import { useLinks } from "../linkApi.ts";
import { Button } from "../ui.tsx";

export function ConnectToolsStep() {
  const { links, error, press } = useLinks();
  const [skipped, setSkipped] = useState(false);

  if (skipped) {
    return (
      <section className="fa-wizard-connect is-skipped">
        <p className="fa-muted">Connecting tools is skipped for now. You can connect them later from Connect.</p>
        <Button variant="ghost" size="sm" onClick={() => setSkipped(false)}>
          Show tools
        </Button>
      </section>
    );
  }

  const connected = (links ?? []).filter((link) => link.result === "ready").length;

  return (
    <section className="fa-wizard-connect">
      <header className="fa-wizard-connect-head">
        <div>
          <h3 className="fa-card-title">Connect your tools</h3>
          <p className="fa-muted fa-small">
            {connected > 0 ? `${connected} connected. ` : ""}Optional. Faraday can hand a job that is too big for your model to Claude Code or the Antigravity CLI. One button sets each one up.
          </p>
        </div>
        <Button variant="subtle" size="sm" onClick={() => setSkipped(true)}>
          Skip for now
        </Button>
      </header>

      {error && <p className="fa-form-error">{error}</p>}
      {!links && !error && <p className="fa-muted fa-small">Scanning this computer for tools...</p>}

      {links && (
        <div className="fa-market-grid">
          {links.map((link) => (
            <HelperLinkCard key={link.id} link={link} press={press} />
          ))}
        </div>
      )}
    </section>
  );
}
