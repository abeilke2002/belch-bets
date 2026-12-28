// The home-screen app: registers the service worker (sw.js) and runs the alerts switch on the Today page.
// iPhone: alerts need the site added to the Home Screen (Share, Add to Home Screen) and opened from there (iOS 16.4+).
(() => {
  const VAPID = 'BPAVQJXpHFyXmyZM9tDdpGr-xr38WeGQclGXHidsR6VmCuBsPfIfGOAbxjbk4qfVE_dF-7VgkE8FLMk-7a6XnG0';   // public half
  const DISMISS = 'bb-alerts-later';
  const standalone = navigator.standalone === true || matchMedia('(display-mode: standalone)').matches;
  const ios = /iPhone|iPad|iPod/.test(navigator.userAgent) || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
  const canPush = 'serviceWorker' in navigator && 'PushManager' in window && 'Notification' in window;
  const key = () => { const s = atob(VAPID.replace(/-/g, '+').replace(/_/g, '/')); return Uint8Array.from(s, c => c.charCodeAt(0)); };
  const post = (path, body) => fetch(path, { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify(body),
                                             credentials: 'same-origin' }).then(r => { if (!r.ok) throw new Error('sign-up failed (' + r.status + ')'); return r; });
  const reg = 'serviceWorker' in navigator ? navigator.serviceWorker.register('/sw.js', { scope: '/' }).catch(() => null) : Promise.resolve(null);

  async function current() {
    const r = await reg;
    return r && r.pushManager ? r.pushManager.getSubscription() : null;
  }
  async function turnOn() {
    if (await Notification.requestPermission() !== 'granted') return render();
    const r = await navigator.serviceWorker.ready;
    const sub = (await r.pushManager.getSubscription()) || await r.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: key() });
    await post('/api/push/subscribe', { subscription: sub.toJSON() });
    render();
  }
  async function turnOff() {
    const sub = await current();
    if (sub) { await post('/api/push/unsubscribe', { endpoint: sub.endpoint }).catch(() => {}); await sub.unsubscribe(); }
    render();
  }

  async function render() {
    const foot = document.getElementById('alerts'), card = document.getElementById('alertcard');
    if (!foot && !card) return;
    let state;
    if (!canPush) state = ios && !standalone ? 'install' : 'none';
    else if (Notification.permission === 'denied') state = 'denied';
    else state = (await current()) ? 'on' : 'off';
    const T = {
      install: 'Phone alerts at noon and 9 AM: tap Share, then <b>Add to Home Screen</b>, and open The Noon Line from there.',
      none: '',
      denied: 'Alerts are blocked. Turn them on in Settings → Notifications → Noon Line.',
      off: 'Phone alerts when the bets post at noon and when results are in at 9 AM. <button class="textbtn" data-alerts="on">Turn on</button>',
      on: 'Alerts on: bets at noon, results at 9 AM. <button class="textbtn" data-alerts="off">Turn off</button>',
    };
    if (foot) { foot.innerHTML = T[state]; foot.hidden = !T[state]; }
    if (card) {
      const later = (() => { try { return localStorage.getItem(DISMISS); } catch (e) { return null; } })();
      card.hidden = !(standalone && state === 'off' && !later);
      card.innerHTML = card.hidden ? '' : `<b>Get an alert when the bets post</b><span>A notification at noon with the day's bets, and at 9 AM with last night's results.</span>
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

  // keep this phone's sign-up on the server (cheap, and it heals one the server dropped)
  (async () => {
    const sub = canPush && Notification.permission === 'granted' ? await current() : null;
    if (sub) post('/api/push/subscribe', { subscription: sub.toJSON() }).catch(() => {});
  })();
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', render); else render();
})();
