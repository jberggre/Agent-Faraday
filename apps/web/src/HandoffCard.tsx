import { useEffect, useRef, useState } from "react";
import { apiGet, apiPost } from "./api.ts";
import type { NotifyFn, Page } from "./types.ts";
import { Button, Icon } from "./ui.tsx";

// The shapes the server sends from GET /api/handoff/<sessionId>. Copied here because web code does not import kernel.
interface HandoffHelper {
  id: string;
  name: string;
  /** Whose limits a hand-off uses. */
  plan: string;
  ready: boolean;
  /** What is missing when it is not ready. */
  need: "install" | "check" | null;
}

interface HandoffOffer {
  sessionId: string;
  runId: string;
  reason: string;
  folder: string;
  prompt: string;
  mode: "build" | "review" | "plan" | "research";
  helpers: HandoffHelper[];
  confined: boolean;
}

interface HandoffReply {
  offer: HandoffOffer | null;
  barred?: string;
}

const FINISHED = new Set(["done", "failed", "cancelled"]);

function missingText(helper: HandoffHelper): string {
  return helper.need === "install" ? `${helper.name}: not installed` : `${helper.name}: installed, needs its check`;
}

function errorText(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

/**
 * Offers to hand a finished run to an online helper. Nothing is sent until the owner presses the send button.
 * Renders nothing while a run is active.
 */
export function HandoffCard({
  sessionId,
  runs,
  refresh,
  notify,
  navigate,
}: {
  sessionId: string;
  runs: Array<{ id: string; status: string; model?: string }>;
  refresh: () => Promise<void>;
  notify: NotifyFn;
  navigate: (page: Page) => void;
}) {
  const [offer, setOffer] = useState<HandoffOffer | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const [dismissed, setDismissed] = useState<string[]>([]);
  const [helperId, setHelperId] = useState("");
  const [prompt, setPrompt] = useState("");
  const [sending, setSending] = useState(false);
  const [asking, setAsking] = useState(false);
  // Counts the requests, so a response for an older chat or an older press is ignored.
  const seq = useRef(0);

  const last = runs.at(-1);
  const lastId = last?.id ?? null;
  const lastFinished = last ? FINISHED.has(last.status) : false;
  const anyActive = runs.some((run) => !FINISHED.has(run.status));

  const showOffer = (next: HandoffOffer) => {
    setOffer(next);
    setPrompt(next.prompt);
    setHelperId(next.helpers.find((helper) => helper.ready)?.id ?? "");
  };

  // Refetch when the chat changes or its latest run finishes. Responses from an older request are ignored.
  useEffect(() => {
    const mine = ++seq.current;
    setOffer(null);
    setNote(null);
    setPrompt("");
    setHelperId("");
    if (!lastId || !lastFinished) return;
    apiGet<HandoffReply>(`/handoff/${encodeURIComponent(sessionId)}`)
      .then((reply) => {
        if (mine === seq.current && reply.offer) showOffer(reply.offer);
      })
      .catch(() => undefined);
  }, [sessionId, lastId, lastFinished]);

  // A helper's own run is not offered on to another helper.
  if (!last || !lastFinished || anyActive || last.model?.startsWith("helper:") || dismissed.includes(last.id)) return null;

  const askForHelper = async () => {
    const mine = seq.current;
    setAsking(true);
    setNote(null);
    try {
      const reply = await apiGet<HandoffReply>(`/handoff/${encodeURIComponent(sessionId)}?asked=1`);
      if (mine !== seq.current) return;
      if (reply.offer) showOffer(reply.offer);
      else setNote(reply.barred ? `${reply.barred} Nothing is sent from this chat.` : "There is nothing to hand over for this run.");
    } catch (error) {
      if (mine === seq.current) notify(errorText(error), "error");
    } finally {
      if (mine === seq.current) setAsking(false);
    }
  };

  const dismiss = (runId: string) => {
    setDismissed((list) => [...list, runId]);
    setOffer(null);
  };

  const send = async (current: HandoffOffer) => {
    const helper = current.helpers.find((item) => item.id === helperId && item.ready);
    if (!helper) return;
    setSending(true);
    try {
      await apiPost("/handoff", {
        sessionId: current.sessionId,
        runId: current.runId,
        helperId: helper.id,
        prompt,
        confined: current.confined,
      });
      dismiss(current.runId);
      notify(`Sent to ${helper.name}.`, "ok");
      await refresh();
    } catch (error) {
      notify(errorText(error), "error");
    } finally {
      setSending(false);
    }
  };

  if (!offer || dismissed.includes(offer.runId)) {
    return (
      <div className="fa-approval-actions">
        <button type="button" className="fa-link-btn" disabled={asking} onClick={() => void askForHelper()}>
          Hand this to an online helper
        </button>
        {note && <p className="fa-small-note">{note}</p>}
      </div>
    );
  }

  const ready = offer.helpers.filter((helper) => helper.ready);
  const waiting = offer.helpers.filter((helper) => !helper.ready);
  const selected = ready.find((helper) => helper.id === helperId) ?? ready[0];

  return (
    <div className="fa-approval is-pending">
      <div className="fa-approval-head">
        <span className="fa-approval-icon">
          <Icon name="plug" size={16} />
        </span>
        <div className="fa-approval-title">
          <strong>Hand this to an online helper?</strong>
          <p className="fa-approval-reason">{offer.reason}</p>
        </div>
      </div>

      {ready.length > 0 && (
        <div className="fa-approval-actions" role="radiogroup" aria-label="Helper">
          {ready.map((helper) => (
            <label key={helper.id} className="fa-small-note">
              <input
                type="radio"
                name={`handoff-helper-${offer.runId}`}
                checked={selected?.id === helper.id}
                disabled={sending}
                onChange={() => setHelperId(helper.id)}
              />{" "}
              {helper.name}
            </label>
          ))}
        </div>
      )}
      {waiting.map((helper) => (
        <p key={helper.id} className="fa-small-note">{missingText(helper)}</p>
      ))}

      <p className="fa-small-note">It gets a throwaway copy of this folder: {offer.folder}</p>
      {offer.confined ? (
        <p className="fa-small-note">It cannot see your other files, apart from its own settings and sign-in folder. It can reach the internet, but nothing on this computer or your local network.</p>
      ) : (
        <div className="fa-note fa-note-warn">
          <Icon name="alert" size={14} />
          <span>The sandbox does not work on this computer, so no helper can be run. See Settings for how to fix it.</span>
        </div>
      )}
      {selected && <p className="fa-small-note">The text below, and the files it reads in that copy, go online. This uses {selected.plan}.</p>}
      <p className="fa-small-note">
        {offer.mode === "build"
          ? "Its changes to text files are made in your project, and Revert run in the side panel undoes them."
          : "It only reads and reports. Nothing is changed."}
      </p>

      <label className="fa-field">
        <span>What will be sent</span>
        <textarea rows={5} value={prompt} disabled={sending} onChange={(event) => setPrompt(event.target.value)} />
      </label>

      {selected ? (
        <div className="fa-approval-actions">
          <Button variant="primary" size="sm" disabled={sending || !prompt.trim() || !offer.confined} onClick={() => void send(offer)}>
            Yes, send it to {selected.name}
          </Button>
          <Button variant="ghost" size="sm" disabled={sending} onClick={() => dismiss(offer.runId)}>
            Not now
          </Button>
        </div>
      ) : (
        <>
          <p className="fa-small-note">No online helper is set up yet. Set one up on the Connect page.</p>
          <div className="fa-approval-actions">
            <Button variant="subtle" size="sm" onClick={() => navigate("connect")}>
              Open Connect
            </Button>
            <Button variant="ghost" size="sm" onClick={() => dismiss(offer.runId)}>
              Not now
            </Button>
          </div>
        </>
      )}
    </div>
  );
}
