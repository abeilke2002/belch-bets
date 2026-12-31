// The home-screen app: registers the service worker (sw.js), runs the alerts switch and alert choices on the Today page,
// keeps the icon's badge (today's bets still to be decided), refreshes when you come back to a stale page, and, in the
// app only, puts Today / Results / Board in a tab bar at the bottom.
// iPhone: alerts need the site added to the Home Screen (Share, Add to Home Screen) and opened from there (iOS 16.4+).
(() => {
  const VAPID = 'BPAVQJXpHFyXmyZM9tDdpGr-xr38WeGQclGXHidsR6VmCuBsPfIfGOAbxjbk4qfVE_dF-7VgkE8FLMk-7a6XnG0';   // public half
  const DISMISS = 'bb-alerts-later';
  const KINDS = [['picks', 'Noon bets'], ['updates', 'Bets updated'], ['finals', 'Each game’s result'], ['summary', '9 AM summary']];
  const standalone = navigator.standalone === true || matchMedia('(display-mode: standalone)').matches
    || new URLSearchParams(location.search).has('app');       // ?app: preview the app's layout in a browser
  const ios = /iPhone|iPad|iPod/.test(navigator.userAgent) || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
  const canPush = 'serviceWorker' in navigator && 'PushManager' in window && 'Notification' in window;
  const granted = () => 'Notification' in window && Notification.permission === 'granted';
  const key = () => { const s = atob(VAPID.replace(/-/g, '+').replace(/_/g, '/')); return Uint8Array.from(s, c => c.charCodeAt(0)); };
  const post = (path, body) => fetch(path, { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify(body),
                                             credentials: 'same-origin' }).then(r => { if (!r.ok) throw new Error('sign-up failed (' + r.status + ')'); return r.json(); });
  const reg = 'serviceWorker' in navigator ? navigator.serviceWorker.register('/sw.js', { scope: '/' }).catch(() => null) : Promise.resolve(null);
  const todayET = () => new Intl.DateTimeFormat('en-CA', { timeZone: 'America/New_York' }).format(new Date());
  let PREFS = null;                                        // this phone's alert choices, from the server

  /* ---------- alerts ---------- */
  async function current() {
    const r = await reg;
    return r && r.pushManager ? r.pushManager.getSubscription() : null;
  }
  async function turnOn() {
    if (await Notification.requestPermission() !== 'granted') return render();
    const r = await navigator.serviceWorker.ready;
    const sub = (await r.pushManager.getSubscription()) || await r.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: key() });
    PREFS = (await post('/api/push/subscribe', { subscription: sub.toJSON() })).prefs || null;
    render(); badge();
  }
  async function turnOff() {
    const sub = await current();
    if (sub) { await post('/api/push/unsubscribe', { endpoint: sub.endpoint }).catch(() => {}); await sub.unsubscribe(); }
    PREFS = null;
    render();
  }
  async function setPref(kind, on) {
    const sub = await current();
    if (!sub) return;
    PREFS = (await post('/api/push/prefs', { endpoint: sub.endpoint, prefs: { ...(PREFS || {}), [kind]: on } })).prefs;
    render();
  }

  async function render() {
    const foot = document.getElementById('alerts'), card = document.getElementById('alertcard');
    if (!foot && !card) return;
    let state;
    if (!canPush) state = ios && !standalone ? 'install' : 'none';
    else if (Notification.permission === 'denied') state = 'denied';
    else state = (await current()) ? 'on' : 'off';
    const choices = PREFS ? `<span class="alertprefs">${KINDS.map(([k, label]) =>
      `<label><input type="checkbox" data-pref="${k}"${PREFS[k] !== false ? ' checked' : ''}> ${label}</label>`).join('')}</span>` : '';
    const T = {
      install: 'Phone alerts at noon and 9 AM: tap Share, then <b>Add to Home Screen</b>, and open The Noon Line from there.',
      none: '',
      denied: 'Alerts are blocked. Turn them on in Settings → Notifications → Noon Line.',
      off: 'Phone alerts when the bets post at noon and when results are in at 9 AM. <button class="textbtn" data-alerts="on">Turn on</button>',
      on: `Alerts on. <button class="textbtn" data-alerts="off">Turn off</button>${choices}`,
    };
    if (foot) { foot.innerHTML = T[state]; foot.hidden = !T[state]; }
    if (card) {
      const later = (() => { try { return localStorage.getItem(DISMISS); } catch (e) { return null; } })();
      card.hidden = !(standalone && state === 'off' && !later);
      card.innerHTML = card.hidden ? '' : `<b>Get an alert when the bets post</b><span>A notification at noon with the day's bets, one as each game ends, and at 9 AM with last night's results.</span>
        <div><button class="slipbtn" data-alerts="on">Turn on alerts</button> <button class="textbtn" data-alerts="later">Not now</button></div>`;
    }
  }

  document.addEventListener('click', async e => {
    const b = e.target.closest('[data-alerts]'); if (!b) return;
    const a = b.dataset.alerts;
    if (a === 'later') { try { localStorage.setItem(DISMISS, '1'); } catch (_) {} return render(); }
    b.disabled = true;
    try { await (a === 'on' ? turnOn() : turnOff()); }
    catch (err) { b.disabled = false; alert("Couldn't change alerts: " + err.message); }
  });
  document.addEventListener('change', async e => {
    const c = e.target.closest('[data-pref]'); if (!c) return;
    c.disabled = true;
    try { await setPref(c.dataset.pref, c.checked); }
    catch (err) { c.checked = !c.checked; c.disabled = false; alert("Couldn't save that: " + err.message); }
  });

  // keep this phone's sign-up on the server (cheap, and it heals one the server dropped); it answers with the choices
  const resync = (async () => {
    const sub = canPush && granted() ? await current() : null;
    if (sub) PREFS = (await post('/api/push/subscribe', { subscription: sub.toJSON() }).catch(() => ({}))).prefs || null;
  })();

  /* ---------- icon badge: today's bets still to be decided (alerts also set it: noon, each final, 9 AM) ---------- */
  async function badge() {
    if (!('setAppBadge' in navigator) || !granted()) return;
    try {
      const site = await (await fetch('/picks.json', { cache: 'no-store' })).json();
      const done = new Set((site.record?.ledger || []).filter(b => b.date === site.date && ['win', 'loss', 'push', 'void'].includes(b.result))
        .map(b => `${b.market || 'points'}|${b.player}|${b.side}`));
      const open = site.date !== todayET() ? [] : (site.picks || []).filter(p => !done.has(`${p.market || 'points'}|${p.player}|${p.side}`) &&
        (!p.commence_time || Date.now() < Date.parse(p.commence_time) + 3 * 3600e3));      // a game ~3 hours after tip is over
      await (open.length ? navigator.setAppBadge(open.length) : navigator.clearAppBadge());
    } catch (e) { /* no badge is fine */ }
  }

  /* ---------- coming back to the app: reload if the site has changed since this page loaded ---------- */
  const version = async () => {
    try { const r = await fetch('/picks.json', { method: 'HEAD', cache: 'no-store' }); return r.ok ? (r.headers.get('etag') || r.headers.get('last-modified')) : null; }
    catch (e) { return null; }
  };
  const LOADED_DAY = todayET();
  let LOADED = null, hiddenAt = 0;
  version().then(v => { LOADED = v; });
  document.addEventListener('visibilitychange', async () => {
    if (document.visibilityState === 'hidden') { hiddenAt = Date.now(); return; }
    if (!hiddenAt || Date.now() - hiddenAt < 30e3) return;              // a quick app switch: leave the page alone
    const v = await version();
    if (todayET() !== LOADED_DAY || (v && LOADED && v !== LOADED)) return location.reload();
    badge();
  });

  /* ---------- the app's tab bar ---------- */
  function tabbar() {
    if (!standalone || document.querySelector('.tabbar')) return;
    document.documentElement.classList.add('app');
    const css = document.createElement('style');
    css.textContent = `html.app .sitenav a:not(.brand){display:none}
      html.app body{padding-bottom:calc(64px + env(safe-area-inset-bottom))}
      .tabbar{position:fixed;left:0;right:0;bottom:0;z-index:50;display:flex;background:rgba(11,13,16,.94);-webkit-backdrop-filter:blur(12px);
        backdrop-filter:blur(12px);border-top:1px solid #22262d;padding-bottom:env(safe-area-inset-bottom)}
      .tabbar a{flex:1;display:flex;flex-direction:column;align-items:center;gap:3px;padding:8px 0 6px;color:#7f8794;
        font:600 11px/1.2 -apple-system,system-ui,sans-serif;text-decoration:none;-webkit-tap-highlight-color:transparent}
      .tabbar a[aria-current]{color:#e8a35c}.tabbar svg{width:24px;height:24px;fill:none;stroke:currentColor;stroke-width:1.8;
        stroke-linecap:round;stroke-linejoin:round}`;
    document.head.appendChild(css);
    const path = location.pathname.replace(/^\//, '') || 'index.html';
    const here = /^(index\.html)?$/.test(path) ? 'today' : path === 'results.html' ? 'results' : /^(points|rebounds|assists)\.html$/.test(path) ? 'board' : '';
    const tabs = [
      ['today', './', 'Today', '<circle cx="12" cy="12" r="8.5"/><path d="M12 7v5l3 2"/>'],
      ['results', 'results.html', 'Results', '<path d="M5 19V11M12 19V5M19 19v-5"/>'],
      ['board', 'points.html', 'Board', '<path d="M8 6h11M8 12h11M8 18h11M4 6h.01M4 12h.01M4 18h.01"/>'],
    ];
    const bar = document.createElement('nav');
    bar.className = 'tabbar'; bar.setAttribute('aria-label', 'App');
    bar.innerHTML = tabs.map(([id, href, label, svg]) =>
      `<a href="${href}" data-tab="${id}"${id === here ? ' aria-current="page"' : ''}><svg viewBox="0 0 24 24" aria-hidden="true">${svg}</svg>${label}</a>`).join('');
    bar.addEventListener('click', e => {                     // Board: the Today page's current model, as its own link does
      const a = e.target.closest('[data-tab="board"]'), own = document.getElementById('board-link');
      if (a && own) a.href = own.getAttribute('href');
    });
    document.body.appendChild(bar);
  }

  const ready = () => { tabbar(); resync.finally(render); badge(); };
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', ready); else ready();
})();
