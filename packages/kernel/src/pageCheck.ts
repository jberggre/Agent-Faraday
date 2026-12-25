// browser_check: open a page in headless Chrome and report what it shows. The page may have been written by a model,
// so everything Chrome loads goes through a gate run here. By default only this computer (localhost, 127.0.0.1, ::1)
// is let through, and never Faraday's own port or a model engine's.

import { existsSync, readFileSync } from "node:fs";
import { lookup } from "node:dns/promises";
import { createServer, request } from "node:http";
import { connect } from "node:net";
import type { AddressInfo, Socket } from "node:net";
import { join } from "node:path";
import { newId } from "@faraday/protocol";
import type { Workspace } from "@faraday/protocol";
import { BROWSER_CHECK_AGENT, isPrivateAddress } from "@faraday/sys";
import type { ConfigStore } from "./config.ts";
import { readGpuTurnsConfig } from "./gpuTurns.ts";

const LOOPBACK = new Set(["localhost", "127.0.0.1", "::1"]);
const bare = (host: string): string => host.replace(/^\[|\]$/g, "").toLowerCase();

/** Ports on this computer a checked page has no business with: Faraday's daemon, the model engines and ComfyUI. */
function ownPorts({ config: { models }, configDir }: ConfigStore, dataDir: string): Set<number> {
  const urls = [models.ollamaUrl, ...models.providers.map((provider) => provider.baseUrl), readGpuTurnsConfig(configDir)?.comfyUrl];
  if (models.fastEngine.enabled) urls.push(models.fastEngine.url);
  try {
    urls.push((JSON.parse(readFileSync(join(dataDir, "control.json"), "utf8")) as { url?: string }).url);
  } catch {
    // No daemon has written its address here.
  }
  const ports = new Set([8188, Number(process.env.FARADAY_PORT ?? "3210")]);
  for (const value of urls) {
    try {
      const url = new URL(value ?? "");
      if (LOOPBACK.has(bare(url.hostname))) ports.add(Number(url.port || (url.protocol === "https:" ? 443 : 80)));
    } catch {
      // Not an address.
    }
  }
  return ports;
}

/** A proxy that is Chrome's only way anywhere. It passes on what is allowed and counts what it refuses. */
async function openGate(closedPorts: Set<number>, allowPublic: boolean) {
  const blocked = new Map<string, number>();
  const sockets = new Set<Socket>();
  const track = (socket: Socket): void => {
    sockets.add(socket);
    socket.on("close", () => sockets.delete(socket));
    socket.on("error", () => socket.destroy());
  };

  /** The address to connect to, or undefined (and counted) when the page may not go there. */
  const pass = async (url: URL, port: number): Promise<string | undefined> => {
    const host = bare(url.hostname);
    if (LOOPBACK.has(host)) {
      if (!closedPorts.has(port)) return host;
    } else if (allowPublic) {
      const found = await lookup(host, { all: true }).catch(() => []);
      if (found.length > 0 && !found.some((entry) => isPrivateAddress(entry.address))) return found[0].address;
    }
    const name = `${url.hostname}:${port}`;
    blocked.set(name, (blocked.get(name) ?? 0) + 1);
    return undefined;
  };

  const server = createServer(async (req, res) => {
    try {
      const url = new URL(req.url ?? "");
      const port = Number(url.port || 80);
      const host = await pass(url, port);
      if (!host) {
        res.writeHead(403, { "content-type": "text/plain" });
        return void res.end("Blocked by Faraday's page checker.");
      }
      const headers = { ...req.headers };
      delete headers["proxy-connection"];
      const onward = request({ host, port, method: req.method, path: url.pathname + url.search, headers }, (answer) => {
        res.writeHead(answer.statusCode ?? 502, answer.rawHeaders);
        answer.pipe(res);
      });
      onward.on("socket", track);
      onward.on("error", () => res.destroy());
      req.pipe(onward);
    } catch {
      res.destroy();
    }
  });
  server.on("connection", track);
  // HTTPS and every websocket arrive as a tunnel request.
  server.on("connect", async (req, client: Socket, head: Buffer) => {
    try {
      const url = new URL(`http://${req.url}`);
      const port = Number(url.port || 80);
      const host = await pass(url, port);
      if (!host) return void client.end("HTTP/1.1 403 Forbidden\r\n\r\n");
      const onward = connect({ host, port }, () => {
        client.write("HTTP/1.1 200 Connection Established\r\n\r\n");
        onward.write(head);
        onward.pipe(client).pipe(onward);
      });
      track(onward);
      onward.on("close", () => client.destroy());
      client.on("close", () => onward.destroy());
    } catch {
      client.destroy();
    }
  });
  await new Promise<void>((done) => server.listen(0, "127.0.0.1", done));

  return {
    args: [
      `--proxy-server=http://127.0.0.1:${(server.address() as AddressInfo).port}`,
      // Without this Chrome goes to loopback and link-local addresses on its own, past the proxy.
      "--proxy-bypass-list=<-loopback>",
      // Chrome looks up no names itself, and WebRTC may not send UDP around the proxy.
      "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1, EXCLUDE localhost",
      "--webrtc-ip-handling-policy=disable_non_proxied_udp",
    ],
    /** A sentence for the model, or "" when nothing was refused. */
    note(): string {
      if (blocked.size === 0) return "";
      const count = [...blocked.values()].reduce((sum, each) => sum + each, 0);
      const names = [...blocked.keys()].slice(0, 5).map((name) => name.slice(0, 80));
      const more = blocked.size > names.length ? ` and ${blocked.size - names.length} more` : "";
      return `Blocked: ${count} outside load${count === 1 ? "" : "s"} (to ${names.join(", ")}${more}). browser_check does not let a page reach outside this computer, or Faraday's own and the model engines' ports, so failures for these are not a bug in the page.`;
    },
    close(): void {
      server.close();
      for (const socket of sockets) socket.destroy();
    },
  };
}

