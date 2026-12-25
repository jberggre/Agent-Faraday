import type { FaradayEvent } from "@faraday/protocol";

const TOOL_WORDS: Record<string, string> = {
  run_command: "Running a command", run_check: "Running a check", fs_write: "Writing a file", fs_patch: "Changing a file", fs_edit_lines: "Changing a file",
  web_fetch: "Reading a web page", web_search: "Searching the web", subagent: "A helper agent is looking into it", delegate: "An outside helper is working", ask_owner: "Waiting for your answer",
};

/** What a running task is doing right now, with the seconds since it began. `now` is in seconds. */
export function activityText(events: readonly FaradayEvent[], runId: string, now: number): string {
  const mine = events.filter((event) => event.runId === runId);
  const last = mine.at(-1);
  if (!last) return "Starting…";
  const seconds = Math.max(0, Math.floor(now - last.at));
  if (last.type === "assistant.delta") return "Writing…";
  if (last.type === "tool.started") return `${TOOL_WORDS[String(last.data.name)] ?? "Using a tool"} · ${seconds} s`;
  if (last.type === "note" && last.data.reason === "gpu-turn") return `${String(last.data.text ?? "Waiting for the graphics card")} · ${seconds} s`;
  if (last.type === "note" && last.data.kind === "model") {
    const expected = Number(last.data.seconds ?? 0);
    const tokens = Number(last.data.tokens ?? 0).toLocaleString("en-US");
    if (last.data.notes === true && seconds > expected) return `Writing down what it learned so far · ${seconds} s`;
    if (expected >= 5 && seconds <= expected) return `Reading what it needs (${tokens} tokens) · ${seconds} of about ${expected} s`;
    // The engine sends nothing while the model writes a tool call, so past the reading time this is a fair guess.
    if (last.data.seconds !== undefined) return `Working out and writing the next step · ${seconds} s`;
    return `Reading ${tokens} tokens and working out the next step · ${seconds} s`;
  }
  return `Faraday is working · ${seconds} s`;
}
