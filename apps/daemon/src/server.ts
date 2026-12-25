// faradayd: local HTTP API, event stream and static UI for one owner.
// Binds to loopback only. Every API call needs the local token.

import { randomBytes } from "node:crypto";
import { createServer } from "node:http";
import type { IncomingMessage, Server, ServerResponse } from "node:http";
import { chmodSync, existsSync, mkdirSync, readFileSync, statSync, unlinkSync, writeFileSync } from "node:fs";
import { extname, join, normalize, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { FULL_ACCESS_PHRASE, isAccessMode, isRouteName, isRunMode } from "@faraday/protocol";
import type { AccessMode, RouteName, RunMode, RunRequest } from "@faraday/protocol";
import { FaradayService, NO_MODEL_MESSAGE, RequestError, checkOutbound, closeShadowLedger, fenceCanaryResults, handoffOffer, startHandoff, policyOf, sweepBenchTempDirs } from "@faraday/kernel";
import type { McpSpawn } from "@faraday/kernel";
import { entryCodes } from "./entryCodes.ts";
import { BROWSER_MARK } from "../../../packages/kernel/src/webBrowser/session.ts";
import { BROWSER_CHECK_AGENT, mayHaveKey, probeSandbox, SandboxUnavailableError } from "@faraday/sys";
import { WorkspacePathError, listWorkspaceTree, readGitBranch, readWorkspaceFile } from "./files.ts";
import { routeLink } from "./linkRoutes.ts";
import { routeMcp } from "./mcpRoutes.ts";
import { routeProviders } from "./providerRoutes.ts";
import { ledgerService, routeLedger } from "./ledgerRoutes.ts";
import { refuseAttachments, routeAttachments, whoAnswers } from "./attachmentRoutes.ts";
import { removeAttachment, sessionAttachments } from "../../../packages/kernel/src/attachments.ts";
import { closePlans, latestPlanIdForSession, routePlans, type PlanRouteOptions } from "./planRoutes.ts";
import { closeSuggestions, routeSuggestions, startSuggestions } from "./suggestionRoutes.ts";
import { pictureFileBytes, renderingFor, routePictures } from "./pictureRoutes.ts";
import { deletePrivateChat } from "./chatDelete.ts";
import { attachUsageLearning, detachUsageLearning } from "./usageWiring.ts";
import { closeDesktop, routeDesktop, type DesktopRouteOptions } from "./desktopRoutes.ts";
import { daemonMcpSpawn } from "./mcpSpawn.ts";

export function formatHttpOrigin(host: string, port: number): string {
  const formattedHost = host.includes(":") && !host.startsWith("[") ? `[${host}]` : host;
  return `http://${formattedHost}:${port}`;
}

export interface ServerOptions {
  dataDir: string;
  port?: number;
  host?: string;
  token?: string;
  seedSample?: boolean;
  workDir?: string;
  startScheduler?: boolean;
  webDist?: string;
  /** Allow starting even if control.json points to another live PID. Defaults to false. */
  allowSharedDataDir?: boolean;
  /** Starts MCP servers. Defaults to the sandboxed spawn; tests inject a fake. */
  mcpSpawn?: McpSpawn;
  /** Plan routes' model, runners and clock. Defaults to the real ones; tests inject fakes. */
  plans?: PlanRouteOptions;
  /** Virtual desktop spawner, watchdog and clock. Defaults to the real ones; tests inject fakes. */
  desktop?: DesktopRouteOptions;
}

export interface FaradayServer {
  service: FaradayService;
  server: Server;
  port: number;
  url: string;
  token: string;
  // A link that lets one browser in, once.
  entryLink: () => string;
  close: () => Promise<void>;
}

const DEFAULT_WEB_DIST = resolve(fileURLToPath(new URL("../../web/dist", import.meta.url)));

type Json = Record<string, unknown>;

function sendJson(res: ServerResponse, status: number, body: unknown): void {
  const text = JSON.stringify(body);
  res.writeHead(status, {
    "content-type": "application/json; charset=utf-8",
    "cache-control": "no-store",
    "x-content-type-options": "nosniff",
    "referrer-policy": "no-referrer",
  });
  res.end(text);
}

function sendError(res: ServerResponse, status: number, message: string): void {
  sendJson(res, status, { ok: false, error: message });
}

async function readJsonBody(req: IncomingMessage): Promise<Json> {
  const chunks: Buffer[] = [];
  let size = 0;
  for await (const chunk of req) {
    const buf = Buffer.isBuffer(chunk) ? chunk : Buffer.from(chunk);
    size += buf.length;
    if (size > 2_000_000) throw new Error("Request body is too large.");
    chunks.push(buf);
  }
  if (chunks.length === 0) return {};
  const text = Buffer.concat(chunks).toString("utf8").trim();
  if (!text) return {};
  try {
    const parsed = JSON.parse(text) as unknown;
    if (typeof parsed !== "object" || parsed === null || Array.isArray(parsed)) throw new Error("JSON object expected.");
    return parsed as Json;
  } catch (error) {
    throw new Error(`Invalid JSON body: ${error instanceof Error ? error.message : String(error)}`);
  }
}

function contentType(path: string): string {
  switch (extname(path)) {
    case ".html":
      return "text/html; charset=utf-8";
    case ".js":
      return "text/javascript; charset=utf-8";
    case ".css":
      return "text/css; charset=utf-8";
    case ".svg":
      return "image/svg+xml";
    case ".png":
      return "image/png";
    case ".woff2":
      return "font/woff2";
    case ".json":
      return "application/json; charset=utf-8";
    default:
      return "application/octet-stream";
  }
}

function parsePort(value: string | null): number | undefined {
  if (!value) return undefined;
  const n = Number(value);
  return Number.isFinite(n) && n > 0 ? n : undefined;
}

const NO_KEY = "Faraday could not tell which program is asking, so it did not hand out its key. Do this in your own browser on this computer, or stop background programs and plugins first.";

// The page carries no key: a browser is let in with a one-time code (see entryCodes.ts).
function sendPage(res: ServerResponse, file: string, port: number): void {
  const html = readFileSync(file, "utf8").replace("</head>", `<script>window.__FARADAY_PORT__=${port};</script></head>`);
  res.writeHead(200, {
    "content-type": "text/html; charset=utf-8",
    "cache-control": "no-store",
    "x-content-type-options": "nosniff",
    "referrer-policy": "no-referrer",
    "content-security-policy": "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; connect-src 'self'",
  });
  res.end(html);
}
const LOOPBACK_HOST = /^(localhost|127\.0\.0\.1|\[::1\])(:\d{1,5})?$/i;

/** True for localhost, 127.0.0.1 or [::1], with or without a port. */
export function isLoopbackHost(value: string | undefined): boolean {
  return typeof value === "string" && LOOPBACK_HOST.test(value);
}

/** Parse comma-separated exact host allowlist from FARADAY_ALLOWED_HOSTS. Wildcards are ignored. */
export function parseAllowedHosts(raw: string | undefined): Set<string> {
  const hosts = new Set<string>();
  if (!raw) return hosts;
  for (const part of raw.split(",")) {
    const entry = part.trim().toLowerCase();
    if (!entry || entry.includes("*")) continue;
    const hostOnly = entry.replace(/:\d{1,5}$/, "");
    if (hostOnly && !hostOnly.includes("*")) hosts.add(hostOnly);
  }
  return hosts;
}

function isAllowedHost(value: string | undefined, allowedHosts: Set<string>): boolean {
  if (isLoopbackHost(value)) return true;
  if (typeof value !== "string" || allowedHosts.size === 0) return false;
  const hostOnly = value.trim().toLowerCase().replace(/:\d{1,5}$/, "");
  return allowedHosts.has(hostOnly);
}

/** True when the path is exactly as sent: no doubled or back slashes, dot segments or hidden separators, and in the API no slash at the end. */
function isPlainTarget(target: string, path: string): boolean {
  const sent = target.split("?", 1)[0]!;
  if (sent !== path || sent.includes("//") || /%(2f|5c|00)/i.test(sent)) return false;
  return !(sent.startsWith("/api/") && sent.endsWith("/"));
}

function isPidAlive(pid: number): boolean {
  try {
    process.kill(pid, 0);
    return true;
  } catch (error) {
    return (error as NodeJS.ErrnoException)?.code === "EPERM";
  }
}

function assertDataDirAvailable(dataDir: string): void {
  const controlPath = join(dataDir, "control.json");
  if (!existsSync(controlPath)) return;
  let parsed: Json;
  try {
    const raw = JSON.parse(readFileSync(controlPath, "utf8")) as unknown;
    if (typeof raw !== "object" || raw === null || Array.isArray(raw)) return;
    parsed = raw as Json;
  } catch {
    return;
  }
  const pid = parsed.pid;
  if (typeof pid !== "number" || !Number.isInteger(pid) || pid <= 0 || pid === process.pid) return;
  if (!isPidAlive(pid)) return;
  const where = typeof parsed.url === "string" && parsed.url
    ? ` at ${parsed.url}`
    : typeof parsed.port === "number"
      ? ` on port ${parsed.port}`
      : "";
  throw new Error(
    `Another Faraday daemon (PID ${pid}) is already using data folder "${dataDir}"${where}. Stop it before starting a second daemon, or pass a different data folder.`,
  );
}

export async function createFaradayServer(options: ServerOptions): Promise<FaradayServer> {
  const host = options.host ?? "127.0.0.1";
  if (host !== "127.0.0.1" && host !== "localhost" && host !== "::1") {
    throw new Error("The daemon binds to loopback only. Use the remote device flow for other machines.");
  }
  const dataDir = resolve(options.dataDir);
  // The folder is about to hold control.token, so it must already be closed to other accounts
  // before that file, or anything else, is written into it. mkdirSync's mode only applies when it
  // creates the folder, so a pre-existing, looser one (from before this fix) is tightened as well.
  mkdirSync(dataDir, { recursive: true, mode: 0o700 });
  chmodSync(dataDir, 0o700);
  if (!options.allowSharedDataDir) assertDataDirAvailable(dataDir);
  const tokenPath = join(dataDir, "control.token");
  let existingToken: string | undefined;
  if (!options.token && existsSync(tokenPath)) {
    try {
      const value = readFileSync(tokenPath, "utf8").trim();
      if (value) existingToken = value;
    } catch {
      existingToken = undefined;
    }
  }
  const token = options.token ?? existingToken ?? process.env.FARADAY_TOKEN ?? randomBytes(24).toString("hex");
  if (token !== existingToken) {
    writeFileSync(tokenPath, `${token}\n`, { mode: 0o600 });
  }

  const service = new FaradayService({
    dataDir,
    seedSample: options.seedSample,
    workDir: options.workDir,
    startScheduler: options.startScheduler,
    recoverInterrupted: true,
    mcpSpawn: options.mcpSpawn ?? daemonMcpSpawn,
  });
  await service.init();
  // Usage ledger learning from hosted calls: only when FARADAY_SHADOW_ROUTER=1 or FARADAY_PLANS=1.
  attachUsageLearning(service);
  // Benchmark folders from a crashed or killed daemon. Old ones only, so a live benchmark is never touched.
  await sweepBenchTempDirs().catch(() => 0);
  const webDist = options.webDist ?? DEFAULT_WEB_DIST;

  let port = options.port ?? 3210;
  let actualPort = port;
  const allowedHosts = parseAllowedHosts(process.env.FARADAY_ALLOWED_HOSTS);
  const codes = entryCodes();
  const entryLink = (code = codes.issue()): string => `http://${host.includes(":") ? `[${host}]` : host}:${actualPort}/#enter=${code}`;

  const requestListener = async (req: IncomingMessage, res: ServerResponse): Promise<void> => {
    try {
      if (!req.url) return sendError(res, 400, "Missing URL.");
      if (!req.method) return sendError(res, 400, "Missing method.");
      // DNS rebinding guard: a page on another domain can reach 127.0.0.1, but it cannot send a loopback or allowlisted Host.
      if (!isAllowedHost(req.headers.host, allowedHosts)) return sendError(res, 403, "Host not allowed. Open the local URL printed by the daemon.");
      // browser_check renders pages for a model, so it gets nothing of Faraday's own, not even to look at.
      if (req.headers["user-agent"]?.includes(BROWSER_CHECK_AGENT)) return sendError(res, 403, "The page checker cannot open Faraday itself.");
      if (req.headers[BROWSER_MARK] !== undefined) return sendError(res, 403, "Faraday's browser cannot open Faraday itself.");
      const url = new URL(req.url, `http://${host}`);
      const path = url.pathname;
      // One reading of the address for every check and every route below. Anything that could be read two ways stops here.
      if (!isPlainTarget(req.url, path)) return sendError(res, 400, "Bad path.");

      // Static UI and root
      if (!path.startsWith("/api/")) {
        if (req.method !== "GET" && req.method !== "HEAD") {
          res.writeHead(405);
          res.end();
          return;
        }
        const rel = path === "/" ? "index.html" : path.replace(/^\/+/, "");
        const safeRel = normalize(rel);
        if (safeRel.startsWith("..") || safeRel.includes("\0")) {
          sendError(res, 400, "Bad path.");
          return;
        }
        const full = resolve(webDist, safeRel);
        if (!full.startsWith(resolve(webDist)) || !existsSync(full) || !statSync(full).isFile()) {
          // SPA fallback to index for non-asset paths
          if (!extname(rel)) {
            const index = join(webDist, "index.html");
            if (existsSync(index)) return sendPage(res, index, actualPort);
            res.writeHead(503, { "content-type": "text/plain; charset=utf-8" });
            res.end("Faraday UI is not built. Run: cd v2 && npm run build:web\nOr use the faraday launcher, which builds it when missing.\n");
            return;
          }
          sendError(res, 404, "Not found.");
          return;
        }
        if (full === join(webDist, "index.html")) return sendPage(res, full, actualPort);
        res.writeHead(200, {
          "content-type": contentType(full),
          "cache-control": "no-store",
          "x-content-type-options": "nosniff",
          "referrer-policy": "no-referrer",
        });
        res.end(req.method === "HEAD" ? undefined : readFileSync(full));
        return;
      }

      // Trading a one-time code for the key. The caller check is a second lock, for a code that leaked.
      if (path === "/api/enter" && req.method === "POST") {
        if (!mayHaveKey(req.socket)) return sendError(res, 403, NO_KEY);
        const { code } = await readJsonBody(req);
        if (typeof code !== "string" || !codes.redeem(code)) return sendError(res, 401, "That code is wrong, used or too old. Run faraday open for a new one.");
        return sendJson(res, 200, { ok: true, key: token });
      }

      // API auth
      const header = req.headers.authorization;
      const bearer = typeof header === "string" && header.startsWith("Bearer ") ? header.slice(7) : undefined;
      const queryToken = url.searchParams.get("token") ?? undefined;
      const supplied = bearer ?? queryToken ?? (typeof req.headers["x-faraday-token"] === "string" ? req.headers["x-faraday-token"] : undefined);
      // The OpenRouter sign-in callback comes from the browser without the token; its one-time state is the check.
      const openRouterCallback = req.method === "GET" && path === "/api/providers/openrouter/oauth/callback";
      const validDevice = supplied ? service.registry.verifyDeviceToken(supplied) : null;
      if (supplied !== token && !validDevice && !openRouterCallback) {
        sendError(res, 401, "Missing or wrong local token. To let a browser in, run: faraday open");
        return;
      }

      if (path === "/api/enter/code" && req.method === "POST") {
        if (supplied !== token) return sendError(res, 403, "Only this computer can let a new browser in.");
        const code = codes.issue();
        return sendJson(res, 200, { ok: true, code, link: entryLink(code) });
      }

      // Event stream (SSE)
      if (path === "/api/events" && req.method === "GET") {
        const sessionId = url.searchParams.get("sessionId") ?? undefined;
        const since = Number(url.searchParams.get("since") ?? "0") || 0;
        res.writeHead(200, {
          "content-type": "text/event-stream; charset=utf-8",
          "cache-control": "no-store",
          connection: "keep-alive",
          "x-accel-buffering": "no",
        });
        const recent = sessionId ? service.store.listEvents(sessionId, since) : service.store.recentEvents(200).filter((e) => e.seq > since);
        // Without a first byte the page does not learn it is connected until the heartbeat.
        res.write(": connected\n\n");
        for (const event of recent) res.write(`data: ${JSON.stringify(event)}\n\n`);
        // A revoked key must stop hearing things too, also when the command line did the revoking.
        const revoked = () => {
          if (supplied === token || service.registry.verifyDeviceToken(supplied ?? "")) return false;
          res.end();
          return true;
        };
        const unsubscribe = service.subscribe((event) => {
          if (res.writableEnded || revoked()) return;
          if (sessionId && event.sessionId !== sessionId) return;
          res.write(`data: ${JSON.stringify(event)}\n\n`);
        });
        const heartbeat = setInterval(() => {
          if (!res.writableEnded && !revoked()) res.write(": keep-alive\n\n");
        }, 15_000);
        liveStreams.add(res);
        req.on("close", () => {
          liveStreams.delete(res);
          clearInterval(heartbeat);
          unsubscribe();
        });
        return;
      }

      // Routing
      const method = req.method;
      const parts = path.split("/").filter(Boolean); // ["api", ...]

      if (method === "GET" && path === "/api/health") {
        sendJson(res, 200, await service.ops.health());
        return;
      }
      if (method === "GET" && path === "/api/bootstrap") {
        sendJson(res, 200, await service.bootstrap(actualPort));
        return;
      }
      if (method === "GET" && path === "/api/config") {
        sendJson(res, 200, service.config.snapshot());
        return;
      }
      if (method === "POST" && path === "/api/autonomy/stop") {
        const body = await readJsonBody(req);
        if (typeof body.stopped !== "boolean") return sendError(res, 400, "Body must include a boolean stopped field.");
        sendJson(res, 200, service.setAutonomyStopped(body.stopped));
        return;
      }
      if (method === "GET" && path === "/api/audit") {
        sendJson(res, 200, service.store.listAudit(200));
        return;
      }
      if (method === "GET" && path === "/api/grants") {
        sendJson(res, 200, service.store.listGrants());
        return;
      }
      if (method === "GET" && path === "/api/goals") {
        sendJson(res, 200, service.ops.readGoals());
        return;
      }
      if (method === "GET" && path === "/api/learning") {
        sendJson(res, 200, service.memory.learningProposals());
        return;
      }
      if (method === "GET" && path === "/api/helpers") {
        sendJson(res, 200, service.connections.listHelpers());
        return;
      }
      if (path.startsWith("/api/mcp/")) {
        const out = await routeMcp(service, method, path, await readJsonBody(req));
        if (out) sendJson(res, out.status, out.body);
        else sendError(res, 404, `No route for ${method} ${path}.`);
        return;
      }
      // Ledger routes, one check per route so the route snapshot lists each one.
      if (
        (method === "GET" && path === "/api/ledger/pools") ||
        (method === "GET" && path === "/api/ledger/fit-updates") ||
        (method === "POST" && parts[1] === "ledger" && parts[2] === "fit-updates" && parts[3] && parts[4] === "apply" && !parts[5]) ||
        (method === "POST" && parts[1] === "ledger" && parts[2] === "fit-updates" && parts[3] && parts[4] === "dismiss" && !parts[5])
      ) {
        const out = routeLedger(ledgerService(service), method, path);
        if (out) sendJson(res, out.status, out.body);
        else sendError(res, 404, `No route for ${method} ${path}.`);
        return;
      }
      // Picture routes. The file route sends bytes, not JSON.
      if (method === "GET" && parts[1] === "pictures" && parts[2] === "file" && parts[3] && !parts[4]) {
        const bytes = pictureFileBytes(service, parts[3]);
        if (!bytes) return sendError(res, 404, "No such picture.");
        res.writeHead(200, { "content-type": "image/png", "cache-control": "no-store", "x-content-type-options": "nosniff" });
        res.end(bytes);
        return;
      }
      // Choosing a workflow, allowing its nodes and the picture settings are for this computer's own key, not a paired device's.
      if (parts[1] === "pictures" && method === "POST" && parts[2] === "workflow" && supplied !== token) return sendError(res, 403, "Only this computer can change the picture workflow.");
      if (parts[1] === "pictures" && method !== "GET" && parts[2] === "settings" && supplied !== token) return sendError(res, 403, "Only this computer can change the picture settings.");
      if (parts[1] === "pictures" && ((method === "GET" && parts[2] === "status") || (method === "POST" && (parts[2] === "settings" || parts[2] === "stop" || parts[2] === "make" || parts[2] === "workflow" || parts[2] === "test")))) {
        const out = await routePictures(service, method, parts, method === "POST" ? (await readJsonBody(req)) as Record<string, unknown> : {});
        if (out) sendJson(res, out.status, out.body);
        else sendError(res, 404, `No route for ${method} ${path}.`);
        return;
      }
      // Suggestion routes, one check per route so the route snapshot lists each one.
      if (
        (method === "GET" && parts[1] === "suggestions" && !parts[2]) ||
        (method === "GET" && parts[1] === "suggestions" && parts[2] && parts[3] === "draft" && !parts[4]) ||
        (method === "POST" && parts[1] === "suggestions" && parts[2] === "facts" && !parts[3]) ||
        (method === "POST" && parts[1] === "suggestions" && parts[2] === "scan" && !parts[3]) ||
        (method === "POST" && parts[1] === "suggestions" && parts[2] === "auto-drafts" && !parts[3]) ||
        (method === "POST" && parts[1] === "suggestions" && parts[2] === "sources" && !parts[3]) ||
        (method === "POST" && parts[1] === "suggestions" && parts[2] && parts[3] === "accept" && !parts[4]) ||
        (method === "POST" && parts[1] === "suggestions" && parts[2] && parts[3] === "change" && !parts[4]) ||
        (method === "POST" && parts[1] === "suggestions" && parts[2] && parts[3] === "discard" && !parts[4]) ||
        (method === "POST" && parts[1] === "suggestions" && parts[2] && parts[3] === "later" && !parts[4]) ||
        (method === "POST" && parts[1] === "suggestions" && parts[2] && parts[3] === "never" && !parts[4]) ||
        (method === "POST" && parts[1] === "suggestions" && parts[2] && parts[3] === "use" && !parts[4])
      ) {
        const out = await routeSuggestions(service, method, parts, method === "POST" ? await readJsonBody(req) : {});
        if (out) sendJson(res, out.status, out.body);
        else sendError(res, 404, `No route for ${method} ${path}.`);
        return;
      }
      // Plan routes, one check per route so the route snapshot lists each one.
      if (
        (method === "POST" && path === "/api/plans") ||
        (method === "GET" && parts[1] === "plans" && parts[2] && !parts[3]) ||
        (method === "POST" && parts[1] === "plans" && parts[2] && parts[3] === "approve" && !parts[4]) ||
        (method === "POST" && parts[1] === "plans" && parts[2] && parts[3] === "steps" && parts[4] && !parts[5]) ||
        (method === "DELETE" && parts[1] === "plans" && parts[2] && parts[3] === "steps" && parts[4] && !parts[5]) ||
        (method === "POST" && parts[1] === "plans" && parts[2] && parts[3] === "reject" && !parts[4]) ||
        (method === "POST" && parts[1] === "plans" && parts[2] && parts[3] === "cancel" && !parts[4])
      ) {
        const out = await routePlans(service, method, parts, await readJsonBody(req), options.plans);
        if (out) sendJson(res, out.status, out.body);
        else sendError(res, 404, `No route for ${method} ${path}.`);
        return;
      }
      // Virtual desktop routes, one check per route so the route snapshot lists each one.
      if (
        (method === "GET" && path === "/api/desktop/status") ||
        (method === "POST" && path === "/api/desktop/start") ||
        (method === "POST" && path === "/api/desktop/stop") ||
        (method === "POST" && path === "/api/desktop/takeover") ||
        (method === "PUT" && path === "/api/desktop/settings")
      ) {
        const out = await routeDesktop(service, method, path, await readJsonBody(req), options.desktop);
        if (out) sendJson(res, out.status, out.body);
        else sendError(res, 404, `No route for ${method} ${path}.`);
        return;
      }
      if (path.startsWith("/api/providers/")) {
        const out = await routeProviders(service, method, path, await readJsonBody(req), { origin: formatHttpOrigin(host, actualPort), query: url.searchParams });
        if (out?.redirect) {
          res.writeHead(302, { location: out.redirect, "cache-control": "no-store" });
          res.end();
        } else if (out) sendJson(res, out.status, out.body);
        else sendError(res, 404, `No route for ${method} ${path}.`);
        return;
      }
      // The link button installs programs and opens sign-in windows, so only the owner's own browser may press it: not a
      // paired device, and nothing Faraday started. No model tool leads here.
      if (parts[1] === "link") {
        if (method === "POST" && (supplied !== token || !mayHaveKey(req.socket))) return sendError(res, 403, "Only this computer can link these.");
        try {
          const out = routeLink(service, method, parts, method === "POST" ? await readJsonBody(req) : {});
          if (out) return sendJson(res, 200, out);
          return sendError(res, 404, `No route for ${method} ${path}.`);
        } catch (error) {
          return sendError(res, error instanceof RequestError ? error.status : 400, error instanceof Error ? error.message : String(error));
        }
      }
      if (method === "GET" && path === "/api/connections") {
        sendJson(res, 200, service.connections.connections());
        return;
      }
      if (method === "POST" && (path === "/api/connections/check" || path === "/api/connections/install")) {
        const body = await readJsonBody(req);
        try {
          if (path === "/api/connections/check") {
            sendJson(res, 200, await service.connections.checkConnection(String(body.id ?? "")));
          } else {
            const platform = typeof body.platform === "string" ? body.platform : process.platform;
            sendJson(res, 200, service.connections.connectionInstallPlan(String(body.id ?? ""), platform));
          }
        } catch (error) {
          sendError(res, error instanceof RequestError ? error.status : 400, error instanceof Error ? error.message : String(error));
        }
        return;
      }
      if (method === "GET" && path === "/api/connectors") {
        sendJson(res, 200, service.registry.listConnectors());
        return;
      }

      // Workspaces
      if (method === "POST" && path === "/api/workspaces") {
        const body = await readJsonBody(req);
        const workspace = service.sessions.addWorkspace({
          path: String(body.path ?? ""),
          name: typeof body.name === "string" ? body.name : undefined,
          private: body.private === true,
          create: body.create === true,
        });
        sendJson(res, 200, workspace);
        return;
      }
      // Owner terminal: sandboxed only. Refused with 503 when bubblewrap is not proven.
      if (parts[1] === "workspaces" && parts[2] && parts[3] === "terminal" && !parts[4] && method === "POST") {
        const body = await readJsonBody(req);
        if (typeof body.command !== "string" || !body.command.trim()) return sendError(res, 400, "Body must include a non-empty command string.");
        if (body.command.length > 4000) return sendError(res, 400, "Command is too long (4000 characters at most).");
        if (!service.store.getWorkspace(parts[2])) return sendError(res, 404, "Workspace not found.");
        try {
          const timeoutMs = typeof body.timeoutMs === "number" ? body.timeoutMs : undefined;
          sendJson(res, 200, await service.sessions.runOwnerCommand(parts[2], body.command, timeoutMs));
        } catch (error) {
          if (error instanceof SandboxUnavailableError) return sendError(res, 503, error.message);
          throw error;
        }
        return;
      }
      if (parts[1] === "workspaces" && parts[2] && method === "PATCH") {
        const body = await readJsonBody(req);
        const workspace = service.sessions.setWorkspacePrivate(parts[2], Boolean(body.private));
        sendJson(res, 200, workspace);
        return;
      }

      if (parts[1] === "workspaces" && parts[2] && !parts[3] && method === "DELETE") {
        if (!service.store.getWorkspace(parts[2])) return sendError(res, 404, "Workspace not found.");
        try {
          sendJson(res, 200, service.sessions.removeWorkspace(parts[2]));
        } catch (error) {
          sendError(res, 409, error instanceof Error ? error.message : String(error));
        }
        return;
      }

      // Workspace files (read-only, Files panel). Paths are checked against the real workspace root.
      if (parts[1] === "workspaces" && parts[2] && parts[3] && method === "GET") {
        const workspace = service.store.getWorkspace(parts[2]);
        if (!workspace) return sendError(res, 404, "Workspace not found.");
        try {
          if (parts[3] === "tree") {
            sendJson(res, 200, listWorkspaceTree(workspace.path, url.searchParams.get("path") ?? ""));
            return;
          }
          if (parts[3] === "file") {
            sendJson(res, 200, readWorkspaceFile(workspace.path, url.searchParams.get("path") ?? ""));
            return;
          }
          if (parts[3] === "info") {
            sendJson(res, 200, { id: workspace.id, branch: readGitBranch(workspace.path) ?? null, isGit: workspace.isGit });
            return;
          }
        } catch (error) {
          if (error instanceof WorkspacePathError) return sendError(res, error.status, error.message);
          return sendError(res, 404, "Not found.");
        }
      }

      // Attached files. The body of an upload is the file itself.
      if (method === "POST" && path === "/api/attachments") {
        const out = await routeAttachments(service, req, url);
        sendJson(res, out.status, out.body);
        return;
      }
      if (method === "GET" && path === "/api/attachments/can-see") {
        const asked = url.searchParams.get("route");
        const workspaceId = url.searchParams.get("workspaceId") ?? "";
        sendJson(res, 200, await whoAnswers(service, isRouteName(asked) ? (asked as RouteName) : undefined, workspaceId));
        return;
      }
      if (parts[1] === "attachments" && parts[2] && !parts[3] && method === "DELETE") {
        if (!removeAttachment(service.dataDir, parts[2])) return sendError(res, 404, "That file is already gone.");
        sendJson(res, 200, { ok: true });
        return;
      }

      // Sessions
      if (method === "POST" && path === "/api/sessions") {
        const body = await readJsonBody(req);
        const session = service.sessions.createSession(String(body.workspaceId ?? ""), typeof body.title === "string" ? body.title : undefined);
        sendJson(res, 200, session);
        return;
      }
      if (parts[1] === "sessions" && parts[2] && !parts[3] && method === "GET") {
        const session = service.sessions.getSession(parts[2]);
        if (!session) return sendError(res, 404, "Session not found.");
        const planId = latestPlanIdForSession(service, session.id, options.plans);
        sendJson(res, 200, {
          session,
          events: service.store.listEvents(session.id),
          runs: service.store.listSessionRuns(session.id),
          artifacts: service.store.listArtifacts(session.id),
          checks: service.store.listChecks(session.id),
          attachments: sessionAttachments(service.dataDir, session.id).map((file) => file.id),
          approvals: service.store.listApprovals(undefined, 100).filter((a) => a.sessionId === session.id),
          questions: service.store.listQuestions(100).filter((q) => q.sessionId === session.id),
          ...(planId ? { planId } : {}),
        });
        return;
      }
      if (parts[1] === "sessions" && parts[2] && !parts[3] && method === "PATCH") {
        const body = await readJsonBody(req);
        try {
          sendJson(res, 200, service.sessions.renameSession(parts[2], String(body.title ?? "")));
        } catch (error) {
          return sendError(res, 400, error instanceof Error ? error.message : String(error));
        }
        return;
      }
      if (parts[1] === "sessions" && parts[2] && !parts[3] && method === "DELETE") {
        // Asked for by name, so that tidying up an empty chat can never remove one with something in it.
        if (url.searchParams.get("everything") === "1") {
          const kept = deletePrivateChat(service, parts[2], renderingFor.has(parts[2]));
          if (kept) return sendError(res, kept.status, kept.error);
          sendJson(res, 200, { ok: true });
          return;
        }
        const result = service.sessions.discardEmptySession(parts[2]);
        if (result === "missing") return sendError(res, 404, "Session not found.");
        if (result === "not-empty") return sendError(res, 409, "This session has activity, so it was kept.");
        sendJson(res, 200, { ok: true });
        return;
      }
      if (parts[1] === "sessions" && parts[2] && parts[3] === "messages" && method === "POST") {
        const body = await readJsonBody(req);
        const session = service.sessions.getSession(parts[2]);
        if (!session) return sendError(res, 404, "Session not found.");
        const access = service.runDefaults({ access: isAccessMode(body.access) ? (body.access as AccessMode) : undefined }).access;
        if (access === "full" && body.confirmFull !== FULL_ACCESS_PHRASE) {
          return sendError(res, 400, `Type exactly "${FULL_ACCESS_PHRASE}" to use Full access.`);
        }
        const request: RunRequest = {
          text: String(body.text ?? ""),
          mode: isRunMode(body.mode) ? (body.mode as RunMode) : undefined,
          access,
          confirmFull: typeof body.confirmFull === "string" ? body.confirmFull : undefined,
          route: isRouteName(body.route) ? (body.route as RouteName) : undefined,
          skills: Array.isArray(body.skills) ? (body.skills as string[]) : undefined,
          allowDemo: body.allowDemo === true,
          attachments: Array.isArray(body.attachments) ? body.attachments.filter((id): id is string => typeof id === "string") : undefined,
        };
        // Asked before the message is stored, so choosing a model first leaves no failed run behind.
        const route = service.runDefaults({ route: request.route }).route;
        const inPrivate = route === "private" || service.store.getWorkspace(session.workspaceId)?.private === true;
        if (request.text.trim() && !service.setup.benchRunning() && service.gateway.isUnaskedDemo(await service.gateway.resolve(route, inPrivate), request.allowDemo)) return sendError(res, 409, NO_MODEL_MESSAGE);
        const refused = request.attachments?.length ? await refuseAttachments(service, session, request) : null;
        if (refused) return sendError(res, refused.status, refused.message);
        const handle = service.runControl.startTurn(session.id, request);
        sendJson(res, 202, handle);
        return;
      }

      // Approvals
      if (parts[1] === "approvals" && parts[2] && method === "POST") {
        const body = await readJsonBody(req);
        const decision = body.decision;
        if (decision !== "once" && decision !== "session" && decision !== "project" && decision !== "deny") {
          return sendError(res, 400, "Decision must be once, session, project or deny.");
        }
        const approved = service.runControl.decideApproval(parts[2], decision);
        sendJson(res, 200, { ok: true, approved });
        return;
      }

      // Runs
      if (parts[1] === "runs" && parts[2] && parts[3] === "cancel" && method === "POST") {
        service.runControl.cancelRun(parts[2]);
        sendJson(res, 200, { ok: true, runId: parts[2] });
        return;
      }
      if (parts[1] === "runs" && parts[2] && parts[3] === "revert" && method === "POST") {
        const body = await readJsonBody(req);
        const result = service.runControl.revertRun(parts[2], { force: body.force === true });
        sendJson(res, 200, result);
        return;
      }

      // Preferences, privacy and routes
      // The browser's switches and window belong to the owner at this computer, not to a paired device.
      if (path === "/api/browser" || path === "/api/browser/open") {
        if (method === "GET" && path === "/api/browser") return sendJson(res, 200, { ok: true, browser: service.browser.status() });
        if (supplied !== token) return sendError(res, 403, "Only this computer can change the browser.");
        if (method === "PUT" && path === "/api/browser") {
          const body = await readJsonBody(req);
          const patch: { enabled?: boolean; preview?: boolean } = {};
          if (typeof body.enabled === "boolean") patch.enabled = body.enabled;
          if (typeof body.preview === "boolean") patch.preview = body.preview;
          return sendJson(res, 200, { ok: true, browser: await service.browser.set(patch) });
        }
        if (method === "POST" && path === "/api/browser/open") {
          await service.browser.openWindow();
          return sendJson(res, 200, { ok: true });
        }
      }

      if (method === "PUT" && path === "/api/preferences") {
        const body = await readJsonBody(req);
        const patch = (typeof body.patch === "object" && body.patch !== null ? body.patch : body) as Record<string, unknown>;
        const clean: Record<string, unknown> = {};
        if (patch.depth) clean.depth = patch.depth;
        if (patch.access) clean.access = patch.access;
        if (patch.route) clean.route = patch.route;
        if (patch.theme) clean.theme = patch.theme;
        if (typeof patch.reducedMotion === "boolean") clean.reducedMotion = patch.reducedMotion;
        if (typeof patch.tutor === "boolean") clean.tutor = patch.tutor;
        if (patch.companion) clean.companion = patch.companion;
        const prefs = service.updatePreferences(clean, typeof body.confirmFull === "string" ? body.confirmFull : undefined);
        sendJson(res, 200, prefs);
        return;
      }
      if (method === "PUT" && path === "/api/privacy") {
        const body = await readJsonBody(req);
        service.updatePrivacy({
          checks: typeof body.checks === "boolean" ? body.checks : undefined,
          privateProjects: Array.isArray(body.privateProjects) ? (body.privateProjects as string[]) : undefined,
          keywords: Array.isArray(body.keywords) ? (body.keywords as string[]) : undefined,
        });
        sendJson(res, 200, service.config.config.privacy);
        return;
      }
      if (method === "PUT" && path === "/api/route") {
        const body = await readJsonBody(req);
        if (!isRouteName(body.route)) return sendError(res, 400, "Unknown route.");
        service.setWorkspaceRoute(body.route as RouteName);
        sendJson(res, 200, service.config.config.preferences);
        return;
      }
      if (method === "PUT" && path === "/api/harness") {
        const body = await readJsonBody(req);
        // Patch-less bodies carry the fields at the top level; drop the confirmation phrase before validating.
        const { confirmFull: _confirm, ...flatPatch } = body;
        const patch = (typeof body.patch === "object" && body.patch !== null ? body.patch : flatPatch) as Record<string, unknown>;
        sendJson(res, 200, service.updateHarness(patch, typeof body.confirmFull === "string" ? body.confirmFull : undefined));
        return;
      }

      // Local models, search, benchmark and monitor
      if (method === "GET" && path === "/api/models/local") {
        sendJson(res, 200, await service.connections.listLocalModels());
        return;
      }
      if (method === "PUT" && path === "/api/models/local") {
        const body = await readJsonBody(req);
        const patch: Record<string, unknown> = {};
        if (typeof body.localModel === "string") patch.localModel = body.localModel;
        if (typeof body.ollamaUrl === "string") patch.ollamaUrl = body.ollamaUrl;
        if (typeof body.localThinking === "object" && body.localThinking !== null) patch.localThinking = body.localThinking;
        if (typeof body.fastEngine === "object" && body.fastEngine !== null) patch.fastEngine = body.fastEngine;
        if (typeof body.localContextWindow === "number") patch.localContextWindow = body.localContextWindow;
        if (typeof body.localTimeoutMs === "number") patch.localTimeoutMs = body.localTimeoutMs;
        sendJson(res, 200, await service.connections.setLocalModel(patch));
        return;
      }
      if (method === "POST" && path === "/api/models/test-local") {
        const body = await readJsonBody(req);
        sendJson(res, 200, await service.connections.testLocalModel(typeof body.model === "string" ? body.model : undefined));
        return;
      }
      if (method === "PUT" && path === "/api/search") {
        const body = await readJsonBody(req);
        const next = service.config.updateSearch({
          provider: body.provider === "duckduckgo" || body.provider === "searxng" || body.provider === "none" ? body.provider : undefined,
          endpoint: typeof body.endpoint === "string" ? body.endpoint : undefined,
        });
        service.audit("search.update", `Web search provider set to ${next.provider}`, {});
        sendJson(res, 200, next);
        return;
      }
      // Setup wizard: machine, models, benchmark job, Hugging Face discovery and downloads
      if (path === "/api/setup" || path.startsWith("/api/setup/")) {
        try {
          const body = method === "POST" ? await readJsonBody(req) : {};
          const text = (value: unknown): string => (typeof value === "string" ? value : "");
          if (method === "GET" && path === "/api/setup") return sendJson(res, 200, await service.setup.state());
          if (method === "POST" && path === "/api/setup/bench") {
            const models = Array.isArray(body.models) ? body.models.filter((m): m is string => typeof m === "string") : [];
            return sendJson(res, 200, await service.setup.startBench({ models, mode: body.mode as "quick" | "full", fresh: body.fresh === true }));
          }
          if (method === "POST" && path === "/api/setup/bench/cancel") return sendJson(res, 200, service.setup.cancelBench());
          if (method === "POST" && path === "/api/setup/discover") return sendJson(res, 200, await service.setup.discover());
          if (method === "POST" && path === "/api/setup/pull") return sendJson(res, 200, body.starter ? await service.setup.startStarter(text(body.starter)) : await service.setup.startPull({ repo: text(body.repo), quant: text(body.quant) }));
          if (method === "POST" && path === "/api/setup/pull/cancel") return sendJson(res, 200, service.setup.cancelPull());
          if (method === "POST" && path === "/api/setup/dismiss") return sendJson(res, 200, service.setup.dismiss());
          return sendError(res, 404, "Unknown setup route.");
        } catch (error) {
          return sendError(res, error instanceof RequestError ? error.status : 500, error instanceof Error ? error.message : String(error));
        }
      }

      if (method === "GET" && path === "/api/benchmarks") {
        sendJson(res, 200, service.store.listBenchmarks(30));
        return;
      }
      if (method === "POST" && path === "/api/benchmarks/run") {
        const body = await readJsonBody(req);
        const report = await service.ops.runBenchmark({
          model: typeof body.model === "string" && body.model.trim() ? body.model : undefined,
          includeUi: body.includeUi === true,
          analyze: body.analyze === true,
          liveHelpers: body.liveHelpers === true,
        });
        sendJson(res, 200, report);
        return;
      }
      if (method === "POST" && path === "/api/monitor/run") {
        const body = await readJsonBody(req);
        const result = await service.ops.runMonitor({ includeUi: body.includeUi === true, analyze: body.analyze === true });
        sendJson(res, 200, result);
        return;
      }
      if (method === "POST" && path === "/api/monitor/install") {
        const body = await readJsonBody(req);
        sendJson(res, 200, service.ops.installMonitorJob(body.schedule));
        return;
      }
      if (parts[1] === "questions" && parts[2] && parts[3] === "answer" && method === "POST") {
        const body = await readJsonBody(req);
        sendJson(res, 200, service.runControl.answerQuestion(parts[2], String(body.answer ?? "")));
        return;
      }

      // Passports, helpers, fence, sandbox
      if (method === "POST" && path === "/api/passports/refresh") {
        const passports = await service.connections.refreshPassports(true);
        service.audit("passports.refresh", `Refreshed ${passports.length} capability passport(s)`, {});
        sendJson(res, 200, passports);
        return;
      }
      // Handing a job to an online helper: the offer for a chat, and the owner's yes to it.
      if (parts[1] === "handoff" && parts[2] && method === "GET") {
        sendJson(res, 200, await handoffOffer(service, parts[2], { asked: url.searchParams.get("asked") === "1" }));
        return;
      }
      if (parts[1] === "handoff" && !parts[2] && method === "POST") {
        const body = await readJsonBody(req);
        sendJson(res, 200, await startHandoff(service, {
          sessionId: String(body.sessionId ?? ""),
          runId: String(body.runId ?? ""),
          helperId: String(body.helperId ?? ""),
          prompt: String(body.prompt ?? ""),
          confined: body.confined === true,
        }));
        return;
      }
      if (parts[1] === "helpers" && parts[2] && parts[3] === "prove" && method === "POST") {
        sendJson(res, 200, await service.connections.proveHelperReview(parts[2]));
        return;
      }
      if (parts[1] === "helpers" && parts[2] && parts[3] === "delegate" && method === "POST") {
        const body = await readJsonBody(req);
        const result = await service.subagents.delegateDirect({
          workspaceId: String(body.workspaceId ?? ""),
          helperId: parts[2],
          prompt: String(body.prompt ?? ""),
          mode: typeof body.mode === "string" ? body.mode : undefined,
        });
        sendJson(res, 200, result);
        return;
      }
      if (method === "POST" && path === "/api/fence/check") {
        const body = await readJsonBody(req);
        const result = checkOutbound(policyOf(service.config.config.privacy), { text: String(body.text ?? "") });
        sendJson(res, 200, result);
        return;
      }
      if (method === "POST" && path === "/api/fence/prove") {
        const canaries = fenceCanaryResults(policyOf(service.config.config.privacy));
        await service.connections.refreshPassports(false);
        service.audit("fence.prove", `Privacy checks safety test: ${canaries.filter((c) => c.ok).length}/${canaries.length} passed`, {});
        sendJson(res, 200, { ok: canaries.every((c) => c.ok), canaries });
        return;
      }
      if (method === "POST" && path === "/api/sandbox/prove") {
        const sandbox = await probeSandbox(true);
        await service.connections.refreshPassports(true);
        service.audit("sandbox.prove", sandbox.detail, {});
        sendJson(res, 200, sandbox);
        return;
      }

      // Facts
      if (method === "POST" && path === "/api/facts") {
        const body = await readJsonBody(req);
        const fact = service.addFact({
          text: String(body.text ?? ""),
          scope: typeof body.scope === "string" ? (body.scope as never) : undefined,
          source: typeof body.source === "string" ? body.source : "owner",
        });
        sendJson(res, 200, fact);
        return;
      }
      // Sharing a fact with online models is for this computer's own key, not a paired device's.
      if (parts[1] === "facts" && parts[2] && method === "PATCH") {
        if (supplied !== token) return sendError(res, 403, "Only this computer can change what online models are given.");
        const shared = (await readJsonBody(req)).shared;
        if (typeof shared !== "boolean") return sendError(res, 400, '"shared" must be true or false.');
        const fact = service.shareFact(parts[2], shared);
        if (fact) sendJson(res, 200, fact);
        else sendError(res, 404, "That fact was not found.");
        return;
      }
      if (parts[1] === "facts" && parts[2] && method === "DELETE") {
        sendJson(res, 200, { ok: service.deleteFact(parts[2]) });
        return;
      }
      if (method === "POST" && path === "/api/memory/export") {
        sendJson(res, 200, service.memory.exportAll());
        return;
      }

      // Knowledge
      if (method === "POST" && path === "/api/knowledge") {
        const body = await readJsonBody(req);
        sendJson(res, 200, service.memory.addKnowledge({ title: String(body.title ?? ""), body: String(body.body ?? ""), source: typeof body.source === "string" ? body.source : "owner" }));
        return;
      }
      if (parts[1] === "knowledge" && parts[2] && method === "DELETE") {
        sendJson(res, 200, { ok: service.deleteKnowledge(parts[2]) });
        return;
      }

      // Skills
      if (method === "POST" && path === "/api/skills") {
        const body = await readJsonBody(req);
        sendJson(res, 200, service.skills.createSkill({
          name: String(body.name ?? ""),
          description: String(body.description ?? ""),
          body: String(body.body ?? ""),
          appliesTo: typeof body.appliesTo === "object" && body.appliesTo !== null ? (body.appliesTo as never) : undefined,
          autoLoad: typeof body.autoLoad === "boolean" ? body.autoLoad : undefined,
        }));
        return;
      }
      if (method === "POST" && path === "/api/skills/import") {
        const body = await readJsonBody(req);
        sendJson(res, 200, service.skills.importSkill(String(body.markdown ?? "")));
        return;
      }
      if (parts[1] === "skills" && parts[2] && parts[3] === "export" && method === "GET") {
        sendJson(res, 200, { markdown: service.skills.exportSkill(parts[2]) });
        return;
      }
      if (parts[1] === "skills" && parts[2] && !parts[3] && method === "PATCH") {
        const body = await readJsonBody(req);
        sendJson(res, 200, service.skills.updateSkill(parts[2], {
          description: typeof body.description === "string" ? body.description : undefined,
          body: typeof body.body === "string" ? body.body : undefined,
          enabled: typeof body.enabled === "boolean" ? body.enabled : undefined,
          autoLoad: typeof body.autoLoad === "boolean" ? body.autoLoad : undefined,
          appliesTo: body.appliesTo !== undefined ? (body.appliesTo as never) : undefined,
        }));
        return;
      }
      if (parts[1] === "skills" && parts[2] && parts[3] && method === "POST") {
        const action = parts[3];
        if (action === "test") sendJson(res, 200, service.skills.testSkill(parts[2]));
        else if (action === "activate") sendJson(res, 200, service.skills.activateSkill(parts[2]));
        else if (action === "retire") sendJson(res, 200, service.skills.retireSkill(parts[2]));
        else sendError(res, 404, "Unknown skill action.");
        return;
      }

      // Jobs
      if (method === "POST" && path === "/api/jobs") {
        const body = await readJsonBody(req);
        const job = service.scheduler.createJob({
          title: String(body.title ?? ""),
          prompt: String(body.prompt ?? ""),
          workspaceId: typeof body.workspaceId === "string" ? body.workspaceId : undefined,
          schedule: body.schedule,
          access: isAccessMode(body.access) ? (body.access as AccessMode) : undefined,
          confirmFull: typeof body.confirmFull === "string" ? body.confirmFull : undefined,
          route: isRouteName(body.route) ? (body.route as RouteName) : undefined,
          mode: isRunMode(body.mode) ? (body.mode as RunMode) : undefined,
        });
        sendJson(res, 200, job);
        return;
      }
      if (parts[1] === "jobs" && parts[2] && method === "PATCH") {
        const body = await readJsonBody(req);
        const patch: Record<string, unknown> = {};
        if (typeof body.title === "string") patch.title = body.title;
        if (typeof body.prompt === "string") patch.prompt = body.prompt;
        if (typeof body.enabled === "boolean") patch.enabled = body.enabled;
        if (body.seen === true) patch.lastStatus = "seen";
        if (body.schedule !== undefined) patch.schedule = body.schedule;
        if (isAccessMode(body.access)) patch.access = body.access;
        if (isRouteName(body.route)) patch.route = body.route;
        if (isRunMode(body.mode)) patch.mode = body.mode;
        sendJson(res, 200, service.scheduler.updateJob(parts[2], patch, typeof body.confirmFull === "string" ? body.confirmFull : undefined));
        return;
      }
      if (parts[1] === "jobs" && parts[2] && method === "DELETE") {
        sendJson(res, 200, { ok: service.scheduler.deleteJob(parts[2]) });
        return;
      }
      if (parts[1] === "jobs" && parts[2] && parts[3] === "run" && method === "POST") {
        sendJson(res, 202, service.scheduler.runJobNow(parts[2]));
        return;
      }

      // Missions and loops (durable runners)
      if (method === "POST" && path === "/api/runners") {
        const body = await readJsonBody(req);
        sendJson(res, 200, service.registry.createRunner({
          kind: body.kind === "loop" ? "loop" : "mission",
          title: typeof body.title === "string" ? body.title : undefined,
          objective: String(body.objective ?? ""),
          workspaceId: typeof body.workspaceId === "string" ? body.workspaceId : undefined,
          mode: isRunMode(body.mode) ? (body.mode as RunMode) : undefined,
          access: isAccessMode(body.access) ? (body.access as AccessMode) : undefined,
          confirmFull: typeof body.confirmFull === "string" ? body.confirmFull : undefined,
          route: isRouteName(body.route) ? (body.route as RouteName) : undefined,
          skills: Array.isArray(body.skills) ? (body.skills as string[]) : undefined,
          helperId: typeof body.helperId === "string" ? body.helperId : undefined,
          maxTurns: typeof body.maxTurns === "number" ? body.maxTurns : undefined,
          maxMinutes: typeof body.maxMinutes === "number" ? body.maxMinutes : undefined,
          checkinSeconds: typeof body.checkinSeconds === "number" ? body.checkinSeconds : undefined,
          maxIterations: typeof body.maxIterations === "number" ? body.maxIterations : undefined,
          exitCondition: typeof body.exitCondition === "string" ? body.exitCondition : undefined,
          schedule: body.schedule,
          budgetTokens: typeof body.budgetTokens === "number" ? body.budgetTokens : undefined,
          budgetUsd: typeof body.budgetUsd === "number" ? body.budgetUsd : undefined,
        }));
        return;
      }
      if (parts[1] === "runners" && parts[2] && parts[3] && method === "POST") {
        const action = parts[3];
        if (action === "start") sendJson(res, 200, service.registry.startRunner(parts[2]));
        else if (action === "pause") sendJson(res, 200, service.registry.pauseRunner(parts[2]));
        else if (action === "resume") sendJson(res, 200, service.registry.resumeRunner(parts[2]));
        else if (action === "stop") sendJson(res, 200, service.registry.stopRunner(parts[2]));
        else if (action === "steer") {
          const body = await readJsonBody(req);
          sendJson(res, 200, service.registry.steerRunner(parts[2], String(body.note ?? "")));
        } else sendError(res, 404, "Unknown runner action.");
        return;
      }
      if (parts[1] === "runners" && parts[2] && !parts[3] && method === "DELETE") {
        sendJson(res, 200, { ok: service.registry.deleteRunner(parts[2]) });
        return;
      }

      // Parallel helper lanes and merge queue
      if (method === "POST" && path === "/api/lanes") {
        const body = await readJsonBody(req);
        sendJson(res, 200, service.registry.startLane({
          helperId: String(body.helperId ?? ""),
          prompt: String(body.prompt ?? ""),
          workspaceId: String(body.workspaceId ?? ""),
          mode: typeof body.mode === "string" ? body.mode : undefined,
          title: typeof body.title === "string" ? body.title : undefined,
        }));
        return;
      }
      if (method === "POST" && path === "/api/lanes/run") {
        const body = await readJsonBody(req);
        const inputs = Array.isArray(body.lanes) ? (body.lanes as Array<Record<string, unknown>>) : [];
        const lanes = await service.registry.runLanes(inputs.map((item) => ({
          helperId: String(item.helperId ?? ""),
          prompt: String(item.prompt ?? ""),
          workspaceId: String(item.workspaceId ?? body.workspaceId ?? ""),
          mode: typeof item.mode === "string" ? item.mode : typeof body.mode === "string" ? body.mode : undefined,
          title: typeof item.title === "string" ? item.title : undefined,
        })));
        sendJson(res, 200, lanes);
        return;
      }
      if (parts[1] === "lanes" && parts[2] && parts[3] === "merge" && method === "POST") {
        sendJson(res, 200, service.registry.mergeLane(parts[2]));
        return;
      }
      if (parts[1] === "lanes" && parts[2] && parts[3] === "reject" && method === "POST") {
        sendJson(res, 200, service.registry.rejectLane(parts[2]));
        return;
      }
      if (parts[1] === "lanes" && parts[2] && parts[3] === "revert" && method === "POST") {
        const body = await readJsonBody(req);
        sendJson(res, 200, service.registry.revertLane(parts[2], { force: body.force === true }));
        return;
      }

      // Wrapped apps: manifests, grants, handoffs and proof
      if (parts[1] === "apps" && parts[2] && parts[3] === "grant" && method === "POST") {
        const body = await readJsonBody(req);
        sendJson(res, 200, service.apps.grantWrappedApp(parts[2], Array.isArray(body.actions) ? (body.actions as string[]) : undefined, typeof body.minutes === "number" ? body.minutes : undefined));
        return;
      }
      if (parts[1] === "apps" && parts[2] === "grants" && parts[3] && method === "DELETE") {
        sendJson(res, 200, { ok: true, grant: service.apps.revokeWrappedAppGrant(parts[3]) });
        return;
      }
      if (parts[1] === "apps" && parts[2] && parts[3] === "handoff" && method === "POST") {
        const body = await readJsonBody(req);
        sendJson(res, 200, service.apps.handoffWrappedApp(parts[2], { url: typeof body.url === "string" ? body.url : undefined, command: typeof body.command === "string" ? body.command : undefined, open: body.open === false ? false : undefined }));
        return;
      }
      if (parts[1] === "apps" && parts[2] === "handoffs" && parts[3] && parts[4] === "input" && method === "POST") {
        const body = await readJsonBody(req);
        sendJson(res, 200, service.inputHandoff(parts[3], String(body.text ?? "")));
        return;
      }
      if (parts[1] === "apps" && parts[2] === "handoffs" && parts[3] && parts[4] === "resize" && method === "POST") {
        const body = await readJsonBody(req);
        sendJson(res, 200, service.apps.resizeHandoff(parts[3], Number(body.cols), Number(body.rows)));
        return;
      }
      if (parts[1] === "apps" && parts[2] === "handoffs" && parts[3] && parts[4] === "close" && method === "POST") {
        sendJson(res, 200, service.apps.closeHandoff(parts[3]));
        return;
      }
      // Wrapped windows (Freebuff, DeepAI Code): a plain shell the owner types into. Faraday only reads it.
      if (parts[1] === "apps" && parts[2] && parts[3] === "window" && !parts[4] && method === "POST") {
        const body = await readJsonBody(req);
        sendJson(res, 200, service.apps.openWrappedWindow(parts[2], {
          workspaceId: typeof body.workspaceId === "string" ? body.workspaceId : undefined,
          cwd: typeof body.cwd === "string" ? body.cwd : undefined,
        }));
        return;
      }
      if (parts[1] === "apps" && parts[2] && parts[3] === "windows" && !parts[4] && method === "GET") {
        sendJson(res, 200, { windows: service.apps.listWrappedWindows(parts[2]) });
        return;
      }
      if (parts[1] === "apps" && parts[2] === "handoffs" && parts[3] && parts[4] === "reopen" && method === "POST") {
        sendJson(res, 200, service.apps.reopenWrappedWindow(parts[3]));
        return;
      }
      if (parts[1] === "apps" && parts[2] === "handoffs" && parts[3] && parts[4] === "output" && method === "GET") {
        sendJson(res, 200, service.apps.readWrappedWindow(parts[3], Number(url.searchParams.get("since") ?? "0") || 0, Number(url.searchParams.get("rawSince") ?? "0") || 0));
        return;
      }
      if (parts[1] === "apps" && parts[2] === "handoffs" && parts[3] && parts[4] === "files" && method === "GET") {
        sendJson(res, 200, { files: service.apps.wrappedWindowFiles(parts[3]) });
        return;
      }
      if (parts[1] === "apps" && parts[2] === "handoffs" && parts[3] && parts[4] === "prompt" && method === "POST") {
        const body = await readJsonBody(req);
        sendJson(res, 200, service.apps.buildWrappedWindowPrompt(parts[3], {
          title: typeof body.title === "string" ? body.title : undefined,
          task: typeof body.task === "string" ? body.task : undefined,
          files: Array.isArray(body.files) ? body.files.filter((file: unknown): file is string => typeof file === "string") : undefined,
          constraints: Array.isArray(body.constraints) ? body.constraints.filter((line: unknown): line is string => typeof line === "string") : undefined,
        }));
        return;
      }
      if (parts[1] === "apps" && parts[2] === "handoffs" && parts[3] && parts[4] === "copied" && method === "POST") {
        const body = await readJsonBody(req);
        sendJson(res, 200, service.apps.recordWrappedPromptCopied(parts[3], body.format === "plain" ? "plain" : "markdown"));
        return;
      }
      if (parts[1] === "apps" && parts[2] && parts[3] === "prove" && method === "POST") {
        sendJson(res, 200, await service.apps.proveWrappedApp(parts[2]));
        return;
      }

      // Outbox
      if (method === "POST" && path === "/api/outbox") {
        const body = await readJsonBody(req);
        sendJson(res, 200, service.createDraft({ to: String(body.to ?? ""), subject: String(body.subject ?? ""), body: String(body.body ?? "") }));
        return;
      }
      if (parts[1] === "outbox" && parts[2] && parts[3] === "send" && method === "POST") {
        const body = await readJsonBody(req);
        sendJson(res, 200, service.sendDraft(parts[2], String(body.confirm ?? "")));
        return;
      }
      if (parts[1] === "outbox" && parts[2] && method === "DELETE") {
        sendJson(res, 200, { ok: service.deleteDraft(parts[2]) });
        return;
      }

      // Packs, connectors, devices
      if (parts[1] === "packs" && parts[2] && parts[3] === "toggle" && method === "POST") {
        const body = await readJsonBody(req);
        sendJson(res, 200, service.connections.togglePack(parts[2], Boolean(body.enabled)));
        return;
      }
      if (parts[1] === "connectors" && parts[2] && parts[3] === "toggle" && method === "POST") {
        const body = await readJsonBody(req);
        sendJson(res, 200, service.registry.toggleConnector(parts[2], Boolean(body.enabled)));
        return;
      }
      if (method === "POST" && path === "/api/connectors") {
        const body = await readJsonBody(req);
        const kind = body.kind;
        if (kind !== "mcp" && kind !== "account" && kind !== "channel" && kind !== "web-helper" && kind !== "share") {
          return sendError(res, 400, "Unknown connector kind.");
        }
        sendJson(res, 200, service.registry.addConnector({ name: String(body.name ?? ""), kind, note: typeof body.note === "string" ? body.note : undefined }));
        return;
      }
      // Or a paired device could make itself a second key and outlive its own removal.
      if (parts[1] === "devices" && method !== "GET" && supplied !== token) return sendError(res, 403, "Only this computer can pair or revoke devices.");
      if (method === "POST" && path === "/api/devices/pair") {
        const body = await readJsonBody(req);
        const kind = body.kind === "phone" || body.kind === "node" || body.kind === "ide" || body.kind === "browser" ? body.kind : "phone";
        sendJson(res, 200, service.registry.createPairing(String(body.name ?? "Paired device"), kind));
        return;
      }
      if (parts[1] === "devices" && parts[2] && parts[3] === "revoke" && method === "POST") {
        sendJson(res, 200, service.registry.revokeDevice(parts[2]));
        return;
      }

      // Grants
      if (parts[1] === "grants" && parts[2] && method === "DELETE") {
        service.runControl.revokeGrant(parts[2]);
        sendJson(res, 200, { ok: true });
        return;
      }

      // Operations
      if (method === "POST" && path === "/api/ops/check") {
        const body = await readJsonBody(req);
        sendJson(res, 200, await service.ops.opsCheck(typeof body.workspaceId === "string" ? body.workspaceId : undefined));
        return;
      }
      if (method === "POST" && path === "/api/ops/backup") {
        sendJson(res, 200, service.ops.opsBackup());
        return;
      }
      if (method === "POST" && path === "/api/ops/watchman") {
        const body = await readJsonBody(req);
        sendJson(res, 200, service.ops.opsWatchman(typeof body.workspaceId === "string" ? body.workspaceId : undefined));
        return;
      }

      sendError(res, 404, `No route for ${method} ${path}.`);
    } catch (error) {
      const message = error instanceof Error ? error.message : String(error);
      sendError(res, 400, message);
    }
  };

  /** Open pages' live connections. They never end by themselves, so stopping has to end them. */
  const liveStreams = new Set<ServerResponse>();

  const server = createServer((req, res) => {
    void requestListener(req, res);
  });

  await new Promise<void>((resolvePromise, reject) => {
    server.once("error", reject);
    server.listen(port, host, () => {
      const address = server.address();
      if (typeof address === "object" && address) actualPort = address.port;
      service.browser.listenPort = actualPort;
      resolvePromise();
    });
  });
  // Proactive help: looks around a few times a day with the local model. It honors the STOP switch on every step.
  startSuggestions(service);
  const url = `http://${host}:${actualPort}/`;
  writeFileSync(
    join(dataDir, "control.json"),
    JSON.stringify({ port: actualPort, host, pid: process.pid, url, dataDir, startedAt: Math.floor(Date.now() / 1000) }, null, 2),
    { mode: 0o600 },
  );

  return {
    service,
    server,
    port: actualPort,
    url,
    token,
    entryLink: () => entryLink(),
    close: async () => {
      await new Promise<void>((resolvePromise) => {
        // Other requests get a few seconds to finish before their connections are cut too.
        const cut = setTimeout(() => server.closeAllConnections(), 3000);
        server.close(() => {
          clearTimeout(cut);
          resolvePromise();
        });
        // The page reconnects by itself once Faraday is back.
        for (const stream of liveStreams) stream.end(() => stream.req.socket.destroy());
      });
      // Windows are stopped and given their grace period before the store closes.
      service.apps.stopWindows();
      await service.apps.drainWrappedApps();
      closePlans(service);
      closeSuggestions(service);
      closeShadowLedger(dataDir);
      detachUsageLearning(service);
      await closeDesktop(service);
      service.close();
      try {
        const controlPath = join(dataDir, "control.json");
        const raw = JSON.parse(readFileSync(controlPath, "utf8")) as unknown;
        if (raw && typeof raw === "object" && !Array.isArray(raw) && (raw as Json).pid === process.pid) {
          unlinkSync(controlPath);
        }
      } catch {
        // Ignore missing, unreadable, or malformed control.json on shutdown.
      }
    },
  };
}