export async function checkPage(options: { dataDir: string; config: ConfigStore; workspace: Workspace; rawUrl?: string; fullPage: boolean }): Promise<string> {
  const { dataDir, config, workspace, rawUrl, fullPage } = options;
  const target = rawUrl?.trim() || "http://127.0.0.1:5173/";
  let parsed: URL;
  try {
    parsed = new URL(target);
  } catch {
    throw new Error("browser_check needs a full URL such as http://127.0.0.1:5173/.");
  }
  if (parsed.protocol !== "http:" && parsed.protocol !== "https:") throw new Error("browser_check supports http and https only.");
  const local = LOOPBACK.has(bare(parsed.hostname));
  const remoteAllowed = process.env.FARADAY_ALLOW_REMOTE_BROWSER === "1";
  if (!local && !remoteAllowed) throw new Error("browser_check only opens local URLs unless FARADAY_ALLOW_REMOTE_BROWSER=1 is set.");
  const executablePath = process.env.FARADAY_CHROME_PATH || (["/usr/bin/google-chrome", "/usr/bin/chromium", "/usr/bin/chromium-browser"].find((p) => existsSync(p)) ?? undefined);
  if (!executablePath) throw new Error("No Chrome or Chromium binary found. Set FARADAY_CHROME_PATH.");
  let chromium: typeof import("playwright-core")["chromium"];
  try {
    const pw = await import("playwright-core");
    chromium = pw.chromium;
  } catch {
    throw new Error("playwright-core is not installed. Run npm install in the v2 folder.");
  }
  const gate = await openGate(ownPorts(config, dataDir), remoteAllowed);
  try {
    const browser = await chromium.launch({ executablePath, headless: true, args: ["--disable-dev-shm-usage", ...gate.args] });
    try {
      const page = await browser.newPage({ viewport: { width: 1280, height: 900 }, userAgent: BROWSER_CHECK_AGENT });
      const consoleErrors: string[] = [];
      page.on("console", (message) => {
        if (message.type() === "error") consoleErrors.push(message.text());
      });
      page.on("pageerror", (error) => consoleErrors.push(error.message));
      const response = await page.goto(target, { waitUntil: "networkidle", timeout: 20_000 });
      const title = await page.title();
      const text = (await page.locator("body").innerText({ timeout: 5000 })).replace(/\s+/g, " ").trim();
      const shot = join(dataDir, "artifacts", `browser-${newId("shot")}.png`);
      await page.screenshot({ path: shot, fullPage });
      const note = gate.note();
      return `Browser check for ${target}\nStatus: ${response?.status() ?? "unknown"}\n${note ? `${note}\n` : ""}Title: ${title || "(untitled)"}\nConsole errors: ${consoleErrors.length > 0 ? consoleErrors.join("; ").slice(0, 2000) : "none"}\nScreenshot: ${shot}\nWorkspace: ${workspace.name}\n\nVisible text (first 2000 chars):\n${text.slice(0, 2000)}`;
    } catch (error) {
      const note = gate.note();
      if (!note) throw error;
      throw new Error(`${error instanceof Error ? error.message : String(error)}\n${note}`);
    } finally {
      await browser.close();
    }
  } finally {
    gate.close();
  }
}
