// The network a command or plugin is given: none of this computer's. Its own empty network holds a small relay, which
// reaches the outside only through the proxy in egress.ts (public addresses, and any the owner listed). A server the
// program starts is offered to this computer on the same port, so a page it serves can still be opened.

import { mkdtempSync, rmSync } from "node:fs";
import { connect, createServer, type Server, type Socket } from "node:net";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { INSIDE_RELAY, RELAY_SCRIPT, startEgress } from "./egress.ts";

const INSIDE = "/tmp/faraday-way";
const INSIDE_NODE = "/tmp/faraday-node";
const MOST_PORTS = 20;
const LOOPBACK = /^(?:127\.0\.0\.1|localhost):(\d+)$/;

export interface WayOutOptions {
  /** "host:port" entries the owner allowed, over and above public addresses. */
  allow?: string[];
  /** Offer servers the program starts to this computer. */
  inbound?: boolean;
}

export interface WayOut {
  /** bubblewrap arguments, to go after every other mount. The caller adds --unshare-net. */
  args: string[];
  /** The program and its arguments, wrapped in the relay. */
  run(file: string, args: string[]): string[];
  close(): void;
}

export function openWayOut(options: WayOutOptions = {}): WayOut {
  const folder = mkdtempSync(join(tmpdir(), "faraday-way-"));
  const egress = startEgress({ allow: options.allow ?? [] }, join(folder, "out.sock"));
  const forward = (options.allow ?? []).flatMap((entry) => LOOPBACK.exec(entry)?.[1] ?? []).map(Number);
  const inbound = options.inbound ? offerPorts(join(folder, "in.sock")) : null;
  return {
    args: [
      "--ro-bind", folder, INSIDE,
      "--ro-bind", RELAY_SCRIPT, INSIDE_RELAY,
      "--ro-bind", process.execPath, INSIDE_NODE,
      "--setenv", "FARADAY_WAY", JSON.stringify({ forward, inbound: inbound ? `${INSIDE}/in.sock` : null }),
    ],
    run: (file, args) => [INSIDE_NODE, INSIDE_RELAY, `${INSIDE}/out.sock`, file, ...args],
    close: () => {
      inbound?.close();
      egress.close();
      rmSync(folder, { recursive: true, force: true });
    },
  };
}

/** Listens for the relay. It names the ports the program listens on; each is opened here and connections are joined. */
function offerPorts(socketPath: string): { close(): void } {
  const open = new Set<Socket>();
  const listening = new Map<number, Server>();
  const waiting = new Map<number, Socket>();
  let next = 0;
  let closed = false;
  const track = (socket: Socket) => {
    open.add(socket);
    socket.on("close", () => open.delete(socket));
    socket.on("error", () => socket.destroy());
  };
  const offer = (control: Socket, ports: number[]) => {
    for (const [port, server] of listening) {
      if (ports.includes(port)) continue;
      server.close();
      listening.delete(port);
    }
    for (const port of ports.slice(0, MOST_PORTS)) {
      if (closed || listening.has(port) || !Number.isInteger(port) || port < 1024 || port > 65535) continue;
      const server = createServer((client) => {
        track(client);
        client.pause();
        waiting.set(++next, client);
        control.write(`dial ${next} ${port}\n`);
      });
      // Taken already, by Faraday or something of the owner's: theirs stays.
      server.on("error", () => listening.delete(port));
      server.listen(port, "127.0.0.1");
      listening.set(port, server);
    }
  };
  const inside = createServer((socket) => {
    track(socket);
    let head = "";
    let control = false;
    const read = (chunk: Buffer) => {
      head += chunk.toString("latin1");
      if (head.length > 4000) return void socket.destroy();
      for (let end = head.indexOf("\n"); end >= 0; end = head.indexOf("\n")) {
        const line = head.slice(0, end);
        head = head.slice(end + 1);
        if (line === "ctl") control = true;
        else if (control && line.startsWith("ports")) offer(socket, line.slice(6).split(",").filter(Boolean).map(Number));
        else if (!control && line.startsWith("data ")) {
          socket.off("data", read);
          const client = waiting.get(Number(line.slice(5)));
          waiting.delete(Number(line.slice(5)));
          if (!client) return void socket.destroy();
          if (head) client.write(head, "latin1");
          client.pipe(socket);
          socket.pipe(client);
          client.on("close", () => socket.destroy());
          socket.on("close", () => client.destroy());
          return;
        }
      }
    };
    socket.on("data", read);
  });
  inside.on("error", () => {});
  inside.listen(socketPath);
  return {
    close: () => {
      closed = true;
      inside.close();
      for (const server of listening.values()) server.close();
      listening.clear();
      for (const socket of open) socket.destroy();
    },
  };
}
