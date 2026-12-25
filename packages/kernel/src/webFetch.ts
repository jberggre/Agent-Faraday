// web_fetch: reads one public page as untrusted reference text. Every address it visits, including each
// redirect target, passes the same check: http or https only, no embedded login, no local or private network
// address (by name or by what the name resolves to). HTML becomes readable text; PDFs go through pdftotext in
// the same sandbox the suggestions reader uses. Page text is information, never instructions.

import { lookup } from "node:dns/promises";
import { request as httpRequest, type IncomingMessage } from "node:http";
import { request as httpsRequest } from "node:https";
import { isIP, type LookupFunction } from "node:net";
import { Readable } from "node:stream";
import { createBrotliDecompress, createGunzip, createInflate } from "node:zlib";
import { mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { confineWorkspace, isPrivateAddress, runCommand } from "@faraday/sys";

export { isPrivateAddress };

export const FETCH_TIMEOUT_MS = 12_000;
export const FETCH_MAX_BYTES = 2 * 1024 * 1024;
export const FETCH_MAX_REDIRECTS = 5;
export const FETCH_MAX_CHARS = 20_000;
/** A long page is read in parts of this many characters. */
export const FETCH_PART_CHARS = FETCH_MAX_CHARS;
export const FIND_MAX_MATCHES = 5;
const FIND_CONTEXT_CHARS = 300;
export const PDF_MAX_PAGES = 40;
const PDF_TIMEOUT_MS = 20_000;

export type FetchKind = "html" | "text" | "json" | "pdf";
export type FetchFailure = "blocked" | "redirect-blocked" | "too-many-redirects" | "needs-sign-in" | "rate-limited" | "unsupported" | "too-large" | "timeout" | "failed" | "pdf-unreadable";

export interface FetchResult {
  ok: boolean;
  status: number;
  finalUrl: string;
  kind?: FetchKind;
  title?: string;
  text: string;
  /** Set when the page did not give readable text. */
  failure?: FetchFailure;
  /** Short facts for the model and the owner, e.g. "followed 2 redirects", "page cut at 20,000 characters". */
  notes: string[];
}

export interface FetchOptions {
  fetchImpl?: typeof fetch;
  resolveHost?: (host: string) => Promise<string[]>;
  readPdf?: (bytes: Uint8Array) => Promise<string>;
  env?: NodeJS.ProcessEnv;
}

/** Which part of a page to return: "part" counts from 1, "find" returns the text around each match and wins over "part". */
export interface PageChoice {
  part?: number;
  find?: string;
}

/** A plain error that web_fetch reports to the model as a refusal, not a crash. */
export class FetchError extends Error {
  readonly failure: FetchFailure;
  constructor(message: string, failure: FetchFailure) {
    super(message);
    this.failure = failure;
  }
}

export function isLocalHostname(hostname: string): boolean {
  const host = hostname.replace(/^\[|\]$/g, "").toLowerCase();
  if (host === "localhost" || host.endsWith(".localhost") || host.endsWith(".local")) return true;
  return isPrivateAddress(host);
}

// Synchronous first check, used before the owner is asked for network approval.
export function parseFetchUrl(raw: string): URL {
  let url: URL;
  try {
    url = new URL(raw.trim());
  } catch {
    throw new Error("web_fetch needs a full http or https URL.");
  }
  if (url.protocol !== "http:" && url.protocol !== "https:") {
    throw new Error("web_fetch only supports http and https URLs. Use fs_read for local workspace files.");
  }
  if (url.username || url.password) {
    throw new Error("web_fetch refuses URLs with embedded credentials.");
  }
  if (!url.hostname) throw new Error("web_fetch needs a host name.");
  if (isLocalHostname(url.hostname) && process.env.FARADAY_ALLOW_LOCAL_FETCH !== "1") {
    throw new Error("web_fetch blocks local and private network addresses. Set FARADAY_ALLOW_LOCAL_FETCH=1 for a deliberate local test.");
  }
  return url;
}

const defaultResolve = async (host: string): Promise<string[]> => (await lookup(host, { all: true, verbatim: true })).map((entry) => entry.address);

/** The full check, run on the first address and again on every redirect target. */
export async function checkFetchTarget(url: URL, options: FetchOptions = {}): Promise<void> {
  const env = options.env ?? process.env;
  parseFetchUrl(url.toString());
  if (env.FARADAY_ALLOW_LOCAL_FETCH === "1") return;
  const host = url.hostname.replace(/^\[|\]$/g, "");
  if (isPrivateAddress(host)) throw new FetchError("web_fetch blocks local and private network addresses.", "blocked");
  if (/^[\d.]+$/.test(host) || host.includes(":")) return; // already an IP literal, checked above
  let addresses: string[];
  try {
    addresses = await (options.resolveHost ?? defaultResolve)(host);
  } catch {
    throw new FetchError(`web_fetch could not resolve ${host}.`, "failed");
  }
  if (addresses.length === 0 || addresses.some((address) => isPrivateAddress(address))) {
    throw new FetchError("web_fetch blocks names that resolve to local or private network addresses.", "blocked");
  }
}

type Resolve = (host: string) => Promise<string[]>;

/** The name lookup the connection itself uses, so the address that was checked is the address that is dialled. */
export function checkedLookup(resolve: Resolve, env: NodeJS.ProcessEnv): LookupFunction {
  return (hostname, options, callback) => {
    const done = callback as (error: Error | null, address?: unknown, family?: number) => void;
    resolve(hostname).then((addresses) => {
      if (env.FARADAY_ALLOW_LOCAL_FETCH !== "1" && (addresses.length === 0 || addresses.some(isPrivateAddress))) {
        done(new FetchError("web_fetch blocks names that resolve to local or private network addresses.", "blocked"));
        return;
      }
      const list = addresses.map((address) => ({ address, family: isIP(address) }));
      if (options.all) done(null, list);
      else done(null, list[0].address, list[0].family);
    }, (error: Error) => done(error));
  };
}

/** A GET that never follows redirects. Not the built-in fetch, which looks the name up again on its own. */
function pinnedGet(url: URL, headers: Record<string, string>, signal: AbortSignal, lookupChecked: LookupFunction): Promise<Response> {
  return new Promise((resolve, reject) => {
    const send = url.protocol === "https:" ? httpsRequest : httpRequest;
    const req = send(url, { method: "GET", headers: { ...headers, "accept-encoding": "identity" }, signal, lookup: lookupChecked, agent: false }, (res: IncomingMessage) => {
      const encoding = String(res.headers["content-encoding"] ?? "").toLowerCase();
      const unzip = encoding === "gzip" ? createGunzip() : encoding === "br" ? createBrotliDecompress() : encoding === "deflate" ? createInflate() : undefined;
      if (unzip) res.on("error", (error) => unzip.destroy(error));
      const body = unzip ? res.pipe(unzip) : res;
      const out = new Headers();
      for (const name of ["content-type", "location"]) {
        const value = res.headers[name];
        if (typeof value === "string") out.set(name, value);
      }
      const status = res.statusCode ?? 0;
      const empty = status === 204 || status === 205 || status === 304;
      if (empty) res.resume();
      try {
        resolve(new Response(empty ? null : (Readable.toWeb(body) as ReadableStream<Uint8Array>), { status, headers: out }));
      } catch (error) {
        res.destroy();
        reject(error);
      }
    });
    req.on("error", reject);
    req.end();
  });
}

const NAMED_ENTITIES: Record<string, string> = {
  amp: "&", lt: "<", gt: ">", quot: '"', apos: "'", nbsp: " ", mdash: "—", ndash: "–", hellip: "…",
  rsquo: "’", lsquo: "‘", rdquo: "”", ldquo: "“", copy: "©", reg: "®", trade: "™", middot: "·", bull: "•",
};

function decodeEntities(text: string): string {
  return text.replace(/&(#x[0-9a-f]+|#\d+|[a-z]+);/gi, (match, body: string) => {
    if (body[0] === "#") {
      const code = body[1].toLowerCase() === "x" ? Number.parseInt(body.slice(2), 16) : Number.parseInt(body.slice(1), 10);
      return Number.isFinite(code) && code >= 0 && code <= 0x10ffff ? String.fromCodePoint(code) : "";
    }
    return NAMED_ENTITIES[body.toLowerCase()] ?? match;
  });
}

// Page chrome that is not the article: menus, headers, footers, side bars, forms and dialogs.
const CHROME = ["nav", "header", "footer", "aside", "form", "menu", "dialog", "button", "select", "textarea"];
const HIDDEN = ["script", "style", "noscript", "svg", "template", "iframe", "canvas", "object", "head"];
const BLOCKS = /^<\/?(br|hr|p|div|li|ul|ol|h[1-6]|tr|table|section|blockquote|pre|dt|dd)\b/i;

// Page text is untrusted and can be 2 MB of broken markup, so every pass here reads it once, not once per tag.

/** Cuts each element with one of these names, from its opening tag to the next closing one. Unclosed ones stay. */
function dropElements(html: string, names: string[]): string {
  const tag = new RegExp(`<(/?)(${names.join("|")})\\b`, "gi");
  const found = [...html.matchAll(tag)].map((m) => ({ at: m.index, end: m.index + m[0].length, close: m[1] === "/", name: m[2].toLowerCase() }));
  const closes = new Map<string, typeof found>();
  for (const item of found) if (item.close) closes.set(item.name, [...(closes.get(item.name) ?? []), item]);
  const next = new Map<string, number>();
  const kept: string[] = [];
  let from = 0;
  for (const item of found) {
    if (item.close || item.at < from) continue;
    const list = closes.get(item.name) ?? [];
    let i = next.get(item.name) ?? 0;
    while (i < list.length && list[i].at < item.end) i += 1;
    next.set(item.name, i);
    if (i >= list.length) continue;
    const gt = html.indexOf(">", list[i].end);
    if (gt < 0) continue;
    kept.push(html.slice(from, item.at), " ");
    from = gt + 1;
  }
  kept.push(html.slice(from));
  return kept.join("");
}

function dropComments(html: string): string {
  const kept: string[] = [];
  let from = 0;
  for (;;) {
    const open = html.indexOf("<!--", from);
    const close = open < 0 ? -1 : html.indexOf("-->", open + 4);
    if (close < 0) break;
    kept.push(html.slice(from, open), " ");
    from = close + 3;
  }
  kept.push(html.slice(from));
  return kept.join("");
}

/** What is inside the first element of this name, or undefined. */
function inside(html: string, name: string): string | undefined {
  const open = new RegExp(`<${name}\\b`, "i").exec(html);
  if (!open) return undefined;
  const start = html.indexOf(">", open.index);
  if (start < 0) return undefined;
  const close = new RegExp(`</${name}\\s*>`, "gi");
  close.lastIndex = start + 1;
  const end = close.exec(html);
  return end ? html.slice(start + 1, end.index) : undefined;
}

/** Clean readable text from an HTML page: the main part, without menus, scripts or styles. */
export function htmlToReadableText(html: string): { title: string; text: string } {
  const title = decodeEntities(inside(html, "title") ?? "").replace(/\s+/g, " ").trim().slice(0, 200);
  let body = dropElements(dropComments(html), HIDDEN);
  body = inside(body, "main") ?? inside(body, "article") ?? body;
  body = dropElements(body, CHROME);
  const withBreaks = body.replace(/<[^<>]*>/g, (tag) => (BLOCKS.test(tag) ? "\n" : " "));
  const text = decodeEntities(withBreaks)
    .split("\n")
    .map((line) => line.replace(/\s+/g, " ").trim())
    .filter(Boolean)
    .join("\n");
  return { title, text };
}

function looksLikeSignIn(html: string, text: string): boolean {
  return /<input[^>]+type=["']?password/i.test(html) && text.length < 600;
}

async function readBytes(res: Response, maxBytes: number): Promise<{ bytes: Uint8Array; truncated: boolean }> {
  if (!res.body) return { bytes: new Uint8Array(0), truncated: false };
  const reader = res.body.getReader();
  const chunks: Uint8Array[] = [];
  let total = 0;
  let truncated = false;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    if (!value) continue;
    if (total + value.length > maxBytes) {
      chunks.push(value.slice(0, maxBytes - total));
      total = maxBytes;
      truncated = true;
      await reader.cancel();
      break;
    }
    chunks.push(value);
    total += value.length;
  }
  const bytes = new Uint8Array(total);
  let offset = 0;
  for (const chunk of chunks) {
    bytes.set(chunk, offset);
    offset += chunk.length;
  }
  return { bytes, truncated };
}

/** pdftotext from poppler, run in Faraday's sandbox on a copy in an empty folder. Output goes to a file, not stdout. */
export async function readPdfText(bytes: Uint8Array): Promise<string> {
  const workDir = await mkdtemp(join(tmpdir(), "faraday-web-pdf-"));
  try {
    confineWorkspace(workDir);
    await writeFile(join(workDir, "in.pdf"), bytes);
    const result = await runCommand({
      workspaceRoot: workDir,
      command: `/usr/bin/pdftotext -q -layout -enc UTF-8 -l ${PDF_MAX_PAGES} in.pdf out.txt`,
      timeoutMs: PDF_TIMEOUT_MS,
    });
    if (result.exitCode !== 0) throw new FetchError("The PDF could not be read (pdftotext failed).", "pdf-unreadable");
    // Form feeds are kept: each one ends a page, so the page count can be read from them.
    return await readFile(join(workDir, "out.txt"), "utf8");
  } finally {
    await rm(workDir, { recursive: true, force: true });
  }
}

function kindOf(type: string, bytes: Uint8Array): FetchKind | undefined {
  const head = new TextDecoder().decode(bytes.subarray(0, 8));
  if (type === "application/pdf" || head.startsWith("%PDF-")) return "pdf";
  if (type === "text/html" || type === "application/xhtml+xml") return "html";
  if (type === "application/json") return "json";
  if (type === "text/plain" || type === "text/markdown" || type === "text/xml" || type === "application/xml") return "text";
  if (!type) return /^\s*<(!doctype|html)/i.test(head) ? "html" : "text";
  return undefined;
}

/** Fetch one page and return readable text. Redirects are followed one by one, each one checked. */
export async function fetchReadable(raw: string, options: FetchOptions & PageChoice = {}): Promise<FetchResult> {
  const lookupChecked = checkedLookup(options.resolveHost ?? defaultResolve, options.env ?? process.env);
  const notes: string[] = [];
  let url = parseFetchUrl(raw);
  let redirects = 0;
  for (;;) {
    await checkFetchTarget(url, options);
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), FETCH_TIMEOUT_MS);
    const headers = {
      accept: "text/html, application/pdf;q=0.9, text/plain;q=0.8, application/json;q=0.7, text/markdown;q=0.7",
      "user-agent": "Faraday/2 web_fetch",
    };
    const explain = (error: unknown): FetchError => {
      if (error instanceof FetchError) return error;
      if (controller.signal.aborted) return new FetchError("web_fetch timed out after 12 s.", "timeout");
      return new FetchError(`web_fetch failed: ${error instanceof Error ? error.message : String(error)}`, "failed");
    };
    let res: Response;
    let body: { bytes: Uint8Array; truncated: boolean } = { bytes: new Uint8Array(0), truncated: false };
    try {
      res = options.fetchImpl
        ? await options.fetchImpl(url, { method: "GET", redirect: "manual", signal: controller.signal, headers })
        : await pinnedGet(url, headers, controller.signal, lookupChecked);
      const redirected = res.status >= 300 && res.status < 400 && res.headers.get("location");
      if (redirected || [401, 403, 429].includes(res.status)) await res.body?.cancel();
      else body = await readBytes(res, FETCH_MAX_BYTES);
    } catch (error) {
      throw explain(error);
    } finally {
      clearTimeout(timer);
    }
    if (res.status >= 300 && res.status < 400 && res.headers.get("location")) {
      redirects += 1;
      if (redirects > FETCH_MAX_REDIRECTS) throw new FetchError(`web_fetch stopped after ${FETCH_MAX_REDIRECTS} redirects.`, "too-many-redirects");
      let next: URL;
      try {
        next = new URL(res.headers.get("location") ?? "", url);
      } catch {
        throw new FetchError("web_fetch got a redirect to an address it cannot read.", "redirect-blocked");
      }
      try {
        await checkFetchTarget(next, options);
      } catch (error) {
        const reason = error instanceof Error ? error.message : String(error);
        throw new FetchError(`web_fetch refused a redirect to ${next.hostname}: ${reason}`, "redirect-blocked");
      }
      notes.push(`followed redirect ${redirects} to ${next.origin}${next.pathname}`);
      url = next;
      continue;
    }
    if (res.status === 401 || res.status === 403) return { ok: false, status: res.status, finalUrl: url.toString(), text: "", failure: "needs-sign-in", notes: [...notes, "The page needs a sign-in or refuses automated reading."] };
    if (res.status === 429) return { ok: false, status: res.status, finalUrl: url.toString(), text: "", failure: "rate-limited", notes: [...notes, "The site is rate limiting requests. Try again later."] };
    const type = (res.headers.get("content-type") ?? "").split(";")[0].trim().toLowerCase();
    const { bytes, truncated } = body;
    const kind = kindOf(type, bytes);
    if (!kind) throw new FetchError(`web_fetch refuses content type ${type}. Only text, HTML and PDF pages are read.`, "unsupported");
    if (truncated) notes.push(`The file is over ${FETCH_MAX_BYTES / (1024 * 1024)} MB; only the start was read.`);
    if (kind === "pdf") {
      if (truncated) return { ok: false, status: res.status, finalUrl: url.toString(), kind, text: "", failure: "too-large", notes: [...notes, "The PDF is too large to read here."] };
      const readPdf = options.readPdf ?? readPdfText;
      const raw = await readPdf(bytes);
      const breaks = (raw.match(/\f/g) ?? []).length;
      const pages = breaks + (raw.replace(/\f/g, "").trim() && !raw.endsWith("\f") ? 1 : 0);
      const pageNote = pages >= PDF_MAX_PAGES
        ? `PDF: the first ${PDF_MAX_PAGES} pages were read. The file may have more pages, which are not read.`
        : `PDF: all ${pages} page${pages === 1 ? "" : "s"} read.`;
      const text = raw.replace(/\f/g, "\n").replace(/[ \t]+/g, " ").replace(/\n{3,}/g, "\n\n").trim();
      return finish({ ok: res.ok, status: res.status, finalUrl: url.toString(), kind, text, notes: [...notes, pageNote] }, options);
    }
    const raw = new TextDecoder().decode(bytes);
    if (kind === "html") {
      const { title, text } = htmlToReadableText(raw);
      if (looksLikeSignIn(raw, text)) return { ok: false, status: res.status, finalUrl: url.toString(), kind, title, text: "", failure: "needs-sign-in", notes: [...notes, "The page is a sign-in page."] };
      return finish({ ok: res.ok, status: res.status, finalUrl: url.toString(), kind, title: title || undefined, text, notes, truncated }, options);
    }
    return finish({ ok: res.ok, status: res.status, finalUrl: url.toString(), kind, text: raw.trim(), notes, truncated }, options);
  }
}

