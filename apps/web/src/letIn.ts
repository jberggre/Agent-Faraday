// How this browser gets Faraday's key. The page does not carry it. The first time, a one-time code (from `faraday open`)
// is traded for it; after that the browser keeps it, so a bookmark is enough. Storage belongs to one address and port, so
// other programs' pages cannot read it.

const STORED = "faraday.key";

export interface Browser {
  location: { href: string; hostname: string; hash: string };
  storage: { getItem(key: string): string | null; setItem(key: string, value: string): void; removeItem(key: string): void };
  fetch(path: string, init?: RequestInit): Promise<Response>;
  forgetHash(): void;
  goTo(url: string): void;
}

let key = "";

export function currentKey(): string {
  return key;
}

function keep(value: string, browser: Browser): void {
  key = value;
  try {
    browser.storage.setItem(STORED, value);
  } catch {
    // Storage is off: this tab still works, and the next one asks again.
  }
}

function kept(browser: Browser): string {
  try {
    return browser.storage.getItem(STORED) ?? "";
  } catch {
    return "";
  }
}

async function works(value: string, browser: Browser): Promise<boolean> {
  return (await browser.fetch("/api/health", { headers: { authorization: `Bearer ${value}` } })).status !== 401;
}

async function trade(code: string, browser: Browser): Promise<boolean> {
  const res = await browser.fetch("/api/enter", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ code }) });
  if (!res.ok) return false;
  const answer = (await res.json()) as { key?: unknown };
  if (typeof answer.key !== "string") return false;
  keep(answer.key, browser);
  return true;
}

// What was typed or pasted on the locked page: a link, a code, or a paired device's key.
export async function enterWith(typed: string, browser: Browser): Promise<boolean> {
  const value = typed.trim().split("#enter=").pop() ?? "";
  if (!/^[A-Za-z0-9_.-]+$/.test(value)) return false;
  if (await trade(value, browser)) return true;
  if (!(await works(value, browser))) return false;
  keep(value, browser);
  return true;
}

export async function letIn(browser: Browser): Promise<"in" | "locked" | "moved"> {
  const { hostname, href, hash } = browser.location;
  // "localhost" can reach a different program on the same port (over IPv6), so nothing is ever kept under it.
  if (hostname === "localhost" || hostname === "[::1]") {
    const url = new URL(href);
    url.hostname = "127.0.0.1";
    browser.goTo(url.href);
    return "moved";
  }
  if (hash.startsWith("#enter=")) {
    browser.forgetHash();
    try {
      if (await trade(hash.slice("#enter=".length), browser)) return "in";
    } catch {
      // Faraday did not answer. The kept key, if any, is tried below.
    }
  }
  key = kept(browser);
  if (!key) return "locked";
  try {
    if (await works(key, browser)) return "in";
  } catch {
    return "in"; // Faraday is not answering: the app says so and offers to try again.
  }
  key = "";
  try {
    browser.storage.removeItem(STORED);
  } catch {
    // nothing to remove
  }
  return "locked";
}
