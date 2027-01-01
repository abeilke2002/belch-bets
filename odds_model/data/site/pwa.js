// The home-screen app: registers the service worker (sw.js), runs the alerts switch and alert choices on the Today page,
// keeps the icon's badge (alerts not yet seen; cleared when the app opens), refreshes when you come back to a stale page, and, in the
// app only, puts Today / Results / Board in a tab bar at the bottom and reloads the page when you pull down from the top.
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
  let PREFS = null, ALERT_STATE = null;                    // this phone's alert choices, from the server; on / off / ...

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
    const foot = document.getElementById('alerts'), card = document.getElementById('alertcard'), set = document.getElementById('set-alerts');
    if (!foot && !card && !set) return;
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
    if (set) set.innerHTML = state === 'none' ? '<p class="small">This browser can’t get alerts.</p>' : `<p class="setnote">${T[state]}</p>`;
    ALERT_STATE = state;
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

  /* ---------- icon badge: alerts you haven't seen (sw.js adds one per alert); opening the app clears it ---------- */
  async function badge() {
    try {
      if ('caches' in window) await (await caches.open('noonline-meta')).put('/__unread', new Response('0'));
      if ('clearAppBadge' in navigator) await navigator.clearAppBadge();
    } catch (e) { /* no badge is fine */ }
  }

  /* ---------- coming back to the app: reload if the site has changed since this page loaded ---------- */
  const version = async () => {
    try {                                           // either league's day changing counts (picks.json: NBA, nhl.json: NHL)
      const tag = async u => { const r = await fetch(u, { method: 'HEAD', cache: 'no-store' }); return r.ok ? (r.headers.get('etag') || r.headers.get('last-modified')) : ''; };
      return (await Promise.all(['/picks.json', '/nhl.json'].map(tag))).join('|') || null;
    } catch (e) { return null; }
  };
  const LOADED_DAY = todayET();
  let LOADED = null, hiddenAt = 0;
  version().then(v => { LOADED = v; });
  document.addEventListener('visibilitychange', async () => {
    if (document.visibilityState === 'hidden') { hiddenAt = Date.now(); return; }
    if (!hiddenAt || Date.now() - hiddenAt < 30e3) return badge();      // a quick app switch: leave the page alone
    const v = await version();
    badge();
    if (todayET() !== LOADED_DAY || (v && LOADED && v !== LOADED)) return location.reload();
  });

  /* ---------- the app's tab bar ---------- */
  function tabbar() {
    if (!standalone || document.querySelector('.tabbar')) return;
    document.documentElement.classList.add('app');
    const css = document.createElement('style');
    css.textContent = `html.app .sitenav a:not(.brand){display:none}
      html.app body{padding-bottom:calc(64px + env(safe-area-inset-bottom))}
      .tabbar{position:fixed;left:0;right:0;bottom:0;z-index:50;display:flex;background:rgba(11,13,16,.94);-webkit-backdrop-filter:blur(12px);
        backdrop-filter:blur(12px);border-top:1px solid #22262d;padding-bottom:env(safe-area-inset-bottom);view-transition-name:tabbar}
      .tabbar a{flex:1;display:flex;flex-direction:column;align-items:center;gap:3px;padding:8px 0 6px;color:#7f8794;
        font:600 11px/1.2 -apple-system,system-ui,sans-serif;text-decoration:none;-webkit-tap-highlight-color:transparent}
      .tabbar a[aria-current]{color:#e8a35c}.tabbar svg{width:24px;height:24px;fill:none;stroke:currentColor;stroke-width:1.8;
        stroke-linecap:round;stroke-linejoin:round}`;
    document.head.appendChild(css);
    const path = location.pathname.replace(/^\//, '') || 'index.html';
    const here = /^(index\.html)?$/.test(path) ? 'today' : path === 'results.html' ? 'results' : /^(points|rebounds|assists|nhl)\.html$/.test(path) ? 'board' : '';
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

  /* ---------- pull down from the top to refresh (the app has no browser to do it) ---------- */
  function pullToRefresh() {
    if (!standalone || document.querySelector('.ptr')) return;
    const css = document.createElement('style');
    css.textContent = `.ptr{position:fixed;left:50%;top:-42px;z-index:70;width:36px;height:36px;border-radius:50%;background:#1b1f25;
        border:1px solid #2a2f37;display:grid;place-items:center;opacity:0;transform:translate(-50%,0);pointer-events:none}
      .ptr.snap{transition:transform .2s,opacity .2s}.ptr svg{width:20px;height:20px;fill:none;stroke:#e8a35c;stroke-width:2.2;
        stroke-linecap:round;stroke-linejoin:round;transition:transform .15s}.ptr.armed svg{transform:rotate(180deg)}
      .ptr.spin svg{animation:ptrspin .7s linear infinite}@keyframes ptrspin{to{transform:rotate(360deg)}}`;
    document.head.appendChild(css);
    const el = document.createElement('div'), ARROW = '<path d="M12 5v14M6 13l6 6 6-6"/>', TH = 70;
    el.className = 'ptr'; el.setAttribute('aria-hidden', 'true');
    el.innerHTML = `<svg viewBox="0 0 24 24">${ARROW}</svg>`;
    document.body.appendChild(el);
    let y0 = null, pull = 0, busy = false;
    const reset = () => { el.classList.add('snap'); el.classList.remove('armed'); el.style.transform = ''; el.style.opacity = ''; };
    addEventListener('touchstart', e => {
      y0 = null;
      if (busy || e.touches.length !== 1 || scrollY > 0 || e.target.closest('.slipsheet, input, select, textarea, .tabbar')) return;
      y0 = e.touches[0].clientY; pull = 0; el.classList.remove('snap');
    }, { passive: true });
    addEventListener('touchmove', e => {
      if (y0 === null) return;
      const dy = e.touches[0].clientY - y0;
      if (dy <= 0 || scrollY > 0) { pull = 0; el.style.opacity = '0'; return; }
      pull = Math.min(dy * 0.5, 110);
      el.style.transform = `translate(-50%, ${pull}px)`; el.style.opacity = String(Math.min(pull / TH, 1));
      el.classList.toggle('armed', pull >= TH);
    }, { passive: true });
    addEventListener('touchend', () => {
      if (y0 === null) return;
      y0 = null;
      if (pull < TH) return reset();
      busy = true; el.classList.add('snap', 'spin'); el.classList.remove('armed');
      el.innerHTML = '<svg viewBox="0 0 24 24"><path d="M12 4a8 8 0 1 0 8 8"/></svg>';
      el.style.transform = `translate(-50%, ${TH}px)`; el.style.opacity = '1';
      setTimeout(() => location.reload(), 120);
    }, { passive: true });
  }

  /* ---------- settings: one sheet behind a gear (alerts, your state, unit size, dollars) ---------- */
  const STATES = ['az','co','ct','dc','ia','il','in','ks','ky','la','ma','md','mi','nc','nh','nj','ny','oh','pa','tn','va','vt','wv','wy'];
  const ls = { get: k => { try { return localStorage.getItem(k); } catch (e) { return null; } }, set: (k, v) => { try { localStorage.setItem(k, v); } catch (e) {} } };
  const stateOpts = cur => STATES.map(c => `<option value="${c}"${c === cur ? ' selected' : ''}>${c.toUpperCase()}</option>`).join('');
  function sheetOpen(sh) { document.documentElement.classList.add('sheet-open'); sh.hidden = false; requestAnimationFrame(() => { sh.classList.add('open'); sh.querySelector('.panel').focus({ preventScroll: true }); }); }
  function sheetClose(sh, then) { document.documentElement.classList.remove('sheet-open'); sh.classList.remove('open'); setTimeout(() => { if (!sh.classList.contains('open')) { sh.hidden = true; then && then(); } }, 260); }
  function settings() {
    const slot = document.querySelector('header.top .controls');
    if (!slot || document.getElementById('setsheet')) return;
    const gear = document.createElement('button');
    gear.className = 'icon gearbtn'; gear.type = 'button'; gear.setAttribute('aria-label', 'Settings'); gear.setAttribute('aria-haspopup', 'dialog');
    gear.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.7 1.7 0 0 0 .3 1.8l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.7 1.7 0 0 0-1.8-.3 1.7 1.7 0 0 0-1 1.5V21a2 2 0 1 1-4 0v-.1a1.7 1.7 0 0 0-1.1-1.5 1.7 1.7 0 0 0-1.8.3l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1a1.7 1.7 0 0 0 .3-1.8 1.7 1.7 0 0 0-1.5-1H3a2 2 0 1 1 0-4h.1a1.7 1.7 0 0 0 1.5-1.1 1.7 1.7 0 0 0-.3-1.8l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1a1.7 1.7 0 0 0 1.8.3H9a1.7 1.7 0 0 0 1-1.5V3a2 2 0 1 1 4 0v.1a1.7 1.7 0 0 0 1 1.5 1.7 1.7 0 0 0 1.8-.3l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.7 1.7 0 0 0-.3 1.8V9a1.7 1.7 0 0 0 1.5 1H21a2 2 0 1 1 0 4h-.1a1.7 1.7 0 0 0-1.5 1z"/></svg>';
    slot.appendChild(gear);
    const sh = document.createElement('div');
    sh.className = 'slipsheet setsheet'; sh.id = 'setsheet'; sh.hidden = true;
    sh.setAttribute('role', 'dialog'); sh.setAttribute('aria-modal', 'true'); sh.setAttribute('aria-labelledby', 'set-title');
    sh.innerHTML = `<div class="scrim" data-close></div><div class="panel" tabindex="-1"><div class="grab" aria-hidden="true"></div>
      <h3 id="set-title">Settings <button class="textbtn" type="button" data-close>Done</button></h3>
      <div class="setgrp"><h4>Alerts</h4><div id="set-alerts"></div></div>
      <div class="setgrp"><h4>Sportsbook links</h4>
        <label class="setrow"><span>Your state<small>BetMGM and Caesars links need it</small></span><select id="set-state">${stateOpts(ls.get('bb-state') || 'in')}</select></label></div>
      <div class="setgrp"><h4>Results</h4>
        <label class="setrow"><span>Unit size<small>What one unit is to you</small></span><span class="dollar">$<input id="set-unit" type="number" inputmode="numeric" min="0" step="5" placeholder="50" value="${ls.get('bb-unit') || ''}"></span></label>
        <label class="setrow"><span>Show dollars<small>Instead of units, everywhere</small></span><input type="checkbox" class="switch" id="set-money"${ls.get('bb-money') === '1' ? ' checked' : ''}></label></div>
      <div class="setgrp"><a class="setrow link" href="method.html">How it works<span>›</span></a><button class="setrow link" type="button" data-guide>Show the welcome guide<span>›</span></button></div>
    </div>`;
    document.body.appendChild(sh);
    let changed = false;
    const unit = sh.querySelector('#set-unit'), money = sh.querySelector('#set-money');
    sh.querySelector('#set-state').onchange = e => { ls.set('bb-state', e.target.value); changed = true; };
    unit.oninput = () => { ls.set('bb-unit', String(Math.max(0, +unit.value || 0) || '')); changed = true; };
    money.onchange = () => {
      if (money.checked && !(+unit.value > 0)) { unit.value = 50; ls.set('bb-unit', '50'); }   // dollars need a unit size
      ls.set('bb-money', money.checked ? '1' : '0'); changed = true;
    };
    const close = () => sheetClose(sh, () => { if (changed) location.reload(); });   // links and numbers redraw with the new settings
    gear.onclick = () => { changed = false; render(); sheetOpen(sh); };
    sh.addEventListener('click', e => {
      if (e.target.closest('[data-close]')) close();
      if (e.target.closest('[data-guide]')) { sheetClose(sh); guide(true); }
    });
    document.addEventListener('keydown', e => { if (e.key === 'Escape' && !sh.hidden) close(); });
  }

  /* ---------- the first-open guide: Home Screen, alerts, your state (once per phone; Settings can show it again) ---------- */
  const GUIDE = 'bb-guide';
  async function guide(force) {
    const today = /^\/(index\.html)?$/.test(location.pathname);
    if (!force && (!today || ls.get(GUIDE))) return;
    if (!force && standalone && granted()) { ls.set(GUIDE, '1'); return; }          // already set up (alerts on): skip it
    await resync.catch(() => {});
    const alertsOff = canPush && Notification.permission === 'default' || (canPush && granted() && !(await current()));
    const steps = [];
    if (!standalone) steps.push({ h: 'Put it on your Home Screen', b: ios
      ? 'Tap <b>Share</b> <span class="shareico">⎋</span> at the bottom of Safari, then <b>Add to Home Screen</b>. Open The Noon Line from your Home Screen: it works like an app, and that’s where alerts come from.'
      : 'Open your browser’s menu and choose <b>Install app</b> or <b>Add to Home screen</b>. It opens like an app, with alerts.', go: 'Next' });
    if (standalone && alertsOff) steps.push({ h: 'Get the bets at noon', b: 'An alert when the day’s bets post at noon, one as each game ends, and the results at 9 AM. You can pick which in Settings.',
      go: 'Turn on alerts', act: async () => { try { await turnOn(); } catch (e) {} }, skip: 'Not now' });
    steps.push({ h: 'Your state', b: 'Sportsbook links open your state’s BetMGM and Caesars. Optional: your unit size, to see results in dollars.',
      form: true, go: 'Done' });
    const el = document.createElement('div');
    el.className = 'guide'; el.setAttribute('role', 'dialog'); el.setAttribute('aria-modal', 'true'); el.setAttribute('aria-label', 'Welcome');
    document.body.appendChild(el);
    let i = 0;
    const done = () => { ls.set(GUIDE, '1'); el.classList.remove('in'); setTimeout(() => el.remove(), 250); };
    const show = () => {
      const st = steps[i];
      el.innerHTML = `<div class="gwrap"><div class="gdots">${steps.map((_, j) => `<i${j === i ? ' class="on"' : ''}></i>`).join('')}</div>
        <img src="/img/clock-192.png" alt="" class="gicon"><p class="gk">Welcome to The Noon Line</p><h2>${st.h}</h2><p class="gb">${st.b}</p>
        ${st.form ? `<div class="gform"><label>State <select id="g-state">${stateOpts(ls.get('bb-state') || 'in')}</select></label>
          <label>Unit size <span class="dollar">$<input id="g-unit" type="number" inputmode="numeric" min="0" step="5" placeholder="optional" value="${ls.get('bb-unit') || ''}"></span></label></div>` : ''}
        <button class="slipbtn ggo" type="button">${st.go}</button>${st.skip ? `<button class="textbtn gskip" type="button">${st.skip}</button>` : ''}
        <button class="textbtn gclose" type="button" aria-label="Close">✕</button></div>`;
      el.querySelector('.ggo').onclick = async () => {
        if (st.act) await st.act();
        if (st.form) {
          const s0 = ls.get('bb-state') || 'in', s1 = el.querySelector('#g-state').value, u = +el.querySelector('#g-unit').value || 0;
          ls.set('bb-state', s1);
          if (u > 0) { ls.set('bb-unit', String(u)); ls.set('bb-money', '1'); }
          done(); if (s1 !== s0 || u > 0) location.reload(); return;
        }
        i++; show();
      };
      el.querySelector('.gskip')?.addEventListener('click', () => { try { localStorage.setItem(DISMISS, '1'); } catch (e) {} i++; show(); });
      el.querySelector('.gclose').onclick = done;
    };
    show();
    requestAnimationFrame(() => el.classList.add('in'));
  }

  const ready = () => { tabbar(); pullToRefresh(); settings(); resync.finally(render); badge(); setTimeout(() => guide(false), 400); };
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', ready); else ready();
})();
