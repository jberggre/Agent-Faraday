// Owner routes for MCP tool servers. Pure: each call returns a status and a JSON body, and server.ts sends it.
// Approval is the owner's act: approving a server also switches it on. Nothing here starts a server except
// POST .../start, which the owner presses.
import { approvalFacts, approvalText, commandLine, MAX_MCP_SERVERS } from "@faraday/kernel";
import type { FaradayService, McpServerStatus } from "@faraday/kernel";

type Json = Record<string, unknown>;

export interface McpRouteResult {
  status: number;
  body: Json;
}

const ITEM_PATH = /^\/api\/mcp\/servers\/([A-Za-z0-9-]+)(?:\/(approve|start|stop|public))?$/;

export async function routeMcp(service: FaradayService, method: string, path: string, body: Json): Promise<McpRouteResult | null> {
  const mcp = service.mcp;
  if (method === "GET" && path === "/api/mcp/servers") return done(200, { servers: mcp.status(), max: MAX_MCP_SERVERS, folder: mcp.serversDir });
  if (method === "POST" && path === "/api/mcp/servers") return addServer(service, body);
  if (method === "POST" && path === "/api/mcp/stop-all") {
    mcp.stopAll();
    return done(200, { servers: mcp.status() });
  }
  const match = ITEM_PATH.exec(path);
  if (!match) return null;
  const id = match[1] ?? "";
  const action = match[2];
  if (!mcp.store.list().some((record) => record.id === id)) return fail(404, "No such server.");
  if (method === "DELETE" && action === undefined) {
    mcp.remove(id);
    return done(200, {});
  }
  if (method === "POST" && action === "approve") return approve(service, id, body);
  if (method === "POST" && action === "public") {
    if (typeof body.public !== "boolean") return fail(400, "public must be true or false.");
    const result = mcp.setPublic(id, body.public);
    return result.ok ? done(200, { server: statusOf(service, id) }) : fail(409, result.reason);
  }
  if (method === "POST" && action === "start") {
    const result = await mcp.start(id);
    return result.ok ? done(200, { server: statusOf(service, id) }) : fail(409, result.reason);
  }
  if (method === "POST" && action === "stop") {
    mcp.stop(id);
    return done(200, { server: statusOf(service, id) });
  }
  return null;
}

function addServer(service: FaradayService, body: Json): McpRouteResult {
  if (typeof body.label !== "string") return fail(400, "Label must be text.");
  if (typeof body.command !== "string") return fail(400, "Command must be text.");
  const args = textList(body.args);
  if (args === null) return fail(400, "Args must be a list of text values.");
  const envNames = textList(body.envNames);
  if (envNames === null) return fail(400, "envNames must be a list of variable names, never values.");
  if (body.network !== undefined && typeof body.network !== "boolean") return fail(400, "network must be true or false.");
  const localAddresses = body.localAddresses === undefined ? [] : textList(body.localAddresses);
  if (localAddresses === null) return fail(400, "localAddresses must be a list like 127.0.0.1:11434.");
  const result = service.mcp.store.add({ label: body.label, command: body.command, args, envNames, network: body.network === true, localAddresses });
  if (!result.ok) return fail(400, result.reason);
  return done(200, { server: statusOf(service, result.record.id) });
}

function approve(service: FaradayService, id: string, body: Json): McpRouteResult {
  const record = service.mcp.store.list().find((entry) => entry.id === id);
  if (record === undefined) return fail(404, "No such server.");
  if (typeof body.hash !== "string") return fail(400, "Approval needs the hash of the version you reviewed.");
  const facts = approvalFacts(record);
  if (facts.resolvedPath === null) return fail(400, `The command "${record.command}" was not found on PATH. Install it or give its full path.`);
  if (body.hash !== facts.hash) {
    return fail(409, "This server changed since you reviewed it. Review the current version and approve again.");
  }
  const result = service.mcp.store.approve(id);
  if (!result.ok) return fail(400, result.reason);
  service.mcp.store.setEnabled(id, true);
  const text = approvalText(record, facts.resolvedPath);
  return done(200, { commandLine: commandLine(record), network: record.network, approvalText: text, envNames: [...record.envNames], server: statusOf(service, id) });
}

function statusOf(service: FaradayService, id: string): McpServerStatus | null {
  return service.mcp.status().find((entry) => entry.id === id) ?? null;
}

// Missing means none. Anything that is not a list of text returns null.
function textList(value: unknown): string[] | null {
  if (value === undefined) return [];
  if (!Array.isArray(value) || !value.every((item) => typeof item === "string")) return null;
  return [...value];
}

function done(status: number, body: Json): McpRouteResult {
  return { status, body: { ok: true, ...body } };
}

function fail(status: number, error: string): McpRouteResult {
  return { status, body: { ok: false, error } };
}
