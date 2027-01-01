// The site's Worker: serves the static pages (data/site) to anyone with the private link, and starts the daily
// runs on time (scheduled(), crons in wrangler.jsonc): results at 9:00 AM ET, picks at 12:00 PM ET, a picks rerun as soon
// as the NBA posts the day's injury report if it wasn't out by noon, and a closing-line run whenever a bet is about to tip.
//
// Private link: https://<site>/?k=<VIEW_KEY>. Opening it sets a cookie for 400 days (the browser maximum) and
// redirects to the plain address, so later visits from that browser just work. Without the key or the cookie
// the site shows a short "private" page. Secrets: VIEW_KEY (the link key), GITHUB_TOKEN (a fine-grained token
// limited to Actions on the belch-bets repo, for the cron), PUSH_TOKEN (the daily run reads the alert sign-ups with it).
//
// Home-screen app: /manifest.webmanifest carries the key in its start_url, so an iPhone home-screen app (which doesn't
// share Safari's cookies) signs itself in on first launch. Alerts: the app posts its Web Push subscription to
// /api/push/subscribe (KV binding PUSH); push.py, in the daily run, reads them from /api/push/subs and sends the noon and
// 9 AM alerts. The Worker itself sends one alert as each game with a bet ends (finalsTick, evening cron; webpush.js,
// secret VAPID_PRIVATE_KEY). Each phone chooses its alerts (prefs: picks, updates, finals, summary).
import { sendPush } from './webpush.js';

const REPO = 'abeilke2002/belch-bets', WORKFLOW = 'daily.yml';
const COOKIE = 'bb_key', MAX_AGE = 400 * 24 * 3600;

const hasCookie = (request, key) =>
  (request.headers.get('cookie') || '').split(';').some(c => c.trim() === `${COOKIE}=${key}`);

const PRIVATE = `<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex"><title>The Noon Line</title><style>body{background:#0b0d10;color:#b9bfc8;font:15px/1.5 -apple-system,Helvetica,Arial,sans-serif;
display:grid;place-items:center;min-height:100vh;margin:0;padding:0 16px;text-align:center}b{color:#eceef1}</style></head>
<body><div><p><b>This site is private.</b><br>Open it with the link you were sent.</p>
<form id="f" style="margin-top:28px"><label style="display:block;margin-bottom:8px">Opened from your Home Screen? Paste the link here:</label>
<input id="u" autocomplete="off" style="width:min(320px,80vw);padding:9px 10px;border-radius:8px;border:1px solid #2a2f37;background:#12151a;color:#eceef1;font:inherit">
<button style="margin-top:10px;padding:8px 16px;border-radius:8px;border:0;background:#eceef1;color:#0b0d10;font:600 15px inherit">Open</button></form></div>
<script>document.getElementById('f').onsubmit=e=>{e.preventDefault();let k=null;try{k=new URL(document.getElementById('u').value.trim()).searchParams.get('k')}catch(_){}
if(k)location.href='/?k='+encodeURIComponent(k)}</script></body></html>`;

const MANIFEST = key => ({
  name: 'The Noon Line', short_name: 'Noon Line', id: '/', start_url: key ? `/?k=${encodeURIComponent(key)}` : '/', scope: '/',
  display: 'standalone', background_color: '#0b0d10', theme_color: '#0b0d10',
  icons: [{ src: '/img/clock-192.png', sizes: '192x192', type: 'image/png' },
          { src: '/img/clock-512.png', sizes: '512x512', type: 'image/png' },
          { src: '/img/clock-maskable-512.png', sizes: '512x512', type: 'image/png', purpose: 'maskable' }] });
const json = (o, status = 200) => new Response(JSON.stringify(o), { status, headers: { 'content-type': 'application/json',
  'cache-control': 'no-store' } });
const subId = async endpoint => [...new Uint8Array(await crypto.subtle.digest('SHA-256', new TextEncoder().encode(endpoint)))]
  .slice(0, 16).map(b => b.toString(16).padStart(2, '0')).join('');
async function bearerOk(request, token) {           // the daily run's PUSH_TOKEN, compared in constant time
  const got = new TextEncoder().encode((request.headers.get('authorization') || '').replace(/^Bearer /, ''));
  const want = new TextEncoder().encode(token || '');
  return token && got.byteLength === want.byteLength && crypto.subtle.timingSafeEqual(got, want);
}

