// The only way out of a shut-in helper's sandbox. It has a network of its own with nothing in it, so it cannot reach
// Faraday, the model engines or anything else on this computer. This proxy, outside, connects it to public HTTPS
// addresses and nowhere else. Faraday's page carries the key that controls Faraday, which is why.

import { lookup } from "node:dns/promises";
import { mkdtempSync, rmSync } from "node:fs";
import { createServer as createHttp, request } from "node:http";
import { connect, isIP, type Socket } from "node:net";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { isPrivateAddress } from "./publicAddress.ts";

export const RELAY_SCRIPT = fileURLToPath(new URL("./egressRelay.mjs", import.meta.url));
export const INSIDE_RELAY = "/tmp/faraday-relay.mjs";
export const INSIDE_SOCKET = "/tmp/faraday-egress.sock";

export interface EgressOptions {
  resolveHost?: (host: string) => Promise<string[]>;
  dial?: (port: number, address: string) => Socket;
  env?: NodeJS.ProcessEnv;
  /** "host:port" entries the owner allowed, wherever they lead. */
  allow?: string[];
}

/** The address to dial for this name, or null when it is this computer, the local network or not a public name. */
export async function publicTarget(host: string, options: EgressOptions & { port?: number } = {}): Promise<string | null> {
  const env = options.env ?? process.env;
  const name = host.replace(/^\[|\]$/g, "").replace(/\.$/, "").toLowerCase();
  // Names Faraday itself answers to from elsewhere (a tunnel, say) lead back to Faraday.
  const own = (env.FARADAY_ALLOWED_HOSTS ?? "").split(",").map((entry) => entry.trim().toLowerCase().replace(/:\d+$/, ""));
  const allowed = isAllowed(name, options.port ?? 443, options.allow);
  if (!name || (own.includes(name) && !allowed)) return null;
  try {
    const addresses = isIP(name) ? [name] : await (options.resolveHost ?? (async (h: string) => (await lookup(h, { all: true, verbatim: true })).map((entry) => entry.address)))(name);
    return addresses.length > 0 && (allowed || !addresses.some(isPrivateAddress)) ? addresses[0] : null;
  } catch {
    return null;
  }
}

const isAllowed = (name: string, port: number, allow: string[] = []): boolean =>
  allow.some((entry) => entry.toLowerCase() === `${name}:${port}` || (name === "127.0.0.1" && entry.toLowerCase() === `localhost:${port}`));

/** Listening starts before this returns. Left without a path, a folder of its own is made and removed. */
export function startEgress(options: EgressOptions = {}, at?: string): { socketPath: string; close: () => void } {
  const folder = at ? undefined : mkdtempSync(join(tmpdir(), "faraday-egress-"));
  const socketPath = at ?? join(folder as string, "out.sock");
  const open = new Set<Socket>();
  const track = (socket: Socket) => {
    open.add(socket);
    socket.on("close", () => open.delete(socket));
    socket.on("error", () => socket.destroy());
  };
  // CONNECT to port 443, or to an allowed address. Plain HTTP only to an allowed address.
  const server = createHttp((req, res) => {
    const refuse = () => void res.writeHead(403).end("Only HTTPS to public addresses.\n");
    let url: URL;
    try {
      url = new URL(req.url ?? "");
    } catch {
      return refuse();
    }
    const port = Number(url.port || 80);
    if (url.protocol !== "http:" || !isAllowed(url.hostname, port, options.allow)) return refuse();
    void publicTarget(url.hostname, { ...options, port }).then((address) => {
      if (!address) return refuse();
      const onward = request({ host: address, port, path: url.pathname + url.search, method: req.method, headers: req.headers }, (answer) => {
        res.writeHead(answer.statusCode ?? 502, answer.headers);
        answer.pipe(res);
      });
      onward.on("error", () => res.destroy());
      req.pipe(onward);
    });
  });
  server.on("connection", track);
  server.on("connect", (req, client: Socket, head: Buffer) => {
    const refuse = () => client.end("HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\nConnection: close\r\n\r\n");
    const [, host, port] = /^(\[[^\]]+\]|[^:]+):(\d+)$/.exec(req.url ?? "") ?? [];
    const listed = Boolean(host) && isAllowed(host.replace(/^\[|\]$/g, ""), Number(port), options.allow);
    if (!host || (port !== "443" && !listed)) return void refuse();
    void publicTarget(host, { ...options, port: Number(port) }).then((address) => {
      if (!address || client.destroyed) return void refuse();
      // Dial the address that was checked, not the name again.
      const upstream = options.dial ? options.dial(Number(port), address) : connect(Number(port), address);
      track(upstream);
      upstream.once("error", () => client.destroy());
      upstream.once("connect", () => {
        // And the one the connection really reached.
        if (!listed && upstream.remoteAddress && isPrivateAddress(upstream.remoteAddress)) {
          upstream.destroy();
          return void refuse();
        }
        client.write("HTTP/1.1 200 Connection Established\r\n\r\n");
        if (head.length) upstream.write(head);
        upstream.pipe(client);
        client.pipe(upstream);
      });
    });
  });
  // A socket file is bound as listen is called, so it is there to be mounted when this returns.
  server.on("error", () => {});
  server.listen(socketPath);
  return {
    socketPath,
    close: () => {
      server.close();
      for (const socket of open) socket.destroy();
      if (folder) rmSync(folder, { recursive: true, force: true });
    },
  };
}
