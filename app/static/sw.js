const CACHE = "valhar-static-v__ASSET_VERSION__";
const PRECACHE = [
  "/static/css/fonts.css?v=__ASSET_VERSION__",
  "/static/css/tokens.css?v=__ASSET_VERSION__",
  "/static/css/base.css?v=__ASSET_VERSION__",
  "/static/css/dm-admin.css?v=__ASSET_VERSION__",
  "/static/css/dossier.css?v=__ASSET_VERSION__",
  "/static/css/lore-entries.css?v=__ASSET_VERSION__",
  "/static/css/people.css?v=__ASSET_VERSION__",
  "/static/css/autolinks.css?v=__ASSET_VERSION__",
  "/static/css/dice.css?v=__ASSET_VERSION__",
  "/static/css/battle.css?v=__ASSET_VERSION__",
  "/static/css/sheet.css?v=__ASSET_VERSION__",
  "/static/css/late.css?v=__ASSET_VERSION__",
  "/static/css/chronology.css?v=__ASSET_VERSION__",
  "/static/css/structure.css?v=__ASSET_VERSION__",
  "/static/css/lore.css?v=__ASSET_VERSION__",
  "/static/css/monde.css?v=__ASSET_VERSION__",
  "/static/css/fiches.css?v=__ASSET_VERSION__",
  "/static/css/session.css?v=__ASSET_VERSION__",
  "/static/css/shop.css?v=__ASSET_VERSION__",
  "/static/css/monsters.css?v=__ASSET_VERSION__",
  "/static/css/travel.css?v=__ASSET_VERSION__",
  "/static/css/here.css?v=__ASSET_VERSION__",
  "/static/css/scenes.css?v=__ASSET_VERSION__",
  "/static/css/episodes.css?v=__ASSET_VERSION__",
  "/static/css/dictation.css?v=__ASSET_VERSION__",
  "/static/js/core.js?v=__ASSET_VERSION__",
  "/static/js/links.js?v=__ASSET_VERSION__",
  "/static/js/dice.js?v=__ASSET_VERSION__",
  "/static/js/battle.js?v=__ASSET_VERSION__",
  "/static/js/battle-obstacles.js?v=__ASSET_VERSION__",
  "/static/js/battle-stage.js?v=__ASSET_VERSION__",
  "/static/js/session.js?v=__ASSET_VERSION__",
  "/static/js/shop.js?v=__ASSET_VERSION__",
  "/static/js/scenes.js?v=__ASSET_VERSION__",
  "/static/vendor/htmx.min.js?v=2.0.4",
  "/static/fonts/cinzel-latin-wght-normal.woff2",
  "/static/fonts/eb-garamond-latin-wght-normal.woff2",
  "/static/fonts/eb-garamond-latin-wght-italic.woff2",
  "/static/fonts/inter-latin-wght-normal.woff2",
  "/static/offline.html",
  "/static/icons/icon.svg",
];

self.addEventListener("install", (event) => {
  event.waitUntil(caches.open(CACHE).then((cache) => cache.addAll(PRECACHE)));
  self.skipWaiting();
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches
      .keys()
      .then((keys) => Promise.all(keys.filter((key) => key !== CACHE).map((key) => caches.delete(key))))
      .then(() => self.clients.claim()),
  );
});

self.addEventListener("fetch", (event) => {
  const request = event.request;
  if (request.method !== "GET") {
    return;
  }
  const url = new URL(request.url);
  if (url.origin !== self.location.origin) {
    return;
  }
  if (url.pathname.startsWith("/static/")) {
    // offline.html links its stylesheets without a version: it gets the ones stored above.
    const stored = caches.match(request, { ignoreSearch: url.search === "" });
    event.respondWith(stored.then((cached) => cached || fetch(request)));
    return;
  }
  if (request.mode === "navigate") {
    event.respondWith(fetch(request).catch(() => caches.match("/static/offline.html")));
  }
});
