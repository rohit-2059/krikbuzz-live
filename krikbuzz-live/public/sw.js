const cacheName = "krikbuzz-live-v1";
const shell = [
  "/", "/style.css", "/app.js", "/render.js", "/manifest.webmanifest",
  "/assets/stadium.webp", "/assets/icon-192.png", "/assets/icon-512.png",
];
const offlineData = new Set(["/api/matches/demo", "/api/matches/demo/scorecard"]);

self.addEventListener("install", event => {
  event.waitUntil(caches.open(cacheName).then(cache => cache.addAll(shell)).then(() => self.skipWaiting()));
});

self.addEventListener("activate", event => {
  event.waitUntil((async () => {
    for (const key of await caches.keys()) {
      if (key.startsWith("krikbuzz-live-") && key !== cacheName) await caches.delete(key);
    }
    await self.clients.claim();
  })());
});

self.addEventListener("fetch", event => {
  const request = event.request;
  const url = new URL(request.url);
  if (request.method !== "GET" || url.origin !== self.location.origin) return;
  if (offlineData.has(url.pathname)) {
    event.respondWith((async () => {
      const cache = await caches.open(cacheName);
      try {
        const response = await fetch(request);
        if (response.ok) await cache.put(request, response.clone());
        return response;
      } catch {
        return (await cache.match(request)) || new Response('{"error":"No scorecard is saved on this device."}', {
          status: 503, headers: { "Content-Type": "application/json" },
        });
      }
    })());
    return;
  }
  if (request.mode === "navigate" || shell.includes(url.pathname)) {
    event.respondWith((async () => {
      try {
        return await fetch(request);
      } catch {
        return (await caches.match(request.mode === "navigate" ? "/" : request)) || Response.error();
      }
    })());
  }
});
