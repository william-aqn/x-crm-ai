importScripts("./db.js");
const shellCache = "xcrm-audio-shell-v1";
const shell = new URL("./", self.registration.scope);
const assets = ["", "app.js", "db.js", "style.css", "manifest.webmanifest", "icon-192.png", "icon-512.png"];
const assetUrls = new Set(assets.map(path => new URL(path,shell).href));
self.addEventListener("install", event => event.waitUntil((async () => {
  const cache = await caches.open(shellCache);
  await cache.addAll(Array.from(assetUrls));
  await self.skipWaiting();
})()));
self.addEventListener("activate", event => event.waitUntil(self.clients.claim()));
self.addEventListener("fetch", event => {
  const url = new URL(event.request.url), base = self.registration.scope;
  if (event.request.method === "GET") {
    const key = event.request.mode === "navigate" && url.origin === shell.origin && url.pathname === shell.pathname
      ? shell.href : url.href;
    if (assetUrls.has(key)) event.respondWith(fetch(event.request).catch(async () => {
      const cached = await (await caches.open(shellCache)).match(key);
      return cached || Response.error();
    }));
    return;
  }
  if (event.request.method !== "POST" || url.href !== new URL("share",base).href) return;
  event.respondWith((async () => {
    const next = new URL(base);
    try {
      const files = (await event.request.formData()).getAll("recording");
      if (files.length !== 1 || !(files[0] instanceof File)) throw Error("one_file");
      next.searchParams.set("draft", await audioDrafts.save(files[0]));
    } catch (e) {
      next.searchParams.set("error", ["one_file","format","size"].includes(e.message) ? e.message : "storage");
    }
    return Response.redirect(next,303);
  })());
});
