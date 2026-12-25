import { useEffect, useRef } from "react";
import { Terminal } from "@xterm/xterm";
import { FitAddon } from "@xterm/addon-fit";
import "@xterm/xterm/css/xterm.css";
import { apiPost } from "../api.ts";
import {
  EMPTY_LINE,
  LOG_LIMIT,
  cursorEnd,
  cursorHome,
  deleteAfter,
  deleteBefore,
  exitNote,
  historyDown,
  historyUp,
  insertText,
  killBefore,
  moveCursor,
  normalizeOutput,
  parseKey,
  promptFor,
  pushHistory,
  redrawLine,
} from "./terminalLine.ts";
import type { LineState } from "./terminalLine.ts";

interface TerminalResult {
  exitCode: number | null;
  stdout: string;
  stderr: string;
  timedOut: boolean;
}

// Per workspace, kept while the panel stays open: the scrollback text, command history and whether the
// "cancel not supported" note has been shown. Switching tabs does not lose the transcript.
interface TerminalMemory {
  log: string;
  history: string[];
  cancelNoted: boolean;
}

const memories = new Map<string, TerminalMemory>();

// The prompt at the very end of saved scrollback, dropped when the view is restored.
const TRAILING_PROMPT = /\x1b\[1;32m[^\x1b]*\x1b\[0m \$ $/;

function memoryFor(workspaceId: string): TerminalMemory {
  let memory = memories.get(workspaceId);
  if (!memory) {
    memory = { log: "", history: [], cancelNoted: false };
    memories.set(workspaceId, memory);
  }
  return memory;
}

const THEME = {
  background: "#0b0d10",
  foreground: "#d7dde5",
  cursor: "#f0a060",
  cursorAccent: "#0b0d10",
  selectionBackground: "#3a4454",
};

// A shell-style terminal. Commands still run only through the sandboxed workspace endpoint, and each run is
// recorded by the daemon. There is no persistent shell: each Enter sends one command.
export function TerminalView({ workspaceId, workspaceName }: { workspaceId: string; workspaceName: string }) {
  const hostRef = useRef<HTMLDivElement>(null);
  const nameRef = useRef(workspaceName);
  nameRef.current = workspaceName;

  useEffect(() => {
    const host = hostRef.current;
    if (!host) return;
    const memory = memoryFor(workspaceId);
    const term = new Terminal({
      theme: THEME,
      fontFamily: 'ui-monospace, SFMono-Regular, Menlo, Consolas, "Liberation Mono", monospace',
      fontSize: 12,
      lineHeight: 1.2,
      cursorBlink: true,
      scrollback: 2000,
    });
    const fit = new FitAddon();
    term.loadAddon(fit);
    term.open(host);
    fit.fit();

    let line: LineState = EMPTY_LINE;
    let historyIndex: number | null = null;
    let draft = "";
    let busy = false;
    let disposed = false;

    const out = (text: string) => {
      term.write(text);
      memory.log = (memory.log + text).slice(-LOG_LIMIT);
    };
    const prompt = () => promptFor(nameRef.current);
    const redraw = () => out(redrawLine(prompt(), line));

    // Restore the earlier scrollback without its old prompt, then a fresh prompt.
    const restored = memory.log.replace(TRAILING_PROMPT, "");
    memory.log = restored;
    if (restored) term.write(restored);
    out(`${restored && !restored.endsWith("\r\n") ? "\r\n" : ""}${prompt()}`);

    const runCommand = async (command: string) => {
      busy = true;
      try {
        const result = await apiPost<TerminalResult>(`/workspaces/${workspaceId}/terminal`, { command });
        if (disposed) return;
        out(normalizeOutput(result.stdout));
        if (result.stderr) out(`\x1b[31m${normalizeOutput(result.stderr).replace(/\r\n$/, "")}\x1b[0m\r\n`);
        const note = exitNote(result.exitCode, result.timedOut);
        if (note) out(note);
      } catch (error) {
        if (!disposed) out(`\x1b[31m${error instanceof Error ? error.message : String(error)}\x1b[0m\r\n`);
      } finally {
        busy = false;
      }
      if (!disposed) out(prompt());
    };

    const submit = () => {
      const command = line.buffer.trim();
      out("\r\n");
      line = EMPTY_LINE;
      historyIndex = null;
      draft = "";
      if (!command) {
        out(prompt());
        return;
      }
      memory.history = pushHistory(memory.history, command);
      void runCommand(command);
    };

    const handleKey = (data: string) => {
      const key = parseKey(data);
      if (key.kind === "ctrl-c") {
        if (busy) {
          // The daemon has no cancel route, so a running command cannot be stopped from here.
          out("^C");
          if (!memory.cancelNoted) {
            out("  \x1b[2mcancel not supported\x1b[0m");
            memory.cancelNoted = true;
          }
          out("\r\n");
          return;
        }
        out("^C\r\n");
        line = EMPTY_LINE;
        out(prompt());
        return;
      }
      if (busy) return;
      switch (key.kind) {
        case "enter":
          submit();
          return;
        case "ctrl-l":
          term.clear();
          memory.log = "";
          redraw();
          return;
        case "backspace":
          line = deleteBefore(line);
          break;
        case "delete":
          line = deleteAfter(line);
          break;
        case "left":
          line = moveCursor(line, -1);
          break;
        case "right":
          line = moveCursor(line, 1);
          break;
        case "home":
          line = cursorHome(line);
          break;
        case "end":
          line = cursorEnd(line);
          break;
        case "ctrl-u":
          line = killBefore(line);
          break;
        case "up": {
          const next = historyUp(memory.history, historyIndex);
          if (next === null) return;
          if (historyIndex === null) draft = line.buffer;
          historyIndex = next;
          line = cursorEnd({ buffer: memory.history[next], cursor: 0 });
          break;
        }
        case "down": {
          if (historyIndex === null) return;
          const next = historyDown(memory.history, historyIndex);
          historyIndex = next;
          line = cursorEnd({ buffer: next === null ? draft : memory.history[next], cursor: 0 });
          break;
        }
        case "text":
          line = insertText(line, key.text);
          break;
        default:
          return;
      }
      redraw();
    };

    const subscription = term.onData(handleKey);
    // Ctrl+C copies when text is selected; otherwise it is the cancel key above.
    term.attachCustomKeyEventHandler((event) => {
      const copy = event.type === "keydown" && (event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "c" && term.hasSelection();
      if (copy) {
        void navigator.clipboard?.writeText(term.getSelection());
        return false;
      }
      return true;
    });

    const observer = typeof ResizeObserver === "undefined" ? null : new ResizeObserver(() => fit.fit());
    observer?.observe(host);

    return () => {
      disposed = true;
      observer?.disconnect();
      subscription.dispose();
      term.dispose();
    };
  }, [workspaceId]);

  return <div className="fa-terminal-host" ref={hostRef} role="group" aria-label={`Terminal for ${workspaceName}`} />;
}
