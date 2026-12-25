// The rules of the chat box's attached files that need no browser, so tests can import them.

export const MAX_FILES = 6;
export const MAX_UPLOAD = 20_000_000;

export function fileSize(bytes: number): string {
  if (bytes < 1000) return `${bytes} B`;
  if (bytes < 1_000_000) return `${Math.round(bytes / 1000)} KB`;
  return `${(bytes / 1_000_000).toFixed(1)} MB`;
}

/** Why a file is not uploaded at all, or null when the server may look at it. */
export function refusedHere(name: string, size: number, already: number): string | null {
  if (already >= MAX_FILES) return `A message can carry ${MAX_FILES} files at most, so ${name} was not added.`;
  if (size > MAX_UPLOAD) return `${name} is ${fileSize(size)}. The most Faraday takes is ${fileSize(MAX_UPLOAD)}.`;
  return null;
}

export interface SendState {
  ready: boolean;
  uploading: boolean;
  failed: boolean;
  hasImage: boolean;
}

export interface Answerer {
  model: string;
  seesImages: boolean;
  /** The chosen route is an online model, so a model on this computer answers instead. */
  instead: boolean;
}

/** What to tell the owner before they send, and whether sending is held back. */
export function beforeSending(state: SendState, answerer: Answerer | null): { blocked: boolean; lines: string[] } {
  const lines: string[] = [];
  let blocked = state.uploading || state.failed;
  if (state.failed) lines.push("Remove the file that could not be added, then send.");
  if (state.hasImage && !answerer) blocked = true;
  if (state.hasImage && answerer && !answerer.seesImages) {
    blocked = true;
    lines.push(`${answerer.model} can't see pictures. Choose a model that can, or remove the picture.`);
  }
  if (state.ready && answerer?.instead) lines.push(`Attached files stay on this computer: ${answerer.model} will answer, not the online model.`);
  return { blocked, lines };
}
