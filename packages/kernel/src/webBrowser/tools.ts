// The browser tools a model is given when the owner has switched the browser on.

import type { Action } from "@faraday/protocol";
import { markPersonal } from "../reachRun.ts";
import type { ToolContext, ToolDefinition, ToolResult } from "../tools.ts";
import { hostOf } from "./rules.ts";
import { previewOrigin, type WebBrowser } from "./session.ts";
import { readBrowserSettings } from "./settings.ts";

export const BROWSER_TOOL_NAMES = ["web_open", "web_click", "web_type", "web_read", "web_hand_over"] as const;

const LOCAL_ONLY = "The owner has signed in on this site, so its pages are only shown to models that run on this computer. Pick a local model.";

const text = (args: Record<string, unknown>, key: string): string => (typeof args[key] === "string" ? (args[key] as string) : "");
const num = (args: Record<string, unknown>, key: string): number => Math.max(0, Math.floor(Number(args[key]) || 0));

function address(raw: string): URL {
  let url: URL;
  try {
    url = new URL(raw.trim());
  } catch {
    throw new Error("web_open needs a full http or https address.");
  }
  if ((url.protocol !== "http:" && url.protocol !== "https:") || url.username || url.password) throw new Error("web_open takes a plain http or https address.");
  return url;
}

const action = (tool: string, kind: Action["kind"], summary: string, body: string, send = false): Action => ({
  kind,
  tool,
  summary,
  preview: { kind: "text", body },
  effects: send ? { onlyOnce: true } : {},
  dataClasses: [],
  reversible: !send,
  risk: send ? "high" : "low",
  ownerAct: send,
});

