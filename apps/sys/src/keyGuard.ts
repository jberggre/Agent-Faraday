// Faraday's page carries the key that controls Faraday. Anything Faraday starts that shares the network (a background
// server, a plugin) could ask for that page. So while such a process is alive, the page goes only to a connection
// that is held, visibly, by a program Faraday did not start. A connection that cannot be matched is refused.

import { readFileSync, readdirSync, readlinkSync } from "node:fs";

/** What browser_check calls itself. Faraday answers it nothing, so a model cannot read chats through the page checker. */
export const BROWSER_CHECK_AGENT = "FaradayBrowserCheck";

const started = new Set<number>();

/** Call for every program Faraday starts. The returned function is for when it has ended. */
export function trackStarted(pid: number | undefined): () => void {
  if (!pid) return () => {};
  started.add(pid);
  return () => void started.delete(pid);
}

const list = (path: string): string[] => {
  try {
    return readdirSync(path);
  } catch {
    return [];
  }
};

/** Whether this process is one Faraday started, or below one. A process that is gone, or whose parents cannot be read,
 *  counts as one of them: something that held the socket and left may well have been. */
function fromFaraday(pid: number): boolean {
  for (let current = pid, depth = 0; current > 1; depth++) {
    if (started.has(current) || depth > 64) return true;
    try {
      const stat = readFileSync(`/proc/${current}/stat`, "utf8");
      current = Number(stat.slice(stat.lastIndexOf(")") + 2).split(" ")[1]);
    } catch {
      return true;
    }
  }
  return false;
}

/** An address as /proc/net/tcp and tcp6 write it: hex, each four bytes in reverse order. */
function procAddresses(address: string): string[] {
  const hex = (bytes: number[]) => {
    let out = "";
    for (let i = 0; i < bytes.length; i += 4) out += bytes.slice(i, i + 4).reverse().map((b) => b.toString(16).padStart(2, "0")).join("");
    return out.toUpperCase();
  };
  const plain = address.replace(/^::ffff:(?=\d+\.)/i, "");
  if (plain.includes(".")) {
    const four = plain.split(".").map(Number);
    return [hex(four), hex([0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 255, 255, ...four])];
  }
  const [head = "", tail = ""] = plain.split("%")[0]!.split("::");
  const groups = (part: string) => (part ? part.split(":").map((group) => parseInt(group, 16)) : []);
  const front = groups(head);
  const back = groups(tail);
  const all = [...front, ...Array<number>(Math.max(0, 8 - front.length - back.length)).fill(0), ...back];
  return [hex(all.flatMap((group) => [group >> 8, group & 255]))];
}

/** Processes holding one of these sockets. Every thread is looked at: a thread can have a file table of its own. */
function holdersOf(sockets: Set<string>): number[] {
  const holders: number[] = [];
  for (const pid of list("/proc")) {
    if (!/^\d+$/.test(pid)) continue;
    const holds = list(`/proc/${pid}/task`).some((task) =>
      list(`/proc/${pid}/task/${task}/fd`).some((fd) => {
        try {
          return sockets.has(readlinkSync(`/proc/${pid}/task/${task}/fd/${fd}`));
        } catch {
          return false;
        }
      }),
    );
    if (holds) holders.push(Number(pid));
  }
  return holders;
}

/** The server's side of a connection, as a Node socket describes it. */
export interface Connection {
  remoteAddress?: string;
  remotePort?: number;
  localAddress?: string;
  localPort?: number;
}

/** Whether the program at the other end of a local connection may be given the key. */
export function mayHaveKey(connection: Connection): boolean {
  // Elsewhere there is no sandbox to run these programs in, and no /proc to look in.
  if (process.platform !== "linux" || started.size === 0) return true;
  const { remoteAddress, remotePort, localAddress, localPort } = connection;
  if (!remoteAddress || !remotePort || !localAddress || !localPort) return false;
  // Both whole addresses: another program may use the same port number from another loopback address.
  const ends = (address: string, port: number) => procAddresses(address).map((hex) => `${hex}:${port.toString(16).toUpperCase().padStart(4, "0")}`);
  const theirs = ends(remoteAddress, remotePort);
  const ours = ends(localAddress, localPort);
  const sockets = new Set<string>();
  for (const table of ["/proc/net/tcp", "/proc/net/tcp6"]) {
    let lines: string[] = [];
    try {
      lines = readFileSync(table, "utf8").split("\n").slice(1);
    } catch {
      continue;
    }
    for (const line of lines) {
      const [, local, remote, , , , , , , inode] = line.trim().split(/\s+/);
      if (local && remote && theirs.includes(local) && ours.includes(remote) && inode !== "0") sockets.add(`socket:[${inode}]`);
    }
  }
  if (sockets.size !== 1) return false;
  const holders = holdersOf(sockets);
  return holders.length > 0 && !holders.some(fromFaraday);
}
