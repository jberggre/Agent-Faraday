// Local stand-ins for public sites. The browser's proxy is told these names have public addresses and dials the test server.
import { createServer, type IncomingMessage } from "node:http";
import { connect } from "node:net";
import { existsSync } from "node:fs";

export interface Hit { method: string; host: string; path: string; body: string; marked: boolean }
export type Page = string | { status: number; location: string };

export const BROWSER = process.env.FARADAY_CHROME_PATH || ["/usr/bin/google-chrome", "/usr/bin/chromium", "/usr/bin/chromium-browser"].find((path) => existsSync(path));

export async function testSites(pages: Record<string, Page>) {
  const hits: Hit[] = [];
  const server = createServer(async (req: IncomingMessage, res) => {
    let body = "";
    for await (const chunk of req) body += chunk;
    const host = (req.headers.host ?? "").replace(/:\d+$/, "");
    const path = req.url ?? "/";
    hits.push({ method: req.method ?? "", host, path, body, marked: req.headers["x-faraday-browser"] !== undefined });
    const page = pages[`${host}${path.split("?")[0]}`];
    if (page === undefined) return void res.writeHead(404).end("not found");
    if (typeof page !== "string") return void res.writeHead(page.status, { location: page.location }).end();
    res.writeHead(200, { "content-type": "text/html" }).end(page);
  });
  await new Promise<void>((done) => server.listen(0, "127.0.0.1", done));
  const port = (server.address() as { port: number }).port;
  return {
    hits,
    port,
    server,
    /** Names ending in .test are "public"; "inside.test" resolves to the local network. */
    options: {
      executablePath: BROWSER,
      headless: true,
      sandbox: false,
      settleMs: 200,
      env: {},
      resolveHost: async (host: string) => (host === "inside.test" ? ["10.0.1.34"] : ["93.184.216.34"]),
      dial: (_port: number, address: string) => connect(_port === 80 && address === "93.184.216.34" ? port : _port, "127.0.0.1"),
    },
    close: () => new Promise<void>((done) => { server.closeAllConnections(); server.close(() => done()); }),
  };
}
