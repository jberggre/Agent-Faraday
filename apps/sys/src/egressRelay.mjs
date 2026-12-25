// Runs inside a shut-in program's sandbox, which has a network of its own with nothing in it. Programs expect a proxy
// on a local port, so this offers one and passes each connection to the proxy outside through a socket file, then runs
// the program and ends when it does. It can also stand in for a local address the owner allowed, and offer the
// program's own servers to the computer outside.

import { spawn } from "node:child_process";
import { readFileSync } from "node:fs";
import { connect, createServer } from "node:net";

const [socketPath, file, ...args] = process.argv.slice(2);
const way = JSON.parse(process.env.FARADAY_WAY || "{}");
const mine = new Set();

const join = (a, b) => {
  a.on("error", () => b.destroy());
  b.on("error", () => a.destroy());
  a.pipe(b);
  b.pipe(a);
};

// An allowed address on this computer: the program connects to it as usual.
for (const port of way.forward ?? []) {
  mine.add(port);
  createServer((client) => {
    client.pause();
    const out = connect(socketPath);
    out.on("error", () => client.destroy());
    out.write(`CONNECT 127.0.0.1:${port} HTTP/1.1\r\nHost: 127.0.0.1:${port}\r\n\r\n`);
    let head = Buffer.alloc(0);
    const read = (chunk) => {
      head = Buffer.concat([head, chunk]);
      const end = head.indexOf("\r\n\r\n");
      if (end < 0) return;
      out.off("data", read);
      if (!head.toString("latin1", 0, 20).includes(" 200 ")) return client.destroy();
      client.write(head.subarray(end + 4));
      join(client, out);
    };
    out.on("data", read);
  })
    .on("error", () => {})
    .listen(port, "127.0.0.1");
}

// The ports the program listens on, told to the computer outside, which asks for a connection when someone calls.
function offer(path) {
  const control = connect(path);
  control.on("error", () => {});
  control.write("ctl\n");
  let told = "";
  const look = () => {
    const ports = new Set();
    for (const table of ["/proc/net/tcp", "/proc/net/tcp6"]) {
      try {
        for (const line of readFileSync(table, "utf8").split("\n").slice(1)) {
          const field = line.trim().split(/\s+/);
          const port = Number.parseInt(field[1]?.split(":")[1] ?? "", 16);
          if (field[3] === "0A" && port >= 1024 && !mine.has(port)) ports.add(port);
        }
      } catch {
        // no such table
      }
    }
    const now = [...ports].sort().join(",");
    if (now !== told) control.write(`ports ${(told = now)}\n`);
  };
  setInterval(look, 200).unref();
  let text = "";
  control.on("data", (chunk) => {
    text += chunk;
    for (let end = text.indexOf("\n"); end >= 0; end = text.indexOf("\n")) {
      const [word, id, port] = text.slice(0, end).split(" ");
      text = text.slice(end + 1);
      if (word !== "dial") continue;
      const local = connect(Number(port), "127.0.0.1");
      const back = () => {
        const out = connect(path);
        out.write(`data ${id}\n`);
        return out;
      };
      local.once("connect", () => join(local, back()));
      // A server that listens on the IPv6 loopback only.
      local.once("error", () => {
        const six = connect(Number(port), "::1");
        six.once("connect", () => join(six, back()));
        six.once("error", () => back().end());
      });
    }
  });
}

const server = createServer((client) => join(client, connect(socketPath)));
server.listen(0, "127.0.0.1", () => {
  const port = server.address().port;
  mine.add(port);
  if (way.inbound) offer(way.inbound);
  const proxy = `http://127.0.0.1:${port}`;
  const env = { ...process.env, HTTP_PROXY: proxy, HTTPS_PROXY: proxy, http_proxy: proxy, https_proxy: proxy, NODE_USE_ENV_PROXY: "1", NO_PROXY: "", no_proxy: "" };
  // Inside this network "localhost" is the program's own, which needs no proxy.
  if (process.env.FARADAY_WAY) env.NO_PROXY = env.no_proxy = "localhost,127.0.0.1,::1";
  delete env.FARADAY_WAY;
  const child = spawn(file, args, { stdio: "inherit", env });
  child.on("error", (error) => {
    process.stderr.write(`${error.message}\n`);
    process.exit(127);
  });
  child.on("exit", (code, signal) => process.exit(code ?? (signal ? 1 : 0)));
});
