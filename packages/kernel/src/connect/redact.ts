// Vendor programs print sign-in addresses, one-time codes and sometimes tokens. None of that may be kept or shown,
// so everything a helper says goes through here before it is saved, logged or put on a page.

import { scrubSecrets } from "../secretScrub.ts";

const SIGN_IN_ADDRESS = /https?:\/\/[^\s"'<>\\]*(?:oauth|authorize|accounts\.google\.|[?&](?:code|token|state|client_id|client_i|key)\b|\/(?:login|signin|device)\b)[^\s"'<>\\]*/gi;
// The rest of an address a program broke over lines: whole lines of one piece that look like part of one.
const WRAPPED = String.raw`(?:\r?\n[ \t]*(?=[^\s]*[&=%]|[A-Za-z0-9_.~-]{16,}[ \t]*(?:\r?\n|$))[^\s"'<>\\]+(?=[ \t]*(?:\r?\n|$)))*`;
const ADDRESS_AND_REST = new RegExp(SIGN_IN_ADDRESS.source + WRAPPED, "gi");
const LABELLED_CODE = /(\b[Cc]ode\b[^\n]{0,40}?)\b[A-Z0-9]{4}-[A-Z0-9]{4}\b/g;
const TOKENS = [
  /\beyJ[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]{4,}(?:\.[A-Za-z0-9_-]+)?/g, // signed web tokens
  /\bya29\.[A-Za-z0-9_-]{8,}/g, // Google access
  /\b1\/\/0[A-Za-z0-9_-]{8,}/g, // Google refresh
  /\b4\/0A[A-Za-z0-9_-]{8,}/g, // Google one-time code
  /\bsk-ant-[A-Za-z0-9_-]{8,}/g,
  /\b[A-Za-z0-9_-]{24,}#[A-Za-z0-9_-]{16,}/g, // Claude's paste-back code
];

export function redactSignIn(text: string): string {
  let out = text.replace(ADDRESS_AND_REST, "[sign-in address removed]").replace(LABELLED_CODE, "$1[hidden]");
  for (const pattern of TOKENS) out = out.replace(pattern, "[hidden]");
  return scrubSecrets(out);
}
