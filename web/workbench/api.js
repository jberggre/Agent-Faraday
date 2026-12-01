/* Same-origin client for the Node owner proxy. The browser never sees the
 * control socket or bearer token; Node authenticates that hop.
 */

export class ApiError extends Error {
  constructor(message, status = 0, code = "") {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
  }
}

function errorMessage(payload, status) {
  const error = payload?.error;
  if (error && typeof error === "object") return error.message || error.code || `Request failed (${status})`;
  if (typeof error === "string" && error) return error;
  if (typeof payload?.detail === "string" && payload.detail) return payload.detail;
  // The loopback host refuses a proxy hop with {ok:false, reason}.
  if (typeof payload?.reason === "string" && payload.reason) return payload.reason;
  if (typeof payload?.message === "string" && payload.message) return payload.message;
  return `Request failed (${status})`;
}

export function encodeQuery(query) {
  const params = new URLSearchParams();
  const entries =
    query instanceof URLSearchParams
      ? [...query.entries()]
      : Object.entries(query || {}).flatMap(([key, value]) =>
          Array.isArray(value) ? value.map((item) => [key, item]) : [[key, value]]
        );
  for (const [key, value] of entries) {
    if (value !== undefined && value !== null && value !== "") params.append(key, String(value));
  }
  return params.toString();
}

export function eventUrl(base, path, query) {
  const encoded = encodeQuery(query);
  return `${String(base).replace(/\/$/, "")}${path.startsWith("/") ? path : `/${path}`}${encoded ? `?${encoded}` : ""}`;
}

export class WorkbenchApi {
  constructor({ base = "/admin/api/faraday", fetchImpl = globalThis.fetch, timeoutMs = 15000 } = {}) {
    this.base = String(base).replace(/\/$/, "");
    this.fetchImpl = fetchImpl ? fetchImpl.bind(globalThis) : globalThis.fetch.bind(globalThis);
    this.timeoutMs = Math.max(100, Number(timeoutMs) || 15000);
  }

  url(path, query) {
    return eventUrl(this.base, path, query);
  }

  eventSource(path, query) {
    return this.url(path, query);
  }

  async request(path, options = {}) {
    const method = String(options.method || "GET").toUpperCase();
    const body = options.body === undefined ? undefined : JSON.stringify(options.body);
    const controller = new AbortController();
    const timeoutMs = Math.max(100, Number(options.timeoutMs) || this.timeoutMs);
    let timer = null;
    const onAbort = () => controller.abort();
    if (options.signal) {
      if (options.signal.aborted) controller.abort();
      else options.signal.addEventListener("abort", onAbort, { once: true });
    }
    timer = setTimeout(() => controller.abort(), timeoutMs);
    try {
      const response = await this.fetchImpl(this.url(path, options.query), {
        method,
        credentials: "same-origin",
        cache: "no-store",
        headers: {
          Accept: "application/json",
          ...(body === undefined ? {} : { "Content-Type": "application/json" }),
          ...(options.headers || {}),
        },
        ...(body === undefined ? {} : { body }),
        signal: controller.signal,
      });
      const text = await response.text();
      let payload = {};
      if (text) {
        try {
          payload = JSON.parse(text);
        } catch {
          throw new ApiError("The control service returned a non-JSON response.", response.status);
        }
      }
      if (!response.ok || payload?.ok === false) {
        const refused = new ApiError(errorMessage(payload, response.status), response.status, payload?.error?.code || payload?.code || "");
        // A plain sentence for the person, with the technical reason beside it, where the server gave both.
        if (typeof payload?.words === "string" && payload.words) {
          refused.words = payload.words;
          refused.detail = typeof payload.detail === "string" ? payload.detail : "";
        }
        throw refused;
      }
      return payload;
    } catch (error) {
      if (error instanceof ApiError) throw error;
      if (error?.name === "AbortError") throw new ApiError("The request timed out. The control service may be busy.", 0, "timeout");
      throw new ApiError(error?.message || "The control service could not be reached.", 0, "network");
    } finally {
      if (timer) clearTimeout(timer);
      if (options.signal) options.signal.removeEventListener("abort", onAbort);
    }
  }

  get(path, query, options = {}) {
    return this.request(path, { ...options, query, method: "GET" });
  }

  post(path, body, options = {}) {
    return this.request(path, { ...options, body, method: "POST" });
  }

  put(path, body, options = {}) {
    return this.request(path, { ...options, body, method: "PUT" });
  }
}
