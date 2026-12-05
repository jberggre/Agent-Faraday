/** Minimal service worker for Faraday Remote PWA (caches static shell only, never API/tokens). */
const CACHE_NAME = "faraday-remote-v1";
const STATIC_ALLOWLIST = new Set([
  "/",
  "/pair",
  "/app",
  "/manifest.webmanifest",
  "/remote.js",
  "/remote.css",
]);

function isStaticAsset(request) {
  if (request.method !== "GET") return false;
  try {
    const u = new URL(request.url);
    return u.origin === self.location.origin && u.search === "" && STATIC_ALLOWLIST.has(u.pathname);
  } catch (_) {
    return false;
  }
}

self.addEventListener("install", () => {
  self.skipWaiting();
});

self.addEventListener("activate", (event) => {
  event.waitUntil(self.clients.claim());
});

self.addEventListener("fetch", (event) => {
  if (!isStaticAsset(event.request)) {
    // API endpoints and POST requests are NEVER cached.
    return;
  }
  event.respondWith(
    caches.match(event.request).then((cached) => {
      return cached || fetch(event.request).then((resp) => {
        if (resp.ok) {
          const clone = resp.clone();
          caches.open(CACHE_NAME).then((cache) => cache.put(event.request, clone));
        }
        return resp;
      });
    })
  );
});

self.addEventListener("push", (event) => {
  let data = {};
  try {
    data = event.data ? event.data.json() : {};
  } catch (_) {
    data = {};
  }
  event.waitUntil(
    self.registration.showNotification(data.title || "Faraday Remote", {
      body: data.detail || data.body || "Update from Faraday.",
    })
  );
});

self.addEventListener("message", (event) => {
  if (event.data && event.data.type === "SIGN_OUT") {
    event.waitUntil(
      caches.keys().then((names) => Promise.all(names.map((name) => caches.delete(name))))
    );
  }
});
