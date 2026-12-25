// A run has a limited number of steps. The last one is kept for a report, so that the owner, and the next attempt, know
// what was done and what is left. A run only counts as done when the model says so and its last change was checked.

import type { EarlierStep } from "./runResume.ts";

/** How many steps before the end the model is told to wrap up, in runs long enough for that to help. */
export const WARN_STEPS = 6;
export const stepsLeftNote = (): string => `[Only ${WARN_STEPS} steps left, and the last is for your report. Finish and check the most important part now.]`;

/** `early` says why a run ends before its steps are used up. `check` is what Faraday's own last check showed. */
export const reportRequest = (limit: number, about: { early?: string; check?: string } = {}): string => [
  ...(about.check ? [`Faraday ran your tests once more after your last change:\n${about.check}\n`] : []),
  about.early
    ? `This run ends here: ${about.early} You cannot call tools any more. Report to the owner now.`
    : `This is your last step: the run may take ${limit} steps and all others are used. You cannot call tools any more. Report to the owner now.`,
  "The first line must be exactly FINISHED if everything that was asked is done and checked, or NOT FINISHED if anything is left.",
  ...(about.early ? ["Say plainly what you could not settle, what the task's own words say about it, and what you think is wrong."] : []),
  "Then, in plain words and from what really happened in this chat: what was done, what was not done or not checked, and what to do next. If the owner asked a question, answer it as far as you can.",
].join("\n");

/** One reply of a local model. It has no limit of its own, and one that rambles on writes until the window is full, which
 *  took 8 minutes. The longest useful reply seen was about 4,000 tokens. After a cut-off reply the next one gets all the room. */
export const REPLY_MAX_TOKENS = 8192;

const ERROR_START = "Step limit reached (";
export const stepLimitError = (limit: number): string => `${ERROR_START}${limit} step${limit === 1 ? "" : "s"}). The work is not finished; see the report. Send the same request again, or say continue, and Faraday picks up from there.`;
export const isStepLimitError = (error: string | undefined): boolean => Boolean(error?.startsWith(ERROR_START));

export interface StepReport {
  finished: boolean;
  text: string;
}

export function readReport(reply: string): StepReport | null {
  const text = reply.trim();
  const marker = /^[\s*#_`>]*(not[ -]finished|finished)\b[*_`]*[ \t]*[.:!-]?[*_`]*[ \t]*/i.exec(text);
  const rest = (marker ? text.slice(marker[0].length) : text).trim();
  if (!rest) return null;
  return { finished: marker?.[1].toLowerCase() === "finished", text: rest };
}

/** The report as the owner sees it. Without one from the model, the steps on record are listed instead. */
export function unfinishedReport(limit: number, report: StepReport | null, steps: EarlierStep[], unchecked: boolean, early?: string): string {
  const list = (title: string, outcome: EarlierStep["outcome"]): string[] => {
    const found = steps.filter((step) => step.outcome === outcome).slice(-15);
    return found.length > 0 ? [title, ...found.map((step) => `- ${step.name}: ${step.label}`)] : [];
  };
  const facts = [...list("Done:", "done"), ...list("Failed:", "failed")];
  return [
    early ? `Not finished: ${early}` : `Not finished: this run used all of its ${limit} step${limit === 1 ? "" : "s"}.`,
    ...(report ? [report.text] : ["The model gave no report, so this is the record of what it changed or ran.", ...(facts.length > 0 ? facts : ["It only looked at things and changed nothing."])]),
    ...(unchecked ? ["The last change to a file was not checked by a test or a command."] : []),
    "Send the same request again, or say continue, to go on from here.",
  ].join("\n\n").replace(/\n\n- /g, "\n- ");
}
