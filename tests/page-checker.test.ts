// browser_check opens a page the model may have written. That page must not reach outside this computer unasked.
// "Outside" here is a second server on this computer's own network address, which is not loopback.
import test from "node:test";
import assert from "node:assert/strict";
import { createServer } from "node:http";
import type { IncomingMessage, ServerResponse } from "node:http";
import { createSocket } from "node:dgram";
import { existsSync } from "node:fs";
import { networkInterfaces } from "node:os";
import type { AddressInfo } from "node:net";
import { makeService } from "./helpers.ts";

const OUTSIDE = Object.values(networkInterfaces()).flat().find((item) => item && !item.internal && item.family === "IPv4")?.address;
const CHROME = process.env.FARADAY_CHROME_PATH || ["/usr/bin/google-chrome", "/usr/bin/chromium", "/usr/bin/chromium-browser"].find((path) => existsSync(path));
const skip = !OUTSIDE ? "no non-loopback address" : !CHROME ? "no Chrome" : false;

async function serve(host: string, handler: (req: IncomingMessage, res: ServerResponse) => void, seen: string[] = []) {
  const server = createServer((req, res) => {
    seen.push(`${req.method} ${req.url}`);
    handler(req, res);
  });
  server.on("upgrade", (req, socket) => {
    seen.push(`UPGRADE ${req.url}`);
    socket.destroy();
  });
  server.on("connection", () => seen.push("CONNECTION"));
  await new Promise<void>((done) => server.listen(0, host, done));
  const port = (server.address() as AddressInfo).port;
  return {
    port,
    url: `http://${host.includes(":") ? `[${host}]` : host}:${port}`,
    close: () => {
      server.closeAllConnections();
      server.close();
    },
  };
}

const html = (res: ServerResponse, body: string): void => {
  res.writeHead(200, { "content-type": "text/html" });
  res.end(body);
};

test("a checked page loads nothing from outside this computer", { skip, timeout: 90_000 }, async () => {
  const seen: string[] = [];
  const udp: string[] = [];
  const outside = await serve(OUTSIDE!, (_req, res) => {
    res.writeHead(200, { "access-control-allow-origin": "*" });
    res.end("x");
  }, seen);
  const stun = createSocket("udp4");
  stun.on("message", () => udp.push("UDP"));
  await new Promise<void>((done) => stun.bind(0, OUTSIDE, done));
  const api = await serve("127.0.0.1", (_req, res) => {
    res.writeHead(200, { "access-control-allow-origin": "*" });
    res.end("api-ok");
  });
  const o = outside.url;
  const u = `${OUTSIDE}:${stun.address().port}`;
  const target = await serve("127.0.0.1", (req, res) => {
    if (req.url === "/away") {
      res.writeHead(302, { location: `${o}/top-redirect` });
      return void res.end();
    }
    if (req.url === "/img-redirect") {
      res.writeHead(302, { location: `${o}/redirected` });
      return void res.end();
    }
    if (req.url === "/sw.js") {
      res.writeHead(200, { "content-type": "text/javascript" });
      return void res.end(`self.addEventListener("install", (e) => e.waitUntil(fetch("${o}/sw", { mode: "no-cors" }).catch(() => {})));`);
    }
    html(res, `<title>t</title><link rel="preconnect" href="${o}"><link rel="dns-prefetch" href="//outside.invalid">
<img src="${o}/img"><img src="/img-redirect"><script src="${o}/script.js"></script><p id="api">waiting</p>
<script>
fetch("${o}/fetch").catch(() => {});
new WebSocket("ws://${OUTSIDE}:${outside.port}/socket");
navigator.serviceWorker.register("/sw.js");
fetch("${api.url}/data").then((r) => r.text()).then((t) => { document.getElementById("api").textContent = t; });
const pc = new RTCPeerConnection({ iceServers: [{ urls: "stun:${u}" }] });
pc.createDataChannel("d");
pc.createOffer().then((d) => pc.setLocalDescription(d));
try { new WebTransport("https://${u}/wt").ready.catch(() => {}); } catch {}
</script>`);
  });
  const { service, cleanup } = await makeService();
  const workspace = { name: "w", path: "." } as never;
  try {
    const result = await service.browserCheck(workspace, `${target.url}/`);
    const away = await service.browserCheck(workspace, `${target.url}/away`).catch((error: Error) => error.message);
    assert.deepEqual([...new Set(seen)], [], "outside server");
    assert.deepEqual(udp, [], "outside UDP");
    assert.match(result, /api-ok/, "another loopback port still works");
    assert.match(result, new RegExp(`Blocked: \\d+ outside loads? .*${OUTSIDE!.replaceAll(".", "\\.")}`));
    assert.match(away, /Blocked: /);
  } finally {
    await new Promise<void>((done) => stun.close(() => done()));
    target.close();
    api.close();
    outside.close();
    cleanup();
  }
});

/** What the checker says it refused, leaving out the calls Chrome makes on its own (Google Chrome phones home). */
const refused = (report: string): string[] =>
  (/Blocked: \d+ outside loads? \(to (.*?)\)\./.exec(report)?.[1] ?? "").split(", ").filter((name) => name && !/(^|\.)(gstatic|googleapis|google)\.com:\d+/.test(name));

test("a checked page cannot reach the model engine or Faraday's port, and an ordinary dev setup is left alone", { skip: CHROME ? false : "no Chrome", timeout: 90_000 }, async () => {
  const seen: string[] = [];
  const open = (_req: IncomingMessage, res: ServerResponse): void => {
    res.writeHead(200, { "access-control-allow-origin": "*" });
    res.end("ok");
  };
  const engine = await serve("127.0.0.1", open, seen);
  const daemon = await serve("127.0.0.1", open, seen);
  const api = await serve("127.0.0.1", open);
  const page = await serve("127.0.0.1", (req, res) => {
    const blocked = req.url === "/blocked" ? `<img src="${engine.url}/img"><script>fetch("http://localhost:${daemon.port}/x").catch(() => {}); new WebSocket("ws://127.0.0.1:${engine.port}/ws");</script>` : "";
    html(res, `<p id="p">waiting</p>${blocked}<script>fetch("${api.url}/").then((r) => r.text()).then((t) => { document.getElementById("p").textContent = "api " + t; });</script>`);
  });
  const { service, cleanup } = await makeService();
  service.config.config.models.ollamaUrl = engine.url;
  const before = process.env.FARADAY_PORT;
  process.env.FARADAY_PORT = String(daemon.port);
  const workspace = { name: "w", path: "." } as never;
  try {
    const clean = await service.browserCheck(workspace, `http://localhost:${page.port}/`);
    assert.match(clean, /api ok/);
    assert.deepEqual(refused(clean), []);
    const result = await service.browserCheck(workspace, `${page.url}/blocked`);
    assert.deepEqual(seen.filter((entry) => entry !== "CONNECTION"), [], "closed ports");
    assert.deepEqual(refused(result).sort(), [`127.0.0.1:${engine.port}`, `localhost:${daemon.port}`].sort());
    assert.match(await service.browserCheck(workspace, `${engine.url}/`), /Status: 403\nBlocked: /);
  } finally {
    if (before === undefined) delete process.env.FARADAY_PORT;
    else process.env.FARADAY_PORT = before;
    page.close();
    api.close();
    engine.close();
    daemon.close();
    cleanup();
  }
});
