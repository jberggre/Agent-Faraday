// Sends the first message of a landing-page chat. The session is created first, so when the post fails the
// session created here is discarded. The discard only succeeds on the daemon for a session with no messages.
// Pure, no React, so tests can import it.

export type FirstSendResult = { ok: true; id: string } | { ok: false; error: string };

export interface FirstSendDeps {
  create: () => Promise<{ id: string }>;
  post: (sessionId: string) => Promise<unknown>;
  discard: (sessionId: string) => Promise<unknown>;
}

function messageOf(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

export async function sendFirstMessage(deps: FirstSendDeps): Promise<FirstSendResult> {
  let id: string;
  try {
    id = (await deps.create()).id;
  } catch (error) {
    return { ok: false, error: messageOf(error) };
  }
  try {
    await deps.post(id);
    return { ok: true, id };
  } catch (error) {
    try {
      await deps.discard(id);
    } catch {
      // The daemon kept the session (it had activity) or was unreachable. The send error is still the one to show.
    }
    return { ok: false, error: messageOf(error) };
  }
}