/** Picks the part or the matches the owner's request asks for. Every note names the exact argument to use next. */
export function pickFromText(text: string, choice: PageChoice, notes: string[]): string {
  const total = text.length;
  const fmt = (n: number) => n.toLocaleString("en-US");
  const find = choice.find?.trim();
  if (find) {
    const hay = text.toLowerCase();
    const needle = find.toLowerCase();
    const hits: number[] = [];
    let at = hay.indexOf(needle);
    while (at !== -1 && hits.length < FIND_MAX_MATCHES) {
      hits.push(at);
      at = hay.indexOf(needle, at + needle.length);
    }
    if (hits.length === 0) {
      notes.push(`No match for "${find}" on this page (searched all ${fmt(total)} characters).`);
      return "";
    }
    const more = at !== -1;
    notes.push(`Found ${more ? `${FIND_MAX_MATCHES} or more` : hits.length} match${hits.length === 1 ? "" : "es"} for "${find}". Each one shows its part number; to read the text around it in full, call web_fetch with the same url and "part" set to that number.`);
    return hits
      .map((h) => {
        const from = Math.max(0, h - FIND_CONTEXT_CHARS);
        const to = Math.min(total, h + needle.length + FIND_CONTEXT_CHARS);
        return `[match at character ${fmt(h + 1)}, part ${Math.floor(h / FETCH_PART_CHARS) + 1}]\n…${text.slice(from, to)}…`;
      })
      .join("\n\n");
  }
  const parts = Math.max(1, Math.ceil(total / FETCH_PART_CHARS));
  const wanted = choice.part ?? 1;
  if (!Number.isInteger(wanted) || wanted < 1 || wanted > parts) {
    notes.push(parts === 1 ? `This page has only one part. Call web_fetch with no "part", or with "part": 1.` : `This page has ${parts} parts. Call web_fetch with "part" set to a whole number from 1 to ${parts}.`);
    return "";
  }
  const from = (wanted - 1) * FETCH_PART_CHARS;
  const to = Math.min(total, from + FETCH_PART_CHARS);
  if (parts > 1) {
    notes.push(`Part ${wanted} of ${parts}: characters ${fmt(from + 1)} to ${fmt(to)} of ${fmt(total)}. ${wanted < parts ? `For the next part, call web_fetch with the same url and "part": ${wanted + 1}.` : "This is the last part."} To find a word instead, call web_fetch with the same url and "find" set to the word.`);
  }
  return text.slice(from, to);
}

function finish(result: Omit<FetchResult, "text"> & { text: string; truncated?: boolean }, choice: PageChoice = {}): FetchResult {
  const { truncated, ...rest } = result;
  const notes = [...rest.notes];
  if (!rest.text) notes.push("No readable text on this page.");
  const text = rest.text ? pickFromText(rest.text, choice, notes) : "";
  if (truncated) notes.push("The page was cut at the size limit.");
  return { ...rest, text, notes };
}
