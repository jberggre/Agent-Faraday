// A small local model sometimes says what it is about to do and then stops. That gets one nudge. A full answer that
// merely uses the same words must not get one, and must never be lost to the reply that follows.

const PROMISE =
  /\b(I['’]ll|I will|I['’]m going to|I am going to|Let me|Next,? I(?:['’]ll| will)?)\s+(?:(?:now|first|then|next|also|just|quickly|go ahead and)\s+)*(add|apply|begin|build|change|check|create|delete|draft|edit|examine|execute|explore|fetch|find|fix|generate|implement|inspect|install|list|look(?! forward)|make|modify|move|open|prepare|proceed|read|remove|rename|review|run|save|search|set|start|test|update|use|verify|write)\b/i;

/** True when the reply announces a step, near its start or its end, where a stop short of doing it shows. */
export function promisesStep(text: string): boolean {
  return PROMISE.test(text.length > 600 ? `${text.slice(0, 200)}\n…\n${text.slice(-300)}` : text);
}

/** Long enough to be an answer in itself, and not only an announcement. */
const ANSWER_LENGTH = 300;

/** The answer to keep: the one given before the nudge, unless the later one really takes its place. */
export function keepAnswer(earlier: string, later: string): string {
  if (!later) return earlier;
  return earlier.length >= ANSWER_LENGTH && later.length < earlier.length ? earlier : later;
}

export interface ToolRun {
  name: string;
  ok: boolean;
  output: string;
}

const CHECKS = new Set(["run_check", "run_command"]);
/** Tools that change nothing. */
const LOOKS_ONLY = /^(fs_list|fs_read|fs_read_range|fs_outline|fs_search|memory_search|update_plan|web_|git_)/;

/**
 * The answer after a nudge. `asked` says which nudge: "step" for a promise with no tool call, "check" for changes no
 * check had run after. `ran` holds the tools that ran since.
 */
export function afterNudge(asked: "step" | "check", earlier: string, later: string, ran: ToolRun[]): string {
  const check = ran.filter((run) => CHECKS.has(run.name)).at(-1);
  if (check) {
    // What the check said has to reach the person, and so does an answer that was already given in full.
    const both = earlier.length >= ANSWER_LENGTH && later.length < earlier.length;
    const answer = both ? [earlier, later].filter(Boolean).join("\n\n") : later || earlier;
    if (check.ok) return answer;
    return `${answer}\n\nThe check did not pass:\n${check.output.split("\n").slice(0, 6).join("\n")}`;
  }
  if (ran.some((run) => run.ok && !LOOKS_ONLY.test(run.name))) return later || earlier;
  // Nothing happened. An answer stands as it was given. A bare promise does not count as one.
  if (asked === "check") return earlier || later;
  return keepAnswer(earlier, later);
}
