// Puts a chat's attached files into one run's context: the new message's files, and those of earlier messages.

import { refsOf, renderAttachments } from "./attachments.ts";
import { historyFromEvents, type HistoryItem } from "./context.ts";
import type { ModelAdapter, ModelMessage } from "./models.ts";

export interface AttachedContext {
  history: HistoryItem[];
  /** The new message with its files in front. */
  around(prompt: string): string;
  images: ModelMessage["images"];
  /** What was read and left out, one line per file. */
  report: string[];
}

type Events = Parameters<typeof historyFromEvents>[0];

export async function attachedContext(dataDir: string, adapter: ModelAdapter, window: number, priorEvents: Events, runEvents: Events): Promise<AttachedContext> {
  const prior = historyFromEvents(priorEvents);
  const current = runEvents.filter((event) => event.type === "turn.started").flatMap((event) => refsOf(event.data));
  const carried = prior.filter((item) => item.data);
  const earlier = carried.map((item) => refsOf(item.data ?? {}));
  if (current.length === 0 && carried.length === 0) return { history: prior, around: (prompt) => prompt, images: undefined, report: [] };

  const pictures = [current, ...earlier].some((refs) => refs.some((ref) => ref.kind === "image"));
  const canSee = pictures && (await adapter.seesImages?.()) === true;
  const rendered = renderAttachments(dataDir, earlier, current, { window, canSee, model: adapter.model });
  const report = [...rendered.current.report];
  rendered.earlier.forEach((turn) => report.push(...turn.report.filter((line) => /: (removed|not shown|no room)/.test(line))));
  let at = 0;
  const history = prior.map(({ data, ...item }): HistoryItem => {
    if (!data) return item;
    const turn = rendered.earlier[at++];
    return { ...item, content: `${turn.text}\n\nThe owner's message: ${item.content}`, images: turn.images, pinned: true };
  });
  return {
    history,
    around: (prompt) => (rendered.current.text ? `${rendered.current.text}\n\nThe owner's message: ${prompt}` : prompt),
    images: rendered.current.images,
    report,
  };
}

/** Said when the chat grew so long that a message with a file is now only in the summary. */
export function summarizedAway(history: HistoryItem[], sent: ModelMessage[]): string[] {
  const gone = history.some((item) => item.pinned && !sent.some((message) => message.content === item.content));
  return gone ? ["This chat is long, so an earlier attached file is only partly summarized this time. Attach it again if it matters."] : [];
}
