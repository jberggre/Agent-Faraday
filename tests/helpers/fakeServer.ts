// Fake local HTTP servers for the tests (model gateways, search pages, Ollama stand-ins).
//
// The daemon reaches these servers through Node's global fetch (undici), which pools and reuses sockets.
// A keep-alive socket that the server drops while the client still holds it can make a request fail with
// "fetch failed" before the fake server sees it. Answering every request with "Connection: close" keeps
// the client from pooling the socket at all, and closing the server drops whatever is still open.
import { createServer, type IncomingMessage, type Server, type ServerResponse } from "node:http";

export type FakeHandler = (req: IncomingMessage, res: ServerResponse) => void | Promise<void>;

// Builds a server whose every reply carries "Connection: close". The header is set before the test's
// handler runs, so the handler's writeHead() keeps it. An async handler that throws ends its own reply
// instead of escaping as an unhandled rejection.
export function createFakeServer(handler: FakeHandler): Server {
  const server = createServer();
  server.on("request", (req: IncomingMessage, res: ServerResponse) => {
    res.setHeader("connection", "close");
    Promise.resolve()
      .then(() => handler(req, res))
      .catch(() => {
        if (!res.writableEnded) res.destroy();
      });
  });
  const close = server.close.bind(server);
  server.close = (callback?: (err?: Error) => void) => {
    server.closeAllConnections();
    return close(callback);
  };
  return server;
}
