// A model sometimes writes a tool call the engine cannot read. The engine answers with an error and nothing was
// carried out, so the same question can safely be asked again. It counts as a lost step, not as a broken model.

export const BAD_CALL_RETRIES = 2;

/** Ollama's wording, and llama.cpp's. */
const BAD_CALL_RE = /invalid arguments in call to tool|failed to parse tool call arguments|failed to produce valid JSON arguments/i;

export const isBadToolCall = (detail: string): boolean => BAD_CALL_RE.test(detail);

export const BAD_CALL_NOTE = "Your last tool request could not be read: its arguments were not valid JSON, so nothing was done. Send it again with valid JSON. Put quotes, backslashes and line breaks inside text values in escaped form.";

export const BAD_CALL_SHOWN = "The model wrote a tool request that could not be read. Asking it again.";

export const badCallFailure = (model: string): string =>
  `The model ${model} made a mistake in a tool request that it could not fix in three tries, so this task stopped. Nothing from those requests was carried out. Press Try again.`;