// The daily run (push.py): every signed-up phone, and dropping the ones the push service says are gone
async function pushAdmin(request, env, path, url) {
  if (!(await bearerOk(request, env.PUSH_TOKEN))) return json({ error: 'unauthorized' }, 401);
  if (path === '/api/push/subs' && request.method === 'GET') return json(await allSubs(env));
  if (path === '/api/push/drop' && request.method === 'POST') {
    const { ids = [] } = await request.json().catch(() => ({}));
    for (const id of ids.slice(0, 100)) if (/^[0-9a-f]{32}$/.test(id)) await env.PUSH.delete('sub:' + id);
    return json({ dropped: ids.length });
  }
  if (path === '/api/push/finals') {                     // check by hand
    try { return json(await finalsTick(env, { dry: url.searchParams.has('dry') })); } catch (e) { return json({ error: e.message }, 502); }
  }
  return json({ error: 'not found' }, 404);
}

// The app (cookie holders only): sign this phone up for alerts, or take it off
async function pushUser(request, env, path) {
  if (request.method !== 'POST') return json({ error: 'POST only' }, 405);
  const body = await request.json().catch(() => null), sub = body?.subscription;
  const endpoint = sub?.endpoint || body?.endpoint;
  if (typeof endpoint !== 'string' || !endpoint.startsWith('https://') || endpoint.length > 1000) return json({ error: 'bad subscription' }, 400);
  const id = await subId(endpoint);
  if (path === '/api/push/unsubscribe') { await env.PUSH.delete('sub:' + id); return json({ ok: true }); }
  const had = await env.PUSH.get('sub:' + id, 'json');
  if (path === '/api/push/prefs') {
    if (!had) return json({ error: 'not signed up' }, 404);
    had.prefs = Object.fromEntries(PREF_KINDS.map(k => [k, body?.prefs?.[k] !== false]));
    await env.PUSH.put('sub:' + id, JSON.stringify(had));
    return json({ ok: true, prefs: had.prefs });
  }
  if (typeof sub?.keys?.p256dh !== 'string' || typeof sub.keys?.auth !== 'string' || sub.keys.p256dh.length > 200 || sub.keys.auth.length > 100)
    return json({ error: 'bad subscription' }, 400);
  const prefs = had?.prefs || Object.fromEntries(PREF_KINDS.map(k => [k, true]));      // re-signing up keeps the choices
  await env.PUSH.put('sub:' + id, JSON.stringify({ sub: { endpoint, keys: { p256dh: sub.keys.p256dh, auth: sub.keys.auth } },
    at: had?.at || new Date().toISOString(), device: (request.headers.get('user-agent') || '').slice(0, 120), prefs }));
  return json({ ok: true, id, prefs });
}
const PREF_KINDS = ['picks', 'updates', 'finals', 'summary'];

async function allSubs(env) {
  const out = [];
  let cursor;
  do {
    const page = await env.PUSH.list({ prefix: 'sub:', cursor });
    for (const k of page.keys) { const v = await env.PUSH.get(k.name, 'json'); if (v) out.push({ id: k.name.slice(4), ...v }); }
    cursor = page.list_complete ? null : page.cursor;
  } while (cursor);
  return out;
}

// One alert to every phone that wants this kind; phones the push service says are gone are dropped
async function sendToAll(env, payload, kind) {
  if (!env.VAPID_PRIVATE_KEY) return { sent: 0, note: 'VAPID_PRIVATE_KEY not set' };
  let sent = 0, gone = 0, failed = 0;
  for (const s of await allSubs(env)) {
    if (s.prefs?.[kind] === false) continue;
    try {
      const st = await sendPush(s.sub, payload, env.VAPID_PRIVATE_KEY);
      if (st === 404 || st === 410) { await env.PUSH.delete('sub:' + s.id); gone++; } else if (st >= 200 && st < 300) sent++; else failed++;
    } catch (e) { failed++; }
  }
  return { sent, gone, failed };
}

/* ---------- game-final alerts: as each game with a bet ends, its bets graded from ESPN's box score ----------
   NBA (picks.json) and NHL (nhl.json) alike; "Tonight" counts both. Same grading as the Today page's live view (display
   only: the 9 AM results run grades the record). Once per game. */
