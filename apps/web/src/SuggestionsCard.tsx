// Today card for proactive help: what Faraday noticed, the finished draft to look at, and the owner's answer.
// It loads /api/suggestions itself and checks again more often while Faraday is working.
import { useCallback, useEffect, useState } from "react";
import type { NotifyFn } from "./types.ts";
import { Badge, Button, Card } from "./ui.tsx";
import { apiGet, apiPost } from "./api.ts";

interface SuggestionView {
  id: string;
  area: string;
  title: string;
  why: string;
  offer: string;
  maker: "none" | "files" | "code" | "design";
  facts: string[];
  factKeys: string[];
  status: "proposed" | "drafting" | "ready" | "failed";
  note: string;
}

interface SuggestionsBody {
  suggestions: SuggestionView[];
  lastScan: { at: number; outcome: string; detail: string } | null;
  busy: "scan" | "draft" | null;
  sources: Array<{ id: string; label: string; reads: string; on: boolean }>;
  autoDrafts: Array<{ id: string; label: string; on: boolean }>;
  proposedFacts: string[];
}

interface DraftFile {
  name: string;
  kind: "text" | "image" | "other";
  size: number;
  text: string;
}

const USE_NOTE = {
  none: "Use it copies this to your Faraday Drafts folder. Nothing is run or installed.",
  files: "Use it copies this to your Faraday Drafts folder. Nothing is run or installed.",
  design: "Use it copies the designs to your Faraday Drafts folder. Nothing is printed or put on the website.",
  code: "Use it saves the changes as a separate branch in the project. Your current files stay as they are.",
};

function DraftView({ id, notify }: { id: string; notify: NotifyFn }) {
  const [files, setFiles] = useState<DraftFile[] | null>(null);
  useEffect(() => {
    apiGet<{ files: DraftFile[] }>(`/suggestions/${id}/draft`)
      .then((body) => setFiles(body.files))
      .catch((error: unknown) => notify(error instanceof Error ? error.message : String(error), "error"));
  }, [id, notify]);
  if (!files) return <p className="fa-small fa-muted">Loading the draft.</p>;
  const other = files.filter((f) => f.kind === "other");
  return (
    <div className="fa-stack-sm">
      {files.map((f, i) =>
        f.kind === "image" ? (
          <figure key={f.name} style={{ margin: 0 }}>
            <img src={f.text} alt={`Preview of ${f.name}`} style={{ maxWidth: "min(100%, 420px)", height: "auto", borderRadius: 8 }} />
            <figcaption className="fa-small fa-muted">{f.name}</figcaption>
          </figure>
        ) : f.kind === "text" ? (
          <details key={f.name} open={i === 0}>
            <summary>{f.name}</summary>
            <pre className="fa-small" style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere", maxHeight: 420, overflow: "auto" }}>{f.text}</pre>
          </details>
        ) : null,
      )}
      {other.length > 0 && <p className="fa-small fa-muted">Also in the draft: {other.map((f) => f.name).join(", ")}</p>}
    </div>
  );
}

function SuggestionItem({ s, busy, working, act, notify }: { s: SuggestionView; busy: boolean; working: boolean; act: (id: string, action: string, body?: Record<string, unknown>) => Promise<void>; notify: NotifyFn }) {
  const [open, setOpen] = useState(false);
  const [change, setChange] = useState<string | null>(null);
  const badge = s.status === "ready" ? <Badge tone="ok">Draft ready</Badge> : s.status === "drafting" ? <Badge tone="warn">Making a draft</Badge> : <Badge>{s.area}</Badge>;
  return (
    <Card title={s.title} subtitle={s.why} actions={badge}>
      <div className="fa-stack-sm">
        <p className="fa-small">{s.offer}</p>
        {s.factKeys.filter((key) => key.startsWith("file:")).map((key) => (
          <p key={key} className="fa-small fa-muted" style={{ overflowWrap: "anywhere" }}>From your file {key.slice("file:".length)}</p>
        ))}
        {s.note && <p className="fa-small fa-muted">{s.note}</p>}
        <details>
          <summary className="fa-small">What I noticed</summary>
          <ul className="fa-small">{s.facts.map((f) => <li key={f} style={{ overflowWrap: "anywhere" }}>{f}</li>)}</ul>
        </details>
        {s.status === "ready" && open && <DraftView id={s.id} notify={notify} />}
        {s.status === "ready" && open && <p className="fa-small fa-muted">{USE_NOTE[s.maker]}</p>}
        {change !== null && s.status === "ready" && (
          <div className="fa-stack-sm">
            <label className="fa-small" htmlFor={`change-${s.id}`}>What should be different?</label>
            <textarea id={`change-${s.id}`} rows={3} value={change} onChange={(e) => setChange(e.target.value)} />
            <div className="fa-card-actions">
              <Button variant="primary" size="sm" disabled={busy || working || change.trim() === ""} onClick={() => void act(s.id, "change", { text: change }).then(() => setChange(null))}>Make the change</Button>
              <Button variant="ghost" size="sm" onClick={() => setChange(null)}>Cancel</Button>
            </div>
          </div>
        )}
        {s.status === "ready" && change === null && (
          <div className="fa-card-actions">
            {!open && <Button variant="primary" size="sm" onClick={() => setOpen(true)}>Look at the draft</Button>}
            {open && <Button variant="primary" size="sm" disabled={busy} onClick={() => void act(s.id, "use")}>Use it</Button>}
            {open && <Button variant="ghost" size="sm" disabled={busy} onClick={() => setChange("")}>Change it</Button>}
            <Button variant="ghost" size="sm" disabled={busy} onClick={() => void act(s.id, "discard")}>Discard</Button>
          </div>
        )}
        {(s.status === "proposed" || s.status === "failed") && s.maker === "design" && !s.factKeys.some((key) => key.startsWith("file:")) && (
          <p className="fa-small fa-muted">Making these searches the web for the title above, unless it is about a private project.</p>
        )}
        {(s.status === "proposed" || s.status === "failed") && (
          <div className="fa-card-actions">
            <Button variant="primary" size="sm" disabled={busy || working} onClick={() => void act(s.id, "accept")}>
              {s.status === "failed" ? "Try again" : s.maker === "none" ? "Write me the steps" : "Make a draft"}
            </Button>
            <Button variant="ghost" size="sm" disabled={busy} onClick={() => void act(s.id, "later")}>Not now</Button>
            <Button variant="ghost" size="sm" disabled={busy} onClick={() => void act(s.id, "never")}>Never suggest this</Button>
          </div>
        )}
        {s.status === "drafting" && <p className="fa-small fa-muted">This can take a while. The draft is made on this computer, and this card updates by itself.</p>}
      </div>
    </Card>
  );
}

