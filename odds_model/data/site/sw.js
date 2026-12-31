// The home-screen app's service worker: pages and data from the network when there is one, the last copy when there
// isn't (so the app still opens on a bad signal), and the noon / 9 AM alerts (push.py sends them).
const CACHE = 'noonline-v4';

self.addEventListener('install', () => self.skipWaiting());
self.addEventListener('activate', e => e.waitUntil((async () => {
  for (const k of await caches.keys()) if (k !== CACHE) await caches.delete(k);
  await self.clients.claim();
})()));

self.addEventListener('fetch', e => {
  const r = e.request, u = new URL(r.url);
  if (r.method !== 'GET' || u.origin !== location.origin || u.pathname.startsWith('/api/') || u.searchParams.has('k')) return;
  e.respondWith((async () => {
    try {
      const res = await fetch(r);
      if (res.ok && res.type === 'basic') { const c = res.clone(); caches.open(CACHE).then(cc => cc.put(r, c)); }   // never a 403 page
      return res;
    } catch (err) {
      return (await caches.match(r)) || (r.mode === 'navigate' && await caches.match('/')) || Response.error();
    }
  })());
});

self.addEventListener('push', e => {
  let d = {};
  try { d = e.data ? e.data.json() : {}; } catch (_) { d = { body: e.data ? e.data.text() : '' }; }
  const badge = typeof d.badge !== 'number' || !self.navigator.setAppBadge ? null       // the icon's count of bets still to play
    : (d.badge > 0 ? self.navigator.setAppBadge(d.badge) : self.navigator.clearAppBadge()).catch(() => {});
  e.waitUntil(Promise.all([badge, self.registration.showNotification(d.title || 'The Noon Line', {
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