export function createBrowserTools(browser: WebBrowser, dataDir: string): ToolDefinition[] {
  /** Runs a step and keeps what a signed-in site shows on this computer. */
  const run = async (ctx: ToolContext, target: string, step: () => Promise<string>): Promise<ToolResult> => {
    if (!readBrowserSettings(dataDir).enabled) return { ok: false, output: "The browser is switched off." };
    if (ctx.privateMode) return { ok: false, output: "Private sessions never use the network." };
    const local = ctx.reach?.current().local ?? false;
    if (browser.isPersonal(target) && !local) return { ok: false, output: LOCAL_ONLY };
    let output: string;
    try {
      output = await step();
    } catch (error) {
      // An error can quote the page too.
      if (!browser.isPersonal(browser.currentUrl(ctx.sessionId))) throw error;
      ctx.reach?.personal.note();
      return { ok: false, output: markPersonal(error instanceof Error ? error.message : String(error)) };
    }
    const landed = browser.currentUrl(ctx.sessionId);
    if (!browser.isPersonal(landed) && !browser.isPersonal(target)) return { ok: true, output };
    if (!local) return { ok: false, output: LOCAL_ONLY };
    ctx.reach?.personal.note();
    return { ok: true, output: markPersonal(output) };
  };
  const object = (properties: Record<string, unknown>, required: string[] = []) => ({ type: "object", properties, required });

  return [
    {
      name: "web_open",
      description: "Open a page in Faraday's own browser and list what can be clicked. For sites that need clicks.",
      parameters: object({ url: { type: "string" } }, ["url"]),
      sideEffect: "network",
      action(args) {
        const url = address(text(args, "url"));
        const preview = previewOrigin(url);
        if (preview) return action("web_open", "external_send", `Open this project's preview at ${preview}`, `Let the browser open ${url.href}\nIt runs on this computer. Say yes only if it is your project's preview.`, true);
        return action("web_open", "network", `Open ${url.href.slice(0, 160)}`, `Address: ${url.href.slice(0, 600)}`);
      },
      run(args, ctx) {
        const url = address(text(args, "url"));
        return run(ctx, url.href, () => browser.open(ctx.sessionId, url, readBrowserSettings(dataDir).preview));
      },
    },
    {
      name: "web_click",
      description: "Click item number `ref` from the last list.",
      parameters: object({ ref: { type: "number" } }, ["ref"]),
      sideEffect: "network",
      action(args, ctx) {
        const ref = num(args, "ref");
        const judged = browser.judge(ctx.sessionId, ref);
        const summary = `${judged.send ? `Send to ${hostOf(judged.url)}: click` : "Click"} “${judged.facts.label}”`;
        if (judged.refuse) return action("web_click", "read", summary, judged.card);
        if (judged.send) {
          browser.propose(ctx.sessionId, ref, judged.print);
          return action("web_click", "external_send", summary, judged.card, true);
        }
        // Moving about one site is part of having opened it; going to another site is asked like opening it.
        const away = judged.facts.href && hostOf(judged.facts.href) !== hostOf(judged.url);
        return action("web_click", away ? "network" : "read", summary, judged.card);
      },
      approved(args, ctx) {
        browser.confirm(ctx.sessionId, num(args, "ref"));
      },
      run(args, ctx) {
        return run(ctx, browser.currentUrl(ctx.sessionId), () => browser.act(ctx.sessionId, num(args, "ref")));
      },
    },
    {
      name: "web_type",
      description: "Type `text` into box `ref`, or pick it from a list. submit=true presses Enter. Never for passwords or payments.",
      parameters: object({ ref: { type: "number" }, text: { type: "string" }, submit: { type: "boolean" } }, ["ref", "text"]),
      sideEffect: "network",
      action(args, ctx) {
        const ref = num(args, "ref");
        const judged = browser.judge(ctx.sessionId, ref, { text: text(args, "text"), submit: args.submit === true });
        const summary = `Type into “${judged.facts.label}” on ${hostOf(judged.url)}`;
        if (judged.refuse) return action("web_type", "read", summary, "Refused.");
        if (judged.send) {
          browser.propose(ctx.sessionId, ref, judged.print);
          return action("web_type", "external_send", summary, judged.card, true);
        }
        return action("web_type", "network", summary, judged.card);
      },
      approved(args, ctx) {
        browser.confirm(ctx.sessionId, num(args, "ref"));
      },
      run(args, ctx) {
        return run(ctx, browser.currentUrl(ctx.sessionId), () => browser.act(ctx.sessionId, num(args, "ref"), { text: text(args, "text"), submit: args.submit === true }));
      },
    },
    {
      name: "web_read",
      description: "Read the open page again. find='word' searches it; from=1500 shows more.",
      parameters: object({ find: { type: "string" }, from: { type: "number" } }),
      sideEffect: "network",
      action() {
        return action("web_read", "read", "Read the open page", "Read the open page");
      },
      run(args, ctx) {
        return run(ctx, browser.currentUrl(ctx.sessionId), () => browser.read(ctx.sessionId, text(args, "find") || undefined, num(args, "from")));
      },
    },
    {
      name: "web_hand_over",
      description: "Ask the owner to sign in, or enter a password or payment, in the browser window.",
      parameters: object({ reason: { type: "string" } }, ["reason"]),
      sideEffect: "network",
      action(args) {
        return action("web_hand_over", "external_send", "Take over the browser window", `Faraday asks you to take over its browser window.\nWhile you have it, the open site can send things, as in any browser.\n${text(args, "reason").slice(0, 400)}`, true);
      },
      run(args, ctx) {
        const reason = text(args, "reason").slice(0, 300);
        // The page is marked as the owner's own from here on, so an online model is turned away first.
        if (!(ctx.reach?.current().local ?? false)) return Promise.resolve({ ok: false, output: LOCAL_ONLY });
        return run(ctx, browser.currentUrl(ctx.sessionId), () => browser.handOver(ctx.sessionId, () => ctx.callbacks.askOwner(`Do this in Faraday's browser window, then choose Done: ${reason}`, ["Done"])));
      },
    },
  ];
}
