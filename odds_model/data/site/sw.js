// The home-screen app's service worker: pages and data from the network when there is one, the last copy when there
// isn't (so the app still opens on a bad signal), and the noon / 9 AM alerts (push.py sends them).
const CACHE = 'noonline-v6', META = 'noonline-meta';   // META: the unread-alert count behind the icon badge
const WAIT = 2500;           // on a slow signal, show the last copy after this long (the fresh one still lands in the cache)

self.addEventListener('install', () => self.skipWaiting());
self.addEventListener('activate', e => e.waitUntil((async () => {
  for (const k of await caches.keys()) if (k !== CACHE && k !== META) await caches.delete(k);
  await self.clients.claim();
})()));

const keep = (r, res) => { if (res.ok && res.type === 'basic') { const c = res.clone(); return caches.open(CACHE).then(cc => cc.put(r, c)); } };   // never a 403 page
self.addEventListener('fetch', e => {
  const r = e.request, u = new URL(r.url);
  if (r.method !== 'GET' || u.origin !== location.origin || u.pathname.startsWith('/api/') || u.searchParams.has('k')) return;
  if (u.pathname.startsWith('/img/')) {                    // logos and icons: the cached copy, fetched once
    e.respondWith(caches.match(r).then(hit => hit || fetch(r).then(res => { keep(r, res); return res; })));
    return;
  }
  e.respondWith((async () => {
    const net = fetch(r);
    e.waitUntil(net.then(res => keep(r, res)).catch(() => {}));     // the fresh copy goes in the cache even when the old one was shown
    const cached = caches.match(r).then(hit => hit || (r.mode === 'navigate' ? caches.match('/') : null));
    const slow = new Promise(ok => setTimeout(ok, WAIT)).then(() => cached);
    try {
      const first = await Promise.race([net, slow]);
      return first || await net;                            // nothing cached yet: wait for the network
    } catch (err) {
      return (await cached) || Response.error();
    }
  })());
});

// the icon badge counts alerts not yet seen (like any app): each alert adds one, opening the app (pwa.js) clears it
async function bumpBadge() {
  if (!self.navigator.setAppBadge) return;
  const c = await caches.open(META), r = await c.match('/__unread'), n = (r ? +(await r.text()) || 0 : 0) + 1;
  await c.put('/__unread', new Response(String(n)));
  await self.navigator.setAppBadge(n);
}
self.addEventListener('push', e => {
  let d = {};
  try { d = e.data ? e.data.json() : {}; } catch (_) { d = { body: e.data ? e.data.text() : '' }; }
  e.waitUntil(Promise.all([bumpBadge().catch(() => {}), self.registration.showNotification(d.title || 'The Noon Line', {
    body: d.body || '', tag: d.tag || undefined, data: { url: d.url || '/' }, icon: '/img/clock-192.png' })]));
});

self.addEventListener('notificationclick', e => {
  e.notification.close();
  const url = new URL(e.notification.data?.url || '/', location.origin).href;
  e.waitUntil((async () => {
    const wins = await self.clients.matchAll({ type: 'window', includeUncontrolled: true });
    for (const w of wins) if (w.url.startsWith(location.origin)) { await w.focus(); return w.navigate(url); }
    return self.clients.openWindow(url);
  })());
});
