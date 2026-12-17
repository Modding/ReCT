// App shell cache so the installed app opens without network. API calls are never cached.
// The server replaces __VERSION__ with a hash of the static files, so every release
// changes this file, installs a new worker and drops the old cache.
const VERSION = "__VERSION__";
const CACHE = `rect-${VERSION}`;
const SHELL = [
  "/",
  `/assets/app.js?v=${VERSION}`,
  `/assets/style.css?v=${VERSION}`,
  `/assets/i18n/index.json?v=${VERSION}`,
  `/assets/i18n/en.json?v=${VERSION}`,
  `/assets/i18n/de.json?v=${VERSION}`,
  "/manifest.webmanifest",
  "/assets/icons/icon.svg",
  "/assets/icons/icon-192.png",
];

self.addEventListener("install", (event) => {
  event.waitUntil(caches.open(CACHE).then((cache) => cache.addAll(SHELL)));
  self.skipWaiting();
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys().then((keys) => Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k))))
  );
  self.clients.claim();
});

self.addEventListener("fetch", (event) => {
  const url = new URL(event.request.url);
  if (event.request.method !== "GET" || url.origin !== self.location.origin || url.pathname.startsWith("/api/")) {
    return;
  }
  event.respondWith(
    fetch(event.request)
      .then((response) => {
        if (response.ok) {
          const copy = response.clone();
          caches.open(CACHE).then((cache) => cache.put(event.request, copy));
        }
        return response;
      })
      .catch(() => caches.match(event.request))
  );
});
