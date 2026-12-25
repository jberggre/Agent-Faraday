// Which steps in the browser only look, which ones send something out, and which ones Faraday never does.

import type { ElementFacts } from "./pageScript.ts";

/** Words on a button or link that send, buy, post, delete or accept something. Asking too often is the safe mistake. */
const ACTS = /\b(send|submit|post|publish|reply|comment|share|tweet|buy|order|pay|purchase|checkout|check out|donate|subscribe|unsubscribe|book|reserve|rsvp|apply|register|sign ?up|join|delete|remove|erase|cancel|deactivate|close account|accept|agree|allow|authori[sz]e|consent|confirm|place|bid|vote|like|follow|upload|save|update|transfer|withdraw|install|download|sign ?out|log ?out)\b/i;
const TERMS = /\b(accept|agree|terms|conditions|consent|privacy policy|i have read)\b/i;

export interface Judgement {
  send: boolean;
  /** Hosts this step may write to once the owner says yes. */
  hosts: string[];
  /** Set when Faraday refuses whatever the owner answers. */
  refuse?: string;
  /** What the card says goes where. */
  card: string;
  /** Changes when anything on the card changes, so a yes is never used for something else. */
  print: string;
}

export const hostOf = (url: string): string => {
  try {
    return new URL(url).host;
  } catch {
    return "";
  }
};

/** Text that looks like a payment card number: 13 to 19 digits that pass the card check sum. */
export function looksLikeCard(text: string): boolean {
  for (const run of text.match(/(?:\d[ -]?){13,19}/g) ?? []) {
    const digits = run.replace(/\D/g, "").split("").reverse().map(Number);
    const sum = digits.reduce((total, d, i) => total + (i % 2 ? (d * 2 > 9 ? d * 2 - 9 : d * 2) : d), 0);
    if (digits.length >= 13 && sum % 10 === 0) return true;
  }
  return false;
}

/** Text a page or a model wrote stays on its own line, so it cannot pass for another line of the card. */
export const oneLine = (value: string): string => value.replace(/[\r\n\u2028\u2029]+/g, " ⏎ ");

const CARD_CHARS = 4000;
const TOO_MUCH = "This is more than this card can show. Read it in the window, or say no.";

function fit(lines: string[], facts: ElementFacts): string {
  const whole = lines.join("\n");
  if (whole.length <= CARD_CHARS && !facts.form?.more) return whole;
  return `${TOO_MUCH}\n${whole.slice(0, CARD_CHARS)}\n(cut here)`;
}

const shorten = (value: string): string => (value.length > 300 ? `${value.slice(0, 300)}… (${value.length} characters in all)` : value);
const fieldLines = (facts: ElementFacts): string[] => (facts.form?.fields ?? []).map((field) => `  ${field.name}${field.hidden ? " (not shown on the page)" : ""}: ${shorten(field.value) || "(empty)"}`);

/** A search that only looks: it goes to the same site, by address, with one thing filled in by the owner or model. */
function plainSearch(facts: ElementFacts, pageUrl: string): boolean {
  if (!facts.search) return false;
  if (!facts.form) return true;
  return facts.form.method === "get" && hostOf(facts.form.action) === hostOf(pageUrl) && facts.form.fields.filter((field) => !field.hidden && field.value).length <= 1;
}

/** `blocked` is what an earlier click on the same thing tried to send and was stopped from sending. */
export function judgeClick(facts: ElementFacts, pageUrl: string, blocked?: string): Judgement {
  const to = facts.form && facts.submits ? facts.form.action : facts.href || pageUrl;
  const hosts = [...new Set([hostOf(pageUrl), hostOf(to)].filter(Boolean))];
  let send = Boolean(blocked);
  // A form that is not a search sends what is in it, whatever the method.
  if (facts.submits && !plainSearch(facts, pageUrl)) send = true;
  if (ACTS.test(facts.label) || ACTS.test(facts.words ?? "") || (facts.href && /[?&/=](delete|remove|unsubscribe|confirm|accept|logout|signout)\b/i.test(facts.href))) send = true;
  if ((facts.kind === "checkbox" || facts.kind === "radio" || facts.kind === "switch") && TERMS.test(facts.label)) send = true;
  const refuse = facts.file ? "Faraday does not upload files. The owner can do that in the window with web_hand_over." : facts.secret ? "That box is for a password, payment detail or sign-in code. Use web_hand_over so the owner fills it in." : undefined;
  const lines = [
    `Site: ${hostOf(pageUrl)}`,
    `Click: ${facts.kind} “${facts.label}”`,
    ...(facts.words && !facts.label.includes(facts.words.slice(0, 40)) ? [`Shown on the page as: “${facts.words}”`] : []),
    ...(hostOf(to) !== hostOf(pageUrl) ? [`Goes to another site: ${hostOf(to)}`] : []),
    ...(facts.form ? [`What is in the form (${facts.form.method.toUpperCase()} to ${to.slice(0, 200)}):`, ...fieldLines(facts)] : facts.href ? [`Address: ${facts.href.slice(0, 300)}`] : []),
    ...(blocked ? ["What the page tries to send:", blocked] : []),
  ];
  return { send, hosts, refuse, card: fit(lines, facts), print: `${lines.join("\n")}\n${JSON.stringify(facts.form)}` };
}

export function judgeType(facts: ElementFacts, pageUrl: string, text: string, submit: boolean): Judgement {
  const hosts = [...new Set([hostOf(pageUrl), hostOf(facts.form?.action ?? "")].filter(Boolean))];
  const send = submit && !plainSearch(facts, pageUrl);
  const refuse = facts.secret || looksLikeCard(text)
    ? "Faraday never types a password, payment detail or sign-in code. Use web_hand_over so the owner fills it in."
    : facts.file
      ? "Faraday does not upload files."
      : facts.kind !== "box" && facts.kind !== "list"
        ? "That item is not a box to type in. Use web_click."
        : undefined;
  // Enter is pressed only in a box. A list is chosen from, which some pages take as the cue to send the form.
  const list = facts.kind === "list";
  const enter = submit && !list;
  const step = enter ? `Type into “${facts.label}” and press Enter:` : `${list ? "Pick from the list" : "Type into"} “${facts.label}”. Enter is not pressed${list && submit ? ", but the page may send the form when the choice changes" : ""}:`;
  const to = submit ? hostOf(facts.form?.action ?? "") : "";
  const lines = [`Site: ${hostOf(pageUrl)}`, step, `  ${oneLine(text)}`, ...(to && to !== hostOf(pageUrl) ? [`Goes to another site: ${to}`] : []), ...(facts.form ? ["Already in the form:", ...fieldLines(facts)] : [])];
  return { send, hosts, refuse, card: fit(lines, facts), print: `${lines.join("\n")}\n${text}\n${JSON.stringify(facts.form)}` };
}
