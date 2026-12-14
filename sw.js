const CACHE='vocal-pitch-editor-v69-mobile-reliability';
const SHELL=['./','./index.html','./manifest.webmanifest','./src/engine.js','./src/app.js','./src/worker.js','./icon-180.png','./icon-192.png','./icon-512.png'];
const shellURLs = new Set(SHELL.map(path => new URL(path, self.registration.scope).href));

self.addEventListener('install', e => e.waitUntil((async () => {
  const existed = await caches.has(CACHE);
  const cache = await caches.open(CACHE);
  try {
    // Commit the complete set atomically. A failed release must not leave
    // partial assets or an empty "latest version" in the startup cache list.
    await cache.addAll([...shellURLs].map(url => new Request(url, {cache: 'reload'})));
  } catch (err) {
    if (!existed) await caches.delete(CACHE);
    throw err;
  }
  await self.skipWaiting();
})()));

self.addEventListener('activate', e => e.waitUntil((async () => {
  for (const k of await caches.keys()) {
    if (k !== CACHE && k.startsWith('vocal-pitch-editor-')) await caches.delete(k);
  }
  await self.clients.claim();
})()));

self.addEventListener('fetch', e => {
  if (e.request.method !== 'GET') return;
  if (e.request.mode === 'navigate') {
    // A deployment can publish index.html before sw.js. A controlled
    // entry point must stay with the same release as its cached scripts;
    // only activation after a complete install switches that release.
    const url = new URL(e.request.url);
    url.search = url.hash = '';
    if (url.href === self.registration.scope || url.href === new URL('./index.html', self.registration.scope).href) {
      e.respondWith(caches.match('./index.html', {cacheName: CACHE}).then(page => page || fetch(e.request)));
    }
    return;
  }
  if (shellURLs.has(e.request.url)) {
    e.respondWith(caches.match(e.request, {cacheName: CACHE}).then(r => r || fetch(e.request)));
  }
});