const ESPN_HOSTS = ['https://site.api.espn.com', 'https://site.web.api.espn.com'];
// ESPN JSON (scoreboard / summary), trying both hosts with browser-like headers; ESPN answers some requests with an HTML page
const SPORT_PATH = { nba: 'basketball/nba', nhl: 'hockey/nhl' };
async function espn(path, sport = 'nba') {
  let last = '';
  for (const host of ESPN_HOSTS) {
    const r = await fetch(`${host}/apis/site/v2/sports/${SPORT_PATH[sport]}/${path}`, { headers: { accept: 'application/json',
      'user-agent': 'Mozilla/5.0 (compatible; NoonLine/1.0)' } });
    const text = await r.text();
    if (r.ok && text.trimStart().startsWith('{')) return JSON.parse(text);
    last = `${host} ${r.status} ${text.slice(0, 60).replace(/\s+/g, ' ')}`;
  }
  throw new Error(`ESPN ${path}: ${last}`);
}
const ESPN_TEAMS = { nba: { GSW: 'GS', NOP: 'NO', NYK: 'NY', SAS: 'SA', UTA: 'UTAH', WAS: 'WSH' },
                     nhl: { TBL: 'TB', NJD: 'NJ', SJS: 'SJ', LAK: 'LA' } };
const OURS_BY = Object.fromEntries(Object.entries(ESPN_TEAMS).map(([lg, m]) => [lg, Object.fromEntries(Object.entries(m).map(([a, b]) => [b, a]))]));   // ESPN's code -> the site's
const UNIT = { points: 'pts', rebounds: 'reb', assists: 'ast', shots: 'SOG' };
const STAT_KEY = { points: 'points', rebounds: 'rebounds', assists: 'assists', shots: 'shotsTotal' };     // ESPN box score keys
const SETTLED = ['win', 'loss', 'push', 'void'];
const normName = s => String(s || '').normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase().replace(/[.'’]/g, '')
  .replace(/\b(jr|sr|ii|iii|iv)\b/g, '').replace(/[^a-z ]/g, ' ').replace(/\s+/g, ' ').trim();
const units = (v, dp = 2) => { const r = Number(v.toFixed(dp)) + 0; return `${r > 0 ? '+' : r < 0 ? '−' : ''}${Math.abs(r).toFixed(dp)}u`; };

// One league's bets for the night: [{sport, date, picks, official(p)}], or null (no page, or nothing left to grade)
async function leagueBets(env, sport) {
  const r = await env.ASSETS.fetch(new Request(`https://site.local/${sport === 'nba' ? 'picks' : 'nhl'}.json`));
  if (!r.ok) return null;
  const site = await r.json(), ledger = site.record?.ledger || [];
  const picks = (site.picks || []).map(p => ({ ...p, sport, market: sport === 'nhl' ? 'shots' : (p.market || 'points') }));
  const official = p => ledger.find(b => b.date === site.date && b.player === p.player && (sport === 'nhl' || (b.market || 'points') === p.market)
    && b.side === p.side && SETTLED.includes(b.result));
  return { sport, date: site.date, picks, official };
}

async function finalsTick(env, { dry = false } = {}) {
  const leagues = (await Promise.all(['nba', 'nhl'].map(lg => leagueBets(env, lg).catch(() => null)))).filter(Boolean);
  const day = leagues.map(L => L.date).sort().pop();
  const live = leagues.filter(L => L.date === day && L.picks.length);          // tonight's leagues
  const picks = live.flatMap(L => L.picks), officialOf = new Map(live.map(L => [L.sport, L.official]));
  if (!picks.length || picks.every(p => officialOf.get(p.sport)(p))) return [];
  const events = [];
  for (const L of live) {
    const sb = await espn(`scoreboard?dates=${day.replaceAll('-', '')}`, L.sport);
    for (const e of sb.events || []) events.push({ id: e.id, sport: L.sport, state: e.status?.type?.state,
      teams: (e.competitions?.[0]?.competitors || []).map(c => ({ abbr: c.team?.abbreviation, score: c.score, home: c.homeAway === 'home' })) });
  }
  const eventFor = p => { const t = ESPN_TEAMS[p.sport][p.team] || p.team; return events.find(e => e.sport === p.sport && e.teams.some(x => x.abbr === t)); };
  const finals = [...new Set(picks.map(eventFor).filter(e => e && e.state === 'post'))];
  const graded = new Map();
  for (const e of finals) {
    const d = await espn(`summary?event=${e.id}`, e.sport);
    const players = {}, byLast = {};
    for (const team of d.boxscore?.players || []) for (const blk of team.statistics || []) for (const a of blk.athletes || []) {
      const st = a.stats && a.stats.length ? Object.fromEntries((blk.keys || []).map((k, i) => [k, a.stats[i]])) : null;
      const nm = normName(a.athlete?.displayName), row = { st, dnp: !st || a.didNotPlay, team: team.team?.abbreviation };
      players[nm] = row;
      (byLast[`${row.team}:${nm.split(' ').pop()}`] ||= []).push(row);
    }
    for (const p of picks.filter(p => eventFor(p) === e)) {
      const nm = normName(p.player), alt = byLast[`${ESPN_TEAMS[p.sport][p.team] || p.team}:${nm.split(' ').pop()}`];
      const pl = players[nm] || (alt && alt.length === 1 ? alt[0] : null);       // 'Alex' vs 'Alexander': same surname, same team
      if (!pl && p.sport === 'nhl') { graded.set(p, { state: 'void', units: 0 }); continue; }   // an NHL scratch isn't in the box score
      if (!pl) continue;                                      // no box score line yet: wait for the next tick
      if (pl.dnp) { graded.set(p, { state: 'void', units: 0 }); continue; }
      const v = +pl.st[STAT_KEY[p.market]] || 0, won = p.side === 'OVER' ? v > p.line : v < p.line, stake = p.stake || 1;
      graded.set(p, { state: won ? 'win' : 'loss', v, units: won ? stake * (p.price > 0 ? p.price / 100 : 100 / -p.price) : -stake });
    }
  }
  const all = [...graded.values()], w = all.filter(g => g.state === 'win').length, l = all.filter(g => g.state === 'loss').length;
  const toGo = picks.length - graded.size, night = all.reduce((a, g) => a + g.units, 0);
  const out = [];
  for (const e of finals) {
    const mine = picks.filter(p => eventFor(p) === e), key = e.sport === 'nba' ? `final:${day}:${e.id}` : `final:${day}:${e.sport}:${e.id}`;
    if (mine.some(p => !graded.has(p)) || await env.PUSH.get(key)) continue;
    const away = e.teams.find(t => !t.home) || e.teams[0], home = e.teams.find(t => t.home) || e.teams[1], ours = OURS_BY[e.sport];
    const lines = mine.map(p => {
      const g = graded.get(p), bet = `${p.player} ${p.side === 'OVER' ? 'O' : 'U'}${p.line} ${UNIT[p.market]}`;
      return g.state === 'void' ? `➖ ${bet}: didn't play (void)` : `${g.state === 'win' ? '✅' : '❌'} ${bet}: ${g.v} (${units(g.units)})`;
    });
    lines.push(`Tonight: ${w}-${l}${toGo ? `, ${toGo} to go` : ''} · ${units(night, 1)}`);
    const payload = { title: `Final: ${ours[away.abbr] || away.abbr} ${away.score}, ${ours[home.abbr] || home.abbr} ${home.score}`, body: lines.join('\n'), url: '/', tag: `final-${e.id}`, badge: toGo };
    if (!dry) { payload.result = await sendToAll(env, payload, 'finals'); await env.PUSH.put(key, '1', { expirationTtl: 3 * 86400 }); }
    out.push(payload);
  }
  return out;
}

const CLOSE_LINES = false;           // evening closing-line pulls (see daily_pipeline.run_close)

export default {
  async fetch(request, env) {
    const url = new URL(request.url), key = env.VIEW_KEY;
    if (!key) return new Response('VIEW_KEY is not set on the Worker.', { status: 500 });

    if (['/api/push/subs', '/api/push/drop', '/api/push/finals'].includes(url.pathname)) return pushAdmin(request, env, url.pathname, url);
    // Public: the app icon and logos (iPhone's Add to Home Screen fetches the icon without the cookie; a 403 there
    // gives a plain letter icon), and the manifest, which carries the key only for a browser that already has it.
    if (url.pathname.startsWith('/img/') && url.pathname.endsWith('.png')) {
      const res = await env.ASSETS.fetch(request), out = new Response(res.body, res);
      out.headers.set('x-robots-tag', 'noindex');
      return out;
    }
    if (url.pathname === '/manifest.webmanifest')
      return new Response(JSON.stringify(MANIFEST(hasCookie(request, key) ? key : null)),
        { headers: { 'content-type': 'application/manifest+json', 'cache-control': 'no-store' } });

    if (url.searchParams.get('k') === key) {               // the private link: remember this browser, then clean the URL
      url.searchParams.delete('k');
      return new Response(null, { status: 302, headers: {
        location: url.pathname + url.search,
        'set-cookie': `${COOKIE}=${key}; Max-Age=${MAX_AGE}; Path=/; Secure; HttpOnly; SameSite=Lax`,
        'cache-control': 'no-store' } });
    }
    if (!hasCookie(request, key))
      return new Response(PRIVATE, { status: 403, headers: { 'content-type': 'text/html; charset=utf-8',
        'cache-control': 'no-store', 'x-robots-tag': 'noindex' } });

    if (['/api/push/subscribe', '/api/push/unsubscribe', '/api/push/prefs'].includes(url.pathname)) return pushUser(request, env, url.pathname);

    const res = await env.ASSETS.fetch(request);
    const out = new Response(res.body, res);
    out.headers.set('x-robots-tag', 'noindex');
    // pages, scripts, styles and data: phones recheck every time, so a page never runs with an old cached script
    if (/(\.(html|js|css|json)|\/)$/.test(url.pathname) || !url.pathname.includes('.')) out.headers.set('cache-control', 'no-cache');
    return out;
  },

  // GitHub's own schedule starts runs hours late; a dispatch starts within a minute. Cron times are UTC, so the daily
  // runs fire at both EDT and EST hours and only the one at the right New York hour dispatches: 9:00 results, 12:00 picks.
  // The evening cron (every 15 min) sends the game-final alerts, and starts a closing-line run (when CLOSE_LINES) if a bet
  // without a closing line tips within 20 min.
  async scheduled(controller, env, ctx) {
    const at = new Date(controller.scheduledTime);
    if (controller.cron.startsWith('*/15')) ctx.waitUntil(finalsTick(env).catch(e => console.log('finals:', e.message)));
    const ny = Object.fromEntries(new Intl.DateTimeFormat('en-US', { timeZone: 'America/New_York', hour: 'numeric',
      minute: 'numeric', hour12: false }).formatToParts(at).map(p => [p.type, Number(p.value)]));
    let mode = controller.cron.startsWith('0 ') && ny.minute === 0 ? { 9: 'results', 12: 'picks' }[ny.hour] : null, args = '';
    // Closing-line runs are off (free Odds API plan: credits go to the noon pull). Set CLOSE_LINES = true to bring them back.
    if (CLOSE_LINES && !mode && controller.cron.startsWith('*/15')) mode = (await closeDue(env, at)) ? 'close' : null;
    // not before 12:10: at 12:00 the noon run is just starting, and a stray morning run's picks.json (no report yet)
    // would start a second picks run alongside it (Dec 1 and Dec 2: two runs, double the credits)
    if (!mode && controller.cron.startsWith('*/10') && (ny.hour > 12 || ny.minute >= 10) && ny.hour >= 12 && ny.hour < 16 && await lateReport(env, at, ny))
      [mode, args] = ['picks', '--late-report'];
    if (!mode) return;
    const r = await fetch(`https://api.github.com/repos/${REPO}/actions/workflows/${WORKFLOW}/dispatches`, {
      method: 'POST', body: JSON.stringify({ ref: 'main', inputs: { mode, args } }),
      headers: { authorization: `Bearer ${env.GITHUB_TOKEN}`, accept: 'application/vnd.github+json',
                 'x-github-api-version': '2022-11-28', 'user-agent': 'belch-bets-worker' } });
    if (r.status !== 204) throw new Error(`${mode} dispatch: GitHub said ${r.status}`);
  },
};

// Is a bet from today's picks (published picks.json) tipping in the next 20 minutes with no closing line yet?
async function closeDue(env, at) {
  const r = await env.ASSETS.fetch(new Request('https://site.local/picks.json'));
  if (!r.ok) return false;
  const site = await r.json(), ledger = site.record?.ledger || [];
  const closed = new Set(ledger.filter(b => b.date === site.date && b.close != null).map(b => b.player));
  const soon = at.getTime() + 20 * 60 * 1000;
  return (site.picks || []).some(p => !closed.has(p.player) && p.commence_time &&
    Date.parse(p.commence_time) > at.getTime() && Date.parse(p.commence_time) <= soon);
}

// Today's picks ran without a fresh injury report (none since 10 AM by noon): is one up now? At 3 PM, rerun anyway so
// the X post goes out. Report PDFs are named by ET time in 15-minute steps; a missing one answers 403.
async function lateReport(env, at, ny) {
  const r = await env.ASSETS.fetch(new Request('https://site.local/picks.json'));
  if (!r.ok) return false;
  const site = await r.json(), day = new Intl.DateTimeFormat('en-CA', { timeZone: 'America/New_York' }).format(at);
  if (site.date !== day || !['missing', 'early'].includes(site.slate?.report)) return false;
  if (ny.hour >= 15) return true;
  for (let m = ny.hour * 60 + ny.minute - ny.minute % 15; m >= 12 * 60; m -= 15) {
    const h = Math.floor(m / 60), h12 = String(h % 12 || 12).padStart(2, '0'), mm = String(m % 60).padStart(2, '0');
    const res = await fetch(`https://ak-static.cms.nba.com/referee/injury/Injury-Report_${day}_${h12}_${mm}${h < 12 ? 'AM' : 'PM'}.pdf`,
                            { method: 'HEAD' });
    if (res.ok) return true;
  }
  return false;
}
