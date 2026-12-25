// One card per online helper with one main button. It is the same card in first-run setup and under Connect.

import type { LinkResult, LinkStatus } from "@faraday/protocol";
import type { Press } from "./linkApi.ts";
import { Badge, Button } from "./ui.tsx";
import "./link.css";

const BADGE: Record<LinkResult, [string, "ok" | "warn" | "neutral"]> = {
  ready: ["Connected", "ok"],
  unchecked: ["Not checked yet", "neutral"],
  not_installed: ["Not installed", "neutral"],
  broken: ["Not working", "warn"],
  needs_sign_in: ["Needs sign-in", "warn"],
  failed: ["Check failed", "warn"],
  timed_out: ["Check timed out", "warn"],
  cancelled: ["Cancelled", "neutral"],
  unavailable: ["Can't run here", "warn"],
};
const WORKING = { installing: "Installing…", signing_in: "Waiting for sign-in", checking: "Checking…" };

const BUTTON: Record<LinkResult, string> = {
  ready: "Check again",
  unchecked: "Set up",
  not_installed: "Install and set up",
  broken: "Reinstall and set up",
  needs_sign_in: "Open sign-in window",
  failed: "Try again",
  timed_out: "Try again",
  cancelled: "Set up",
  unavailable: "Try again",
};

/** What the press will do, said before it, when it would install something. */
function InstallNotice({ link }: { link: LinkStatus }) {
  return (
    <div className="fa-link-notice">
      <p className="fa-small-note">
        Pressing the button downloads {link.name} from its maker and installs it for your account only, with no admin password. Then it
        opens a window for you to sign in, and checks that it works. The command it runs:
      </p>
      <code className="fa-link-command">{link.installCommand}</code>
      <p className="fa-small-note">
        It installs to {link.installsTo}.{link.replaces && " This replaces the program now there."}
        {link.leaves && ` The program at ${link.leaves} is left as it is.`}
      </p>
    </div>
  );
}

export function HelperLinkCard({ link, summary, press }: { link: LinkStatus; summary?: string; press: Press }) {
  const working = link.step !== "idle";
  const [label, tone] = working ? [WORKING[link.step as keyof typeof WORKING], "neutral" as const] : BADGE[link.result];
  const installs = !working && (link.result === "not_installed" || link.result === "broken");
  return (
    <article className="fa-market-card fa-link-card">
      <header className="fa-market-card-head">
        <div className="fa-row-main">
          <strong>{link.name}</strong>
          {summary && <span className="fa-muted fa-small">{summary}</span>}
        </div>
      </header>
      <div className="fa-chip-row">
        <Badge tone={tone}>{label}</Badge>
      </div>
      <div role="status" className="fa-link-status">
        {working && <span className="fa-link-bar" aria-hidden="true" />}
        <p className="fa-small-note">{link.message}</p>
      </div>
      {installs && <InstallNotice link={link} />}
      {link.id === "agy" && !working && link.result !== "ready" && (
        <p className="fa-small-note">Antigravity keeps this sign-in in its own folder, not in the password keyring, because Faraday runs it shut in.</p>
      )}
      <div className="fa-form-actions">
        {!working && (
          <Button variant={link.result === "ready" ? "ghost" : "primary"} size="sm" onClick={() => void press(link.id, "start", { install: installs })}>
            {BUTTON[link.result]}
          </Button>
        )}
        {link.step === "signing_in" && (
          <Button variant="primary" size="sm" onClick={() => void press(link.id, "signed-in")}>
            Check now
          </Button>
        )}
        {working && (
          <Button variant="ghost" size="sm" onClick={() => void press(link.id, "cancel")}>
            Cancel
          </Button>
        )}
      </div>
      {!working && link.details && link.result !== "ready" && (
        <details className="fa-link-details">
          <summary>Details</summary>
          <pre>{link.details}</pre>
        </details>
      )}
    </article>
  );
}
