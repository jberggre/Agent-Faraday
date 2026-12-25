// The wrapped window: a plain shell the owner types into. Faraday reads the output,
// raises a "Needs you" badge when the tool may be waiting, and prepares prompts the
// owner copies and pastes. Nothing is ever typed into the window by Faraday.

import { useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";
import { Terminal } from "@xterm/xterm";
import { FitAddon } from "@xterm/addon-fit";
import "@xterm/xterm/css/xterm.css";
import { apiGet, apiPost } from "./api.ts";
import type { NotifyFn } from "./types.ts";
import { Badge, Button, Modal } from "./ui.tsx";

interface WindowOpened {
  id: string;
  cwd?: string;
  status: "open" | "closed";
}

interface WindowRead {
  id: string;
  cwd: string;
  status: "open" | "closed";
  text: string;
  next: number;
  truncated: boolean;
  /** Raw terminal output (codes kept) for the xterm view, from rawSince. */
  raw: string;
  rawNext: number;
  attention: { reason: string; message: string } | null;
}

interface WindowListed {
  id: string;
  cwd: string;
  state: "open" | "closed";
  actions: string[];
}

interface PromptBlock {
  markdown: string;
  plain: string;
}

const POLL_MS = 400;

export function WrappedWindowPanel({ connectorId, name, onClose, notify }: { connectorId: string; name: string; onClose: () => void; notify: NotifyFn }) {
  const [folder, setFolder] = useState("");
  const [windowId, setWindowId] = useState<string | null>(null);
  const [cwd, setCwd] = useState("");
  const [closed, setClosed] = useState(false);
  const [attention, setAttention] = useState<WindowRead["attention"]>(null);
  const [line, setLine] = useState("");
  const [opening, setOpening] = useState(false);
  const [listed, setListed] = useState<WindowListed[]>([]);
  const nextRef = useRef(0);
  const rawRef = useRef(0);
  const hostRef = useRef<HTMLDivElement | null>(null);
  const xtermRef = useRef<Terminal | null>(null);
  const closedRef = useRef(false);

  const openWindow = async () => {
    setOpening(true);
    try {
      const opened = await apiPost<WindowOpened>(`/apps/${connectorId}/window`, folder.trim() ? { cwd: folder.trim() } : {});
      setWindowId(opened.id);
      setCwd(opened.cwd ?? folder.trim());
      setClosed(opened.status === "closed");
      nextRef.current = 0;
      rawRef.current = 0;
    } catch (error) {
      notify(error instanceof Error ? error.message : String(error), "error");
    } finally {
      setOpening(false);
    }
  };

  // Windows from before a restart are listed as closed, with a Reopen action that opens a new window in the same folder.
  useEffect(() => {
    if (windowId) return;
    let cancelled = false;
    apiGet<{ windows: WindowListed[] }>(`/apps/${connectorId}/windows`)
      .then((result) => {
        if (!cancelled) setListed(result.windows);
      })
      .catch(() => {
        // The list is optional: the owner can still open a new window.
      });
    return () => {
      cancelled = true;
    };
  }, [connectorId, windowId]);

  const reopenWindow = async (id: string) => {
    setOpening(true);
    try {
      const opened = await apiPost<WindowOpened>(`/apps/handoffs/${id}/reopen`);
      setWindowId(opened.id);
      setCwd(opened.cwd ?? "");
      setClosed(opened.status === "closed");
      nextRef.current = 0;
      rawRef.current = 0;
    } catch (error) {
      notify(error instanceof Error ? error.message : String(error), "error");
    } finally {
      setOpening(false);
    }
  };

  // The xterm view: one terminal per window. Typed keys and the panel size go to the owner's routes only.
  useEffect(() => {
    const host = hostRef.current;
    if (!windowId || !host) return;
    const term = new Terminal({
      cursorBlink: true,
      convertEol: false,
      fontSize: 13,
      scrollback: 5000,
      fontFamily: "ui-monospace, SFMono-Regular, Menlo, monospace",
    });
    const fit = new FitAddon();
    term.loadAddon(fit);
    term.open(host);
    xtermRef.current = term;
    let keys = "";
    let keyTimer: number | null = null;
    let sizeTimer: number | null = null;
    let lastSize = "";
    const flushKeys = () => {
      keyTimer = null;
      const typed = keys;
      keys = "";
      if (!typed || closedRef.current) return;
      apiPost(`/apps/handoffs/${windowId}/input`, { text: typed }).catch((error) => {
        notify(error instanceof Error ? error.message : String(error), "error");
      });
    };
    const sendSize = () => {
      sizeTimer = null;
      const size = `${term.cols}x${term.rows}`;
      if (size === lastSize || closedRef.current) return;
      lastSize = size;
      apiPost(`/apps/handoffs/${windowId}/resize`, { cols: term.cols, rows: term.rows }).catch(() => {
        lastSize = "";
      });
    };
    const scheduleSize = () => {
      fit.fit();
      if (sizeTimer !== null) window.clearTimeout(sizeTimer);
      sizeTimer = window.setTimeout(sendSize, 150);
    };
    const onData = term.onData((data) => {
      if (closedRef.current) return;
      keys += data;
      if (keyTimer === null) keyTimer = window.setTimeout(flushKeys, 30);
    });
    const observer = new ResizeObserver(() => scheduleSize());
    observer.observe(host);
    scheduleSize();
    return () => {
      observer.disconnect();
      onData.dispose();
      if (keyTimer !== null) window.clearTimeout(keyTimer);
      if (sizeTimer !== null) window.clearTimeout(sizeTimer);
      term.dispose();
      if (xtermRef.current === term) xtermRef.current = null;
    };
    // notify is recreated on each render; the terminal only needs to follow the window id.
  }, [windowId]);

  useEffect(() => {
    closedRef.current = closed;
    if (xtermRef.current) xtermRef.current.options.disableStdin = closed;
  }, [closed, windowId]);

  // Poll the output. The server keeps the buffers and the attention check; the UI asks from an offset.
  useEffect(() => {
    if (!windowId || closed) return;
    let cancelled = false;
    const poll = async () => {
      try {
        const read = await apiGet<WindowRead>(`/apps/handoffs/${windowId}/output?since=${nextRef.current}&rawSince=${rawRef.current}`);
        if (cancelled) return;
        nextRef.current = read.next;
        rawRef.current = read.rawNext;
        if (read.raw) xtermRef.current?.write(read.raw);
        setAttention(read.attention);
        if (read.status === "closed") setClosed(true);
      } catch {
        // A failed poll is retried on the next tick.
      }
    };
    void poll();
    const timer = window.setInterval(() => void poll(), POLL_MS);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [windowId, closed]);

  const sendLine = async (event: FormEvent) => {
    event.preventDefault();
    if (!windowId || closed) return;
    try {
      await apiPost(`/apps/handoffs/${windowId}/input`, { text: `${line}\n` });
      setLine("");
      setAttention(null);
    } catch (error) {
      notify(error instanceof Error ? error.message : String(error), "error");
    }
  };

  const stop = async () => {
    if (!windowId) return;
    try {
      await apiPost(`/apps/handoffs/${windowId}/close`);
      setClosed(true);
    } catch (error) {
      notify(error instanceof Error ? error.message : String(error), "error");
    }
  };

  // Closing the panel ends the window, so its shell and any jobs it started do not keep running unseen.
  // If the stop fails the panel stays open, so the owner can see the window and try again.
  const dismiss = async () => {
    if (windowId && !closed) {
      try {
        await apiPost(`/apps/handoffs/${windowId}/close`);
        setClosed(true);
      } catch (error) {
        notify(error instanceof Error ? error.message : String(error), "error");
        return;
      }
    }
    onClose();
  };

  return (
    <Modal title={`${name} window`} onClose={() => void dismiss()} wide>
      {!windowId ? (
        <div className="fa-window-start">
          <p className="fa-small-note">
            Faraday opens a plain shell in the folder you pick. You type in it yourself and run {name} there. Faraday never runs {name} and never types for you.
          </p>
          <label className="fa-field">
            <span>Workspace folder</span>
            <input value={folder} onChange={(event) => setFolder(event.target.value)} placeholder="Leave empty for your home folder" />
          </label>
          <div className="fa-form-actions">
            <Button variant="primary" onClick={() => void openWindow()} disabled={opening}>
              {opening ? "Opening..." : "Open window"}
            </Button>
          </div>
          {listed
            .filter((item) => item.state === "closed")
            .map((item) => (
              <div key={item.id} className="fa-form-actions">
                <span className="fa-small-note">Closed. {item.cwd}</span>
                <Button variant="ghost" onClick={() => void reopenWindow(item.id)} disabled={opening || !item.actions.includes("reopen")}>
                  Reopen
                </Button>
              </div>
            ))}
        </div>
      ) : (
        <div className="fa-window-layout">
          <section className="fa-window-main">
            <div className="fa-chip-row">
              <Badge tone={closed ? "neutral" : "ok"}>{closed ? "Closed" : "Open"}</Badge>
              {attention && !closed && (
                <Badge tone="warn" title={attention.reason}>
                  Waiting for you
                </Badge>
              )}
              <span className="fa-small-note">{cwd}</span>
            </div>
            {attention && !closed && <p className="fa-window-attention">{attention.message}</p>}
            <div ref={hostRef} className="fa-window-term fa-window-xterm" aria-label="Window output" role="group" />
            <form className="fa-window-input" onSubmit={(event) => void sendLine(event)}>
              <input
                value={line}
                onChange={(event) => setLine(event.target.value)}
                placeholder={closed ? "Window closed" : "Type here. Press Enter to send."}
                disabled={closed}
                aria-label="Type into the window"
              />
              <Button type="submit" variant="primary" disabled={closed}>
                Send
              </Button>
              <Button variant="ghost" onClick={() => void stop()} disabled={closed}>
                Stop
              </Button>
            </form>
            <p className="fa-small-note">Closing this panel also closes the window.</p>
          </section>
          <PromptBox handoffId={windowId} notify={notify} />
        </div>
      )}
    </Modal>
  );
}

function PromptBox({ handoffId, notify }: { handoffId: string; notify: NotifyFn }) {
  const [title, setTitle] = useState("");
  const [task, setTask] = useState("");
  const [files, setFiles] = useState<string[]>([]);
  const [picked, setPicked] = useState<string[]>([]);
  const [prompt, setPrompt] = useState<PromptBlock | null>(null);
  const [copied, setCopied] = useState<string | null>(null);

  useEffect(() => {
    apiGet<{ files: string[] }>(`/apps/handoffs/${handoffId}/files`)
      .then((result) => setFiles(result.files))
      .catch((error) => notify(error instanceof Error ? error.message : String(error), "error"));
    // Only the handoff id matters here; notify is recreated on each render.
  }, [handoffId]);

  const build = async () => {
    try {
      setPrompt(await apiPost<PromptBlock>(`/apps/handoffs/${handoffId}/prompt`, { title, task, files: picked }));
      setCopied(null);
    } catch (error) {
      notify(error instanceof Error ? error.message : String(error), "error");
    }
  };

  const copy = async (format: "markdown" | "plain") => {
    if (!prompt) return;
    try {
      await navigator.clipboard.writeText(format === "markdown" ? prompt.markdown : prompt.plain);
      setCopied(format);
      await apiPost(`/apps/handoffs/${handoffId}/copied`, { format });
    } catch {
      notify("Copy did not work here. Select the text and copy it by hand.", "error");
    }
  };

  const toggle = (file: string) => setPicked((current) => (current.includes(file) ? current.filter((item) => item !== file) : [...current, file]));

  return (
    <aside className="fa-window-prompts">
      <h3>Text to paste</h3>
      <p className="fa-small-note">Write the task and pick files. Copy the block and paste it into the window yourself.</p>
      <label className="fa-field">
        <span>Title (optional)</span>
        <input value={title} onChange={(event) => setTitle(event.target.value)} />
      </label>
      <label className="fa-field">
        <span>Task</span>
        <textarea rows={4} value={task} onChange={(event) => setTask(event.target.value)} />
      </label>
      <div className="fa-window-files" role="group" aria-label="Workspace files">
        {files.length === 0 && <span className="fa-small-note">No files listed.</span>}
        {files.map((file) => (
          <label key={file} className="fa-window-file">
            <input type="checkbox" checked={picked.includes(file)} onChange={() => toggle(file)} />
            <span>{file}</span>
          </label>
        ))}
      </div>
      <Button variant="primary" size="sm" onClick={() => void build()} disabled={!task.trim()}>
        Write prompt
      </Button>
      {prompt && (
        <div className="fa-window-copy">
          <Button variant="primary" onClick={() => void copy("markdown")}>
            {copied === "markdown" ? "Copied with formatting" : "Copy with formatting (markdown)"}
          </Button>
          <Button variant="primary" onClick={() => void copy("plain")}>
            {copied === "plain" ? "Copied plain text" : "Copy as plain text"}
          </Button>
          <pre className="fa-command-box">
            <code>{prompt.plain}</code>
          </pre>
        </div>
      )}
    </aside>
  );
}