export function SuggestionsCard({ notify }: { notify: NotifyFn }) {
  const [data, setData] = useState<SuggestionsBody | null>(null);
  const [facts, setFacts] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    try {
      setData(await apiGet<SuggestionsBody>("/suggestions"));
    } catch {
      // Keep the last view; the next check tries again.
    }
  }, []);

  const working = Boolean(data?.busy);
  useEffect(() => {
    void load();
    const timer = window.setInterval(() => void load(), working ? 10_000 : 120_000);
    return () => window.clearInterval(timer);
  }, [working, load]);

  if (!data) return null;

  const post = async (path: string, body?: Record<string, unknown>, done?: string) => {
    setBusy(true);
    try {
      const out = await apiPost<{ message?: string }>(path, body);
      const message = out?.message ?? done;
      if (message) notify(message, "ok");
      await load();
    } catch (error) {
      notify(error instanceof Error ? error.message : String(error), "error");
    } finally {
      setBusy(false);
    }
  };
  const act = (id: string, action: string, body?: Record<string, unknown>) => post(`/suggestions/${id}/${action}`, body);

  return (
    <div className="fa-stack">
      {data.suggestions.map((s) => <SuggestionItem key={s.id} s={s} busy={busy} working={working} act={act} notify={notify} />)}

      {data.proposedFacts.length > 0 && (
        <Card title="Is this right?" subtitle="These facts help Faraday find better ways to help you. Edit them, one per line, then save.">
          <div className="fa-stack-sm">
            <textarea aria-label="Facts about you" rows={5} value={facts ?? data.proposedFacts.join("\n")} onChange={(e) => setFacts(e.target.value)} />
            <div className="fa-card-actions">
              <Button variant="primary" size="sm" disabled={busy} onClick={() => void post("/suggestions/facts", { facts: (facts ?? data.proposedFacts.join("\n")).split("\n") }, "Saved. Faraday will use these facts.")}>Save</Button>
            </div>
          </div>
        </Card>
      )}

      <Card
        title="Ways I can help"
        subtitle={data.busy === "scan" ? "Looking around now." : data.lastScan ? `${data.lastScan.detail} Last looked ${new Date(data.lastScan.at).toLocaleString([], { dateStyle: "medium", timeStyle: "short" })}.` : "I look around a few times a day and suggest ways to help."}
        actions={<Button variant="ghost" size="sm" disabled={busy || working} onClick={() => void post("/suggestions/scan")}>Look now</Button>}
      >
        <details>
          <summary className="fa-small">What I look at</summary>
          <div className="fa-stack-sm">
            {data.sources.map((source) => (
              <label key={source.id} className="fa-small">
                <input type="checkbox" checked={source.on} disabled={busy} onChange={(e) => void post("/suggestions/sources", { id: source.id, on: e.target.checked })} /> <strong>{source.label}.</strong> {source.reads}.
              </label>
            ))}
            <p className="fa-small fa-muted">Read on this computer by the local model only, and nothing from your files goes to the internet. I do not read your photos or mail. Turning off Your files also deletes what I noted from them.</p>
          </div>
        </details>
        <details>
          <summary className="fa-small">What I may prepare before you ask</summary>
          <div className="fa-stack-sm">
            {data.autoDrafts.map((kind) => (
              <label key={kind.id} className="fa-small">
                <input type="checkbox" checked={kind.on} disabled={busy} onChange={(e) => void post("/suggestions/auto-drafts", { maker: kind.id, on: e.target.checked })} /> {kind.label}
              </label>
            ))}
            <p className="fa-small fa-muted">When these are off, I only suggest, and you press the button for a draft. When one is on, I make up to two drafts a day for you to look at. Nothing is used until you say so.</p>
          </div>
        </details>
      </Card>
    </div>
  );
}
