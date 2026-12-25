// Snapshot of the daemon's HTTP routes and whether each one needs the local control token.
// The router in apps/daemon/src/server.ts is one chain of `method === ... && path === ...` checks, so the list is read
// from the source text rather than from a running server. A route counts as token-protected when its check comes after
// the token comparison, because every /api request is rejected before routing when the token is wrong.
// Run with UPDATE_SNAPSHOT=1 to rewrite tests/fixtures/route-snapshot.json. ROUTE_SNAPSHOT_SERVER points the same
// extraction at another server.ts (used to compare an older commit against the stored snapshot).
import { readFileSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import test from "node:test";
import assert from "node:assert/strict";

const ROOT = join(dirname(fileURLToPath(import.meta.url)), "..");
const FIXTURE = join(ROOT, "tests", "fixtures", "route-snapshot.json");
const SERVER = process.env.ROUTE_SNAPSHOT_SERVER ?? join(ROOT, "apps", "daemon", "src", "server.ts");
const UPDATE = process.env.UPDATE_SNAPSHOT === "1";

export interface Route {
  method: string;
  path: string;
  authRequired: boolean;
}

/** Path pattern for a check written as parts[k] conditions. parts[0] is "api" and a `!parts[k]` test ends the path at k. */
function partsPattern(line: string): string {
  const literal = new Map<number, string>();
  const param = new Set<number>();
  let end: number | undefined;
  for (const match of line.matchAll(/(!?)parts\[(\d+)\]( === "([^"]+)")?/g)) {
    const index = Number(match[2]);
    if (match[1] === "!") end = index;
    else if (match[4] !== undefined) literal.set(index, match[4]);
    else param.add(index);
  }
  const used = [...literal.keys(), ...param];
  const length = end ?? Math.max(...used) + 1;
  const segments = ["api"];
  for (let index = 1; index < length; index += 1) {
    const word = literal.get(index);
    if (word !== undefined) segments.push(word);
    else if (param.has(index)) segments.push(":param");
    else throw new Error(`Route check leaves segment ${index} unconstrained: ${line.trim()}`);
  }
  return `/${segments.join("/")}`;
}

const SUB_ROUTERS = [
  { file: "mcpRoutes.ts", call: "routeMcp(" },
  { file: "providerRoutes.ts", call: "routeProviders(" },
];

/** Sub-routes inside a delegated router module (literal paths and ITEM_PATH + action checks). */
function listSubRoutes(subSource: string, authRequired: boolean): Route[] {
  const routes: Route[] = [];
  const itemMatch = /const ITEM_PATH = \/\^(.+)\$\/;/.exec(subSource);
  const itemBase = itemMatch
    ? itemMatch[1]
        .replace(/\\\//g, "/")
        .replace(/\(\[[^\]]+\]\+\)/, ":param")
        .replace(/\(\?:\/.*\)\?$/, "")
    : null;
  for (const line of subSource.split("\n")) {
    const methodMatch = /method === "([A-Z]+)"/.exec(line);
    if (!methodMatch) continue;
    const method = methodMatch[1];
    const literal = /path === "([^"]+)"/.exec(line);
    if (literal) {
      routes.push({ method, path: literal[1], authRequired });
      continue;
    }
    if (!itemBase) continue;
    const actionMatch = /action === (undefined|"([^"]+)")/.exec(line);
    if (actionMatch) {
      const suffix = actionMatch[2] ? `/${actionMatch[2]}` : "";
      routes.push({ method, path: `${itemBase}${suffix}`, authRequired });
    }
  }
  return routes;
}

/** Every route the daemon answers, in source order, with its token requirement. */
export function listRoutes(source: string, serverDir: string = dirname(SERVER)): Route[] {
  const lines = source.split("\n");
  const authIndex = lines.findIndex((line) => line.includes("supplied !== token"));
  if (authIndex < 0) throw new Error("Token comparison not found in the daemon source.");
  const routes = new Map<string, Route>();
  const add = (method: string, path: string, index: number): void => {
    const key = `${method} ${path}`;
    if (routes.has(key)) throw new Error(`Route listed twice: ${key}`);
    routes.set(key, { method, path, authRequired: index > authIndex });
  };
  lines.forEach((line, index) => {
    const methods = [...line.matchAll(/method === "([A-Z]+)"/g)].map((match) => match[1]);
    if (methods.length !== 1) return;
    const literals = [...line.matchAll(/path === "([^"]+)"/g)].map((match) => match[1]);
    for (const path of literals) add(methods[0], path, index);
    if (literals.length === 0 && /parts\[\d+\]/.test(line)) add(methods[0], partsPattern(line), index);
  });
  for (const sub of SUB_ROUTERS) {
    const callIndex = lines.findIndex((line) => line.includes(sub.call));
    if (callIndex < 0) continue;
    const subSource = readFileSync(join(serverDir, sub.file), "utf8");
    for (const route of listSubRoutes(subSource, callIndex > authIndex)) {
      const key = `${route.method} ${route.path}`;
      if (!routes.has(key)) routes.set(key, route);
    }
  }
  if (lines.some((line) => line.includes('!path.startsWith("/api/")'))) {
    // The static UI is served without the token. Only GET and HEAD are answered; other methods get 405.
    routes.set("GET /*", { method: "GET", path: "/*", authRequired: false });
  }
  return [...routes.values()].sort((a, b) => {
    const left = `${a.method} ${a.path}`;
    const right = `${b.method} ${b.path}`;
    return left < right ? -1 : left > right ? 1 : 0;
  });
}

test("the daemon HTTP routes and their token requirements match the snapshot", () => {
  if (UPDATE && process.env.ROUTE_SNAPSHOT_SERVER) assert.fail("ROUTE_SNAPSHOT_SERVER points at another server.ts; refusing to rewrite the snapshot from it.");
  const routes = listRoutes(readFileSync(SERVER, "utf8"));
  assert.ok(routes.length > 100, `expected over 100 routes, found ${routes.length}`);
  const text = `${JSON.stringify({ routes }, null, 2)}\n`;
  if (UPDATE) {
    writeFileSync(FIXTURE, text);
    return;
  }
  assert.equal(text, readFileSync(FIXTURE, "utf8"), "The daemon routes changed. If intended, run UPDATE_SNAPSHOT=1 node --test tests/route-snapshot.test.ts.");
});

test("every /api route sits behind the token check, and the static UI does not", () => {
  const routes = listRoutes(readFileSync(SERVER, "utf8"));
  const api = routes.filter((route) => route.path.startsWith("/api/"));
  // The OpenRouter sign-in callback is the one deliberate exception: the browser cannot send the token, so its one-time state is the check.
  const OAUTH_CALLBACK = "/api/providers/openrouter/oauth/callback";
  // The other one hands a new browser the key, for a one-time code only the key holder can ask for (let-in.test.ts).
  const ENTER = "/api/enter";
  assert.ok(api.filter((route) => route.path !== OAUTH_CALLBACK && route.path !== ENTER).every((route) => route.authRequired), "an /api route is answered before the token check");
  assert.deepEqual(
    routes.filter((route) => !route.authRequired),
    [{ method: "GET", path: "/*", authRequired: false }, { method: "GET", path: OAUTH_CALLBACK, authRequired: false }, { method: "POST", path: ENTER, authRequired: false }],
  );
});
