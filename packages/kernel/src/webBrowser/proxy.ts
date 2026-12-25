// The only way out for the model's browser. Every connection the browser makes comes through here, redirects and
// sub-resources included, and is dialled only to an address that was checked: public ones, or a preview the owner allowed.

import { createServer, request as httpRequest, type IncomingMessage, type ServerResponse } from "node:http";
import { connect, type Socket } from "node:net";
import { publicTarget } from "@faraday/sys";

export interface ProxyOptions {
  resolveHost?: (host: string) => Promise<string[]>;
  dial?: (port: number, address: string) => Socket;
  env?: NodeJS.ProcessEnv;
}

export interface BrowserProxy {
  address: string;
  /** "host:port" of project previews on this computer that the owner said yes to. */
  previews: Set<string>;
  /** While a step the owner approved runs, only the hosts on the card can be reached. null lifts that. */
  restrict: (hosts: string[] | null) => void;
  close: () => void;
}

export async function startBrowserProxy(options: ProxyOptions = {}): Promise<BrowserProxy> {
  const previews = new Set<string>();
  const open = new Set<Socket>();
  const tunnels = new Map<Socket, string>();
  let only: Set<string> | null = null;
  const track = (socket: Socket) => {
    open.add(socket);
    socket.on("close", () => open.delete(socket));
    socket.on("error", () => socket.destroy());
  };
  const dial = (port: number, address: string): Socket => (options.dial ? options.dial(port, address) : connect(port, address));
  const target = async (host: string, port: number): Promise<string | null> => {
    if (only && !only.has(`${host}:${port}`)) return null;
    if (previews.has(`${host}:${port}`)) return host === "[::1]" ? "::1" : "127.0.0.1";
    if (port !== 80 && port !== 443) return null;
    return publicTarget(host, options);
  };

  const server = createServer((req: IncomingMessage, res: ServerResponse) => {
    const refuse = (status: number, why: string) => void res.writeHead(status, { "content-type": "text/plain" }).end(why);
    let url: URL;
    try {
      url = new URL(req.url ?? "");
    } catch {
      return refuse(400, "Bad address.");
    }
    if (url.protocol !== "http:") return refuse(403, "Refused.");
    const port = Number(url.port || 80);
    void target(url.hostname, port).then((address) => {
      if (!address) return refuse(403, "Faraday's browser does not open this computer or the local network.");
      const headers = { ...req.headers };
      delete headers["proxy-connection"];
      const up = httpRequest({ method: req.method, path: url.pathname + url.search, headers, createConnection: () => dial(port, address) }, (back) => {
        res.writeHead(back.statusCode ?? 502, back.headers);
        back.pipe(res);
      });
      up.on("error", () => res.destroy());
      req.pipe(up);
    });
  });
  server.on("connection", track);
  server.on("connect", (req, client: Socket, head: Buffer) => {
    const reply = (line: string) => client.end(`HTTP/1.1 ${line}\r\nContent-Length: 0\r\nConnection: close\r\n\r\n`);
    const [, host, portText] = /^(\[[^\]]+\]|[^:]+):(\d+)$/.exec(req.url ?? "") ?? [];
    if (!host) return void reply("403 Forbidden");
    const port = Number(portText);
    void target(host, port).then((address) => {
      if (!address || client.destroyed) return void reply("403 Forbidden");
      const upstream = dial(port, address);
      track(upstream);
      tunnels.set(client, `${host}:${port}`);
      client.on("close", () => {
        tunnels.delete(client);
        upstream.destroy();
      });
      upstream.once("error", () => client.destroy());
      upstream.once("connect", () => {
        client.write("HTTP/1.1 200 Connection Established\r\n\r\n");
        if (head.length) upstream.write(head);
        upstream.pipe(client);
        client.pipe(upstream);
      });
    });
  });
  await new Promise<void>((resolve, reject) => {
    server.once("error", reject);
    server.listen(0, "127.0.0.1", resolve);
  });
  const at = server.address() as { port: number };
  return {
    address: `127.0.0.1:${at.port}`,
    previews,
    restrict: (hosts) => {
      only = hosts ? new Set(hosts.flatMap((host) => (/:\d+$/.test(host) ? [host] : [`${host}:80`, `${host}:443`]))) : null;
      for (const [client, key] of tunnels) if (only && !only.has(key)) client.destroy();
    },
    close: () => {
      server.close();
      for (const socket of open) socket.destroy();
    },
  };
}
