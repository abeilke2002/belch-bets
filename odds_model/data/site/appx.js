// The Today page's app extras, loaded after its inline script (it uses that script's DATA, LATEST, DATES, show(), result(),
// liveKey(), LIVE_STATE): tap a bet for its detail sheet, swipe left / right to change day, and the share card.
(() => {
  const { $, esc, sgn, pct, odds, cls, cap, short, tipET, MODEL, SPORT, marketOf, sportOf, settled, book } = NL;
  const pickFor = key => (DATA?.picks || []).find(p => liveKey(p) === key);

  /* ---------- sheets (the add-to-slip sheet's look; one open at a time) ---------- */
  function openSheet(sh) {
    document.documentElement.classList.add('sheet-open');
    sh.hidden = false;
    sh.querySelector('.panel').scrollTop = 0;
    requestAnimationFrame(() => { sh.classList.add('open'); sh.querySelector('.panel').focus({ preventScroll: true }); });
  }
  function closeSheet(sh) {
    if (!sh || sh.hidden) return;
    document.documentElement.classList.remove('sheet-open');
    sh.classList.remove('open');
    setTimeout(() => { if (!sh.classList.contains('open')) sh.hidden = true; }, 260);
  }
  document.addEventListener('click', e => {
    const sh = e.target.closest('.betsheet, .sharesheet');
    if (sh && e.target.closest('[data-close]')) closeSheet(sh);
  });
  document.addEventListener('keydown', e => { if (e.key === 'Escape') document.querySelectorAll('.betsheet, .sharesheet').forEach(closeSheet); });

  /* ---------- B. the bet detail sheet ---------- */
  const erf = x => { const t = 1 / (1 + 0.3275911 * Math.abs(x)), y = 1 - (((((1.061405429 * t - 1.453152027) * t) + 1.421413741) * t - 0.284496736) * t + 0.254829592) * t * Math.exp(-x * x); return x >= 0 ? y : -y; };
  const american = be => be < 0.5 ? Math.ceil(100 * (1 - be) / be) : Math.ceil(-100 * be / (1 - be));   // ceil: never a worse price than the cutoff
  const amStr = a => (a > 0 ? '+' : '−') + Math.abs(a);

  // the model's spread of outcomes, the line, and the side we bet shaded
  function curve(p, unit) {
    const mu = +p.proj, sd = +p.sigma;
    if (!(sd > 0) || !isFinite(mu)) return '';
    const W = 340, H = 130, pad = 10, lo = Math.max(0, mu - 3.2 * sd), hi = mu + 3.2 * sd, N = 80;
    const X = x => pad + (x - lo) / (hi - lo) * (W - 2 * pad), pdf = x => Math.exp(-0.5 * ((x - mu) / sd) ** 2);
    const Y = y => H - 26 - y * (H - 44);
    const pts = Array.from({ length: N + 1 }, (_, i) => lo + (hi - lo) * i / N);
    const path = pts.map((x, i) => `${i ? 'L' : 'M'}${X(x).toFixed(1)},${Y(pdf(x)).toFixed(1)}`).join('');
    const over = p.side === 'OVER', L = Math.min(Math.max(+p.line, lo), hi);
    const side = pts.filter(x => over ? x >= L : x <= L), edge = [L, ...side].sort((a, b) => a - b);
    const area = `M${X(edge[0]).toFixed(1)},${Y(0)}` + edge.map(x => `L${X(x).toFixed(1)},${Y(pdf(x)).toFixed(1)}`).join('') + `L${X(edge[edge.length - 1]).toFixed(1)},${Y(0)}Z`;
    const pl = X(+p.line), pm = X(mu), near = Math.abs(pl - pm) < 46;
    return `<figure class="bs-curve"><svg viewBox="0 0 ${W} ${H}" role="img" aria-label="Model projection ${mu} ${unit}, line ${p.line}: ${pct(p.p)} chance of the ${p.side.toLowerCase()}">
      <path class="area" d="${area}"/><path class="pdf" d="${path}"/><line class="base" x1="${pad}" x2="${W - pad}" y1="${Y(0)}" y2="${Y(0)}"/>
      <line class="ln" x1="${pl}" x2="${pl}" y1="12" y2="${Y(0)}"/><text x="${pl}" y="${H - 8}" text-anchor="middle">line ${p.line}</text>
      <line class="pj" x1="${pm}" x2="${pm}" y1="${Y(1)}" y2="${Y(0)}"/><text class="pjt" x="${pm}" y="${near ? 10 : Y(1) - 4}" text-anchor="${near ? (pm < pl ? 'end' : 'start') : 'middle'}" dx="${near ? (pm < pl ? -4 : 4) : 0}">proj ${mu}</text>
    </svg><figcaption>Shaded: the ${cap(p.side).toLowerCase()}, ${pct(p.p, 0)} by the model.</figcaption></figure>`;
  }

  // NHL shots: a count, so the chance of each number of shots (Poisson on the projection), the bet's side filled
  function countBars(p, unit) {
    const mu = +p.proj;
    if (!isFinite(mu) || mu <= 0) return '';
    const top = Math.max(Math.ceil(mu + 3 * Math.sqrt(mu)), Math.ceil(+p.line) + 2, 5);
    let f = Math.exp(-mu); const P = [];
    for (let k = 0; k <= top; k++) { P.push(f); f *= mu / (k + 1); }
    const over = p.side === 'OVER', big = Math.max(...P), H = 90;
    const bars = P.map((q, k) => { const mine = over ? k > p.line : k < p.line;
      return `<span class="bar${mine ? ' hit' : ''}" title="${k} ${unit}: ${(q * 100).toFixed(0)}%"><i style="height:${Math.max(2, q / big * H).toFixed(0)}px"></i><b>${(q * 100).toFixed(0)}%</b><em>${k}${k === top ? '+' : ''}</em></span>`; }).join('');
    const lineX = ((Math.floor(+p.line) + 1) / (top + 1) * 100).toFixed(1);
    return `<div class="bs-sec"><h4>Chance of each shot count <span>projection ${mu.toFixed(1)}; filled: the ${cap(p.side).toLowerCase()}</span></h4>
      <div class="bs-bars" style="--h:${H}px">${bars}</div>
      <p class="small">The line, ${p.line}, falls between ${Math.floor(+p.line)} and ${Math.floor(+p.line) + 1}. The bet's chance after the market blend: ${pct(p.p)}.</p></div>`;
  }

  function lastTen(p, unit) {
    const R = (p.recent || []).slice(-10);
    if (!R.length) return '';
    const over = p.side === 'OVER', top = Math.max(+p.line + 1, ...R.map(r => r.v)), hit = r => over ? r.v > p.line : r.v < p.line;
    const n = R.filter(hit).length, H = 92, lineY = H - (p.line / top) * H;
    const bars = R.map(r => `<span class="bar${hit(r) ? ' hit' : ''}" title="${esc(r.d)}: ${r.v} ${unit} in ${r.min} min${p.sport === 'nhl' ? ' on ice' : ''}"><i style="height:${Math.max(3, r.v / top * H).toFixed(0)}px"></i><b>${r.v}</b><em>${esc(r.d.split(' ')[1] || r.d)}</em></span>`).join('');
    return `<div class="bs-sec"><h4>Last ${R.length} games <span>${cap(p.side)} ${p.line} would have hit ${n} of ${R.length}</span></h4>
      <div class="bs-bars" style="--h:${H}px"><s style="top:${lineY.toFixed(0)}px"></s>${bars}</div></div>`;
  }

  function drivers(p, unit) {
    const X = DATA.explain?.[`${marketOf(p)}:${p.PLAYER_ID}`];
    if (!X?.proj?.drivers?.length) return '';
    const D = X.proj.drivers.filter(d => d.label !== 'Everything else').sort((a, b) => Math.abs(b.contrib) - Math.abs(a.contrib)).slice(0, 5);
    const big = Math.max(...D.map(d => Math.abs(d.contrib)), 0.01);
    const rows = D.map(d => `<div class="drv"><span class="l">${esc(d.label)}<em>${esc(d.value)}</em></span>
      <span class="b"><i class="${d.contrib >= 0 ? 'up' : 'dn'}" style="width:${(Math.abs(d.contrib) / big * 50).toFixed(1)}%"></i></span>
      <span class="v ${d.contrib >= 0 ? 'pos' : 'neg'}">${sgn(d.contrib)}</span></div>`).join('');
    const mins = X.minutes?.pred != null ? ` Projected minutes: <b>${(+X.minutes.pred).toFixed(1)}</b>.` : '';
    return `<div class="bs-sec"><h4>What moved the projection <span>each factor's push, in ${unit}</span></h4>${rows}
      <p class="small">${mins.trim()}</p></div>`;
  }

  function books(p) {
    const B = (p.books || []).slice().sort((a, b) => b.edge - a.edge);
    if (!B.length) return '';
    return `<div class="bs-sec"><h4>Every book <span>same side</span></h4>${B.map(b => `<div class="bsbook${b.book === p.book ? ' ours' : ''}">
      <span class="bk2">${book(b.book, b.link, p.sport)}</span><span>${b.line}</span><span class="pr">${odds(b.price)}</span>
      <span class="${b.edge >= 0.02 ? 'pos' : 'muted'}">${sgn(b.edge * 100)}%</span></div>`).join('')}</div>`;
  }

  // the hit chance through the game so far (0-48 minutes across, or 60 for hockey; 0-100% up), from tip at the bet model's number
  function chanceLine(p, live) {
    if (live?.hc == null) return '';
    const H = (live.hist || []).slice(), W = 340, h = 86, pad = 4, nhl = sportOf(p) === 'nhl', len = nhl ? 60 : 48, per = nhl ? 20 : 12;
    if (p.p != null) H.unshift({ t: 0, p: p.p });
    const X = t => pad + Math.min(t, len) / len * (W - 2 * pad), Y = v => 6 + (1 - v) * (h - 22);
    const pts = H.map(d => `${X(d.t).toFixed(1)},${Y(d.p).toFixed(1)}`).join(' '), last = H[H.length - 1];
    const q = (nhl ? [20, 40] : [12, 24, 36]).map(t => `<line class="q" x1="${X(t)}" x2="${X(t)}" y1="6" y2="${h - 16}"/><text x="${X(t)}" y="${h - 3}" text-anchor="middle">${nhl ? 'P' : 'Q'}${t / per + 1}</text>`).join('');
    const ml = live.minsLeft != null ? `<div><b>${live.minsLeft < 0.5 ? '<1' : '~' + Math.round(live.minsLeft)}</b><span>more minutes expected</span></div>` : '';
    return `<div class="bs-sec bs-live"><h4>Live hit chance <span>${nhl ? 'score, time left, ice time, shots so far' : 'score, time left, minutes, fouls'}</span></h4>
      <div class="bs-figs"><div><b>${LiveModel.shown(live.hc)}%</b><span>to hit now</span></div>${ml}
        ${p.p != null ? `<div><b>${Math.round(p.p * 100)}%</b><span>${nhl ? 'at puck drop' : 'at tip'}</span></div>` : ''}</div>
      ${H.length > 1 ? `<svg class="hcline" viewBox="0 0 ${W} ${h}" role="img" aria-label="Hit chance through the game, now ${LiveModel.shown(live.hc)}%">
        ${q}<line class="mid" x1="${pad}" x2="${W - pad}" y1="${Y(0.5)}" y2="${Y(0.5)}"/><text class="ml" x="${W - pad}" y="${Y(0.5) - 3}" text-anchor="end">50%</text>
        <polyline points="${pts}"/><circle cx="${X(last.t)}" cy="${Y(last.p)}" r="4"/></svg>` : ''}</div>`;
  }

  function betSheet(p) {
    const M = MODEL[marketOf(p)], unit = M.unit, R = result(p), live = LIVE_STATE[liveKey(p)];
    const be = p.be ?? (p.price > 0 ? 100 / (p.price + 100) : -p.price / (-p.price + 100)), edge = p.p != null ? p.p - be : p.edge;
    const floorBe = p.p != null ? p.p - 0.02 : null, floor = floorBe > 0 && floorBe < 1 ? american(floorBe) : null;
    const status = settled(R?.result) ? `${NL.pill(R.result)}${R.points != null ? ` <span class="small">${R.points} ${NL.unitFor(M.m, R.points)} · <span class="${cls(R.units)}">${NL.money(R.units)}</span></span>` : ''}`
      : live && live.v != null ? `<span class="small"><b>${live.v}</b> ${unit} · ${esc(live.min || '')} min · ${esc(live.detail || '')}</span>` : '';
    const tip = tipET(p.commence_time);
    return `<h3 id="bs-title">${esc(p.player)} <button class="textbtn" type="button" data-close>Done</button></h3>
      <p class="small bs-meta">${esc(p.team)} ${M.sport === 'nhl' && !p.home ? 'at' : 'vs'} ${esc(p.opp || p.opponent)}${tip ? ' · ' + tip : ''} · ${SPORT[M.sport].name} ${M.long.toLowerCase()} model</p>
      <div class="bs-bet"><span class="bl">${cap(p.side)} ${p.line} ${unit}${p.stake && p.stake !== 1 ? ` · ${p.stake}u` : ''}</span>
        <span class="px"><b>${odds(p.price)}</b> ${book(p.book, p.link, M.sport)}</span>${status ? `<span class="st">${status}</span>` : ''}</div>
      ${chanceLine(p, live)}
      ${M.sport === 'nhl' ? countBars(p, unit) : curve(p, unit)}
      <div class="bs-figs">
        ${p.p != null ? `<div><b>${pct(p.p)}</b><span>model's chance</span></div>` : ''}
        <div><b>${pct(be)}</b><span>price needs</span></div>
        <div><b class="${cls(edge * 100)}">${sgn(edge * 100)}%</b><span>edge</span></div>
      </div>
      ${floor != null && !settled(R?.result) ? `<p class="bs-floor">Still a bet down to <b>${amStr(floor)}</b> at ${p.line} (the 2% minimum edge).</p>` : ''}
      ${lastTen(p, unit)}
      <div class="bs-sec"><h4>Averages</h4><div class="bs-avg">
        <div><b>${p.proj != null ? (+p.proj).toFixed(1) : '–'}</b><span>projection</span></div><div><b>${p.season ?? '–'}</b><span>season</span></div>
        ${p.last10 != null ? `<div><b>${p.last10}</b><span>last 10</span></div>` : `<div><b>${p.last5 ?? '–'}</b><span>last 5</span></div>`}
        ${p.toi != null ? `<div><b>${p.toi}</b><span>ice time (min)</span></div>` : ''}</div></div>
      ${drivers(p, unit)}
      ${books(p)}
      ${p.why ? `<p class="small bs-why">${esc(p.why)}</p>` : ''}`;
  }

  $('bets').addEventListener('click', e => {
    if (e.target.closest('a, button')) return;                       // a sportsbook link opens the book, not the sheet
    const row = e.target.closest('.brow[data-key]'), p = row && pickFor(row.dataset.key);
    if (!p) return;
    $('bs-body').innerHTML = betSheet(p);
    openSheet($('betsheet'));
  });

  /* ---------- C. swipe left / right to change day ---------- */
  const go = (dir) => {
    const btn = $(dir === 'next' ? 'next' : 'prev');
    if (!DATA || btn.disabled) return;
    const date = DATES[DATES.indexOf(DATA.date) + (dir === 'next' ? 1 : -1)];
    if (!date) return;
    const run = () => show(date);
    if (!document.startViewTransition || matchMedia('(prefers-reduced-motion: reduce)').matches) return run();
    document.documentElement.dataset.swipe = dir;
    const t = document.startViewTransition(run);
    t.finished.finally(() => delete document.documentElement.dataset.swipe);
  };
  let sx = null, sy = 0, st = 0;
  addEventListener('touchstart', e => {
    sx = null;
    const t = e.touches[0];
    if (e.touches.length !== 1 || t.clientX < 24 || t.clientX > innerWidth - 24) return;   // the screen edges are iOS's back gesture
    if (e.target.closest('.slipsheet, .seg, .tabbar, input, select, textarea, .mswrap, .chart')) return;
    sx = t.clientX; sy = t.clientY; st = Date.now();
  }, { passive: true });
  addEventListener('touchend', e => {
    if (sx === null) return;
    const t = e.changedTouches[0], dx = t.clientX - sx, dy = t.clientY - sy;
    sx = null;
    if (Date.now() - st > 700 || Math.abs(dx) < 70 || Math.abs(dx) < 2 * Math.abs(dy)) return;
    go(dx < 0 ? 'next' : 'prev');                                     // swipe left: the next (later) day, like turning a page
  }, { passive: true });

  /* ---------- E. the share card: the shown day's bets (with results once in) as a picture ---------- */
  const shareBtn = $('sharebtn');
  const ready = () => { shareBtn.hidden = !(DATA?.picks || []).length; };
  document.addEventListener('nl:day', ready);
  ready();

  const img = src => new Promise(r => { const i = new Image(); i.onload = () => r(i); i.onerror = () => r(null); i.src = src; });
  const LOGO = { DraftKings: 'draftkings', FanDuel: 'fanduel', BetMGM: 'betmgm', Caesars: 'caesars' };
  function rrect(c, x, y, w, h, r) { c.beginPath(); c.moveTo(x + r, y); c.arcTo(x + w, y, x + w, y + h, r); c.arcTo(x + w, y + h, x, y + h, r); c.arcTo(x, y + h, x, y, r); c.arcTo(x, y, x + w, y, r); c.closePath(); }
  function fit(c, text, max) { let t = text; while (c.measureText(t).width > max && t.length > 3) t = t.slice(0, -2) + '…'; return t; }

  async function drawCard() {
    await document.fonts?.ready;
    const W = 1080, H = 1350, F = '"Libre Franklin", "Helvetica Neue", Arial, sans-serif';
    const cv = document.createElement('canvas'); cv.width = W; cv.height = H;
    const c = cv.getContext('2d');
    const css = getComputedStyle(document.documentElement), v = k => css.getPropertyValue(k).trim();
    const C = { bg: v('--bg') || '#0b0d10', ink: v('--ink') || '#eceef1', ink2: v('--ink-2') || '#b9bfc8', muted: v('--muted') || '#7f8794',
                line: v('--line-2') || '#2a3039', accent: v('--accent') || '#e8a35c', win: v('--win') || '#5cc68c', loss: v('--loss') || '#ee6d64' };
    const picks = (DATA.picks || []).slice().sort((a, b) => (a.commence_time || '').localeCompare(b.commence_time || '') || b.edge - a.edge);
    const logos = Object.fromEntries(await Promise.all(Object.entries(LOGO).map(async ([b, f]) => [b, await img(`img/${f}.png`)])));
    const stateOf = p => { const R = result(p); if (settled(R?.result)) return { s: R.result, v: R.points, u: R.units };
                           const L = LIVE_STATE[liveKey(p)]; return L ? { s: L.state, v: L.v } : { s: 'pre' }; };

    c.fillStyle = C.bg; c.fillRect(0, 0, W, H);
    c.fillStyle = C.accent; c.fillRect(0, 0, W, 10);
    // header
    c.textBaseline = 'alphabetic'; c.font = `800 46px ${F}`; c.fillStyle = C.ink; c.fillText('The Noon', 72, 112);
    c.fillStyle = C.accent; c.fillText('Line', 72 + c.measureText('The Noon ').width, 112);
    c.font = `500 34px ${F}`; c.fillStyle = C.muted; c.textAlign = 'right';
    c.fillText(new Date(DATA.date + 'T12:00:00').toLocaleDateString('en-US', { weekday: 'short', month: 'short', day: 'numeric' }), W - 72, 112);
    c.textAlign = 'left';
    const S = picks.map(stateOf), done = S.every(x => ['win', 'loss', 'void', 'push'].includes(x.s)), any = S.some(x => x.s === 'win' || x.s === 'loss');
    c.font = `800 84px ${F}`; c.fillStyle = C.ink;
    c.fillText(done ? 'Results' : any ? 'Tonight, live' : `${picks.length} bet${picks.length === 1 ? '' : 's'} tonight`, 72, 236);
    c.fillStyle = C.line; c.fillRect(72, 282, W - 144, 2);

    // rows
    const top = 300, bottom = H - 190, rowH = Math.min(150, (bottom - top) / Math.max(picks.length, 1)), k = Math.min(1, rowH / 130);
    picks.forEach((p, i) => {
      const y = top + i * rowH, mid = y + rowH / 2, M = MODEL[marketOf(p)], st = S[i];
      if (i) { c.fillStyle = C.line; c.fillRect(72, y, W - 144, 1); }
      c.font = `700 ${Math.round(42 * k)}px ${F}`; c.fillStyle = C.ink;
      c.fillText(fit(c, p.player, 560), 72, mid - 8 * k);
      c.font = `700 ${Math.round(34 * k)}px ${F}`; c.fillStyle = C.accent;
      const bl = `${cap(p.side)} ${p.line} ${M.unit}`; c.fillText(bl, 72, mid + 38 * k);
      let x = 72 + c.measureText(bl).width + 22 * k;
      c.font = `500 ${Math.round(30 * k)}px ${F}`; c.fillStyle = C.ink2;
      const lg = logos[p.book], ls = Math.round(34 * k);
      if (lg) { c.save(); rrect(c, x, mid + 38 * k - ls + 6 * k, ls, ls, 8 * k); c.clip(); c.drawImage(lg, x, mid + 38 * k - ls + 6 * k, ls, ls); c.restore(); x += ls + 10 * k; }
      c.fillText(`${odds(p.price)}`, x, mid + 38 * k);
      // right: result pill, or tip time
      const label = st.s === 'win' ? 'Won' : st.s === 'loss' ? 'Lost' : st.s === 'void' ? 'Void' : st.s === 'push' ? 'Push' : st.s === 'live' ? 'Live' : tipET(p.commence_time) || 'Tonight';
      const col = st.s === 'win' ? C.win : st.s === 'loss' ? C.loss : st.s === 'live' ? C.accent : C.muted;
      c.font = `700 ${Math.round(30 * k)}px ${F}`;
      const pw = c.measureText(label).width + 44 * k, ph = 56 * k, px = W - 72 - pw, py = mid - ph / 2 - (st.v != null ? 14 * k : 0);
      rrect(c, px, py, pw, ph, ph / 2);
      if (['win', 'loss'].includes(st.s)) { c.globalAlpha = 0.18; c.fillStyle = col; c.fill(); c.globalAlpha = 1; }
      else { c.strokeStyle = col; c.lineWidth = 2; c.stroke(); }
      c.fillStyle = col; c.textAlign = 'center'; c.fillText(label, px + pw / 2, py + ph / 2 + 11 * k);
      if (st.v != null) {
        c.font = `500 ${Math.round(26 * k)}px ${F}`; c.fillStyle = C.muted; c.textAlign = 'right';
        c.fillText(`${st.v} ${NL.unitFor(M.m, st.v)}${st.u != null ? ` · ${NL.money(st.u)}` : ''}`, W - 72, py + ph + 34 * k);
      }
      c.textAlign = 'left';
    });

    // footer: the night's total once anything's decided
    c.fillStyle = C.line; c.fillRect(72, H - 170, W - 144, 2);
    let w = 0, l = 0, u = 0;
    S.forEach((x, i) => { const p = picks[i], stake = p.stake ?? 1;
      if (x.s === 'win') { w++; u += x.u ?? stake * (p.price > 0 ? p.price / 100 : 100 / -p.price); }
      else if (x.s === 'loss') { l++; u += x.u ?? -stake; } });
    c.font = `800 56px ${F}`;
    if (w + l) {
      c.fillStyle = C.ink; c.fillText(`${w}–${l}`, 72, H - 84);
      c.fillStyle = u >= 0 ? C.win : C.loss; c.fillText(NL.money(u), 72 + c.measureText(`${w}–${l}  `).width, H - 84);
    } else { c.font = `600 36px ${F}`; c.fillStyle = C.ink2; c.fillText('Every bet at the noon price', 72, H - 92); }
    c.font = `500 30px ${F}`; c.fillStyle = C.muted; c.textAlign = 'right'; c.fillText('@NoonLineNBA', W - 72, H - 88);
    return new Promise(r => cv.toBlob(r, 'image/png'));
  }

  // a preview sheet, then Share (iOS needs the share call straight from a tap, so the picture is made first)
  const sheet = document.createElement('div');
  sheet.className = 'slipsheet sharesheet'; sheet.hidden = true;
  sheet.setAttribute('role', 'dialog'); sheet.setAttribute('aria-modal', 'true'); sheet.setAttribute('aria-label', 'Share these bets');
  sheet.innerHTML = `<div class="scrim" data-close></div><div class="panel" tabindex="-1"><div class="grab" aria-hidden="true"></div>
    <h3>Share <button class="textbtn" type="button" data-close>Done</button></h3><div class="shareprev"></div>
    <button class="slipbtn sharego" type="button" disabled>Share</button></div>`;
  document.body.appendChild(sheet);
  let FILE = null, URL_ = null;
  shareBtn.addEventListener('click', async () => {
    const prev = sheet.querySelector('.shareprev'), btn = sheet.querySelector('.sharego');
    prev.innerHTML = '<div class="skelcard"></div>'; btn.disabled = true; openSheet(sheet);
    const blob = await drawCard();
    FILE = new File([blob], `noon-line-${DATA.date}.png`, { type: 'image/png' });
    if (URL_) URL.revokeObjectURL(URL_);
    URL_ = URL.createObjectURL(blob);
    prev.innerHTML = `<img src="${URL_}" alt="The shown day's bets as a picture">`;
    const canShare = navigator.canShare && navigator.canShare({ files: [FILE] });
    btn.textContent = canShare ? 'Share' : 'Save picture'; btn.disabled = false;
  });
  sheet.querySelector('.sharego').addEventListener('click', async () => {
    if (!FILE) return;
    if (navigator.canShare && navigator.canShare({ files: [FILE] })) {
      try { await navigator.share({ files: [FILE] }); } catch (e) { /* cancelled */ }
    } else {
      const a = document.createElement('a'); a.href = URL_; a.download = FILE.name; document.body.appendChild(a); a.click(); a.remove();
    }
  });

  /* ---------- the morning recap: last night as full-screen slides (opens itself once in the app; a Recap button after) ---------- */
  const recapBtn = document.createElement('button');
  recapBtn.className = 'sharebtn'; recapBtn.type = 'button'; recapBtn.hidden = true;
  recapBtn.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M8 5v14l11-7z"/></svg>Recap';
  shareBtn.parentNode.insertBefore(recapBtn, shareBtn);
  const settledDay = () => { const P = DATA?.picks || []; return P.length > 0 && P.every(p => settled(result(p)?.result)); };
  const recapReady = () => {
    recapBtn.hidden = !settledDay();
    const app = document.documentElement.classList.contains('app');
    if (app && settledDay() && DATA.date === LATEST && DATA.date < NL.todayET() && NL.store.get('bb-recap') !== DATA.date) {
      NL.store.set('bb-recap', DATA.date);
      setTimeout(recap, 500);
    }
  };
  document.addEventListener('nl:day', recapReady);
  recapBtn.addEventListener('click', () => recap());

  function seasonLine() {
    const season = NL.seasonOf(DATA.date), by = {};
    for (const b of SITE_LEDGER) if (NL.seasonOf(b.date) === season && b.date <= DATA.date && settled(b.result)) by[b.date] = (by[b.date] || 0) + (b.units || 0);
    const days = Object.keys(by).sort();
    let c = 0; const pts = [0, ...days.map(d => (c += by[d]))];
    const W = 320, H = 120, lo = Math.min(0, ...pts), hi = Math.max(0, ...pts), X = i => i / Math.max(pts.length - 1, 1) * W, Y = v => 8 + (1 - (v - lo) / (hi - lo || 1)) * (H - 16);
    const line = pts.map((v, i) => `${X(i).toFixed(1)},${Y(v).toFixed(1)}`).join(' ');
    return { svg: `<svg class="rc-chart" viewBox="0 0 ${W} ${H}" aria-hidden="true"><line x1="0" x2="${W}" y1="${Y(0)}" y2="${Y(0)}"/><polyline points="${line}"/><circle cx="${X(pts.length - 1)}" cy="${Y(c)}" r="5"/></svg>`,
             t: NL.sum(SITE_LEDGER.filter(b => NL.seasonOf(b.date) === season && b.date <= DATA.date)), season };
  }

  function recap() {
    if (!settledDay()) return;
    const picks = DATA.picks.slice().sort((a, b) => (a.commence_time || '').localeCompare(b.commence_time || '') || b.edge - a.edge);
    const R = picks.map(result), t = NL.sum(R), S = seasonLine();
    const day = new Date(DATA.date + 'T12:00:00').toLocaleDateString('en-US', { weekday: 'long', month: 'long', day: 'numeric' });
    const slides = [
      { cls: t.units >= 0 ? 'up' : 'down', html: `<p class="rk">${esc(day)}</p><h2>${DATA.date === LATEST ? 'Last night' : 'That night'}</h2>
        <div class="rbig">${t.wins}–${t.losses}</div><div class="rmoney ${cls(t.units)}">${NL.money(t.units)}</div>
        <p class="rsub">${picks.length} bet${picks.length === 1 ? '' : 's'}${t.risked ? ` · ${sgn(t.roi * 100)}% on what was risked` : ''}</p>` },
      ...picks.map((p, i) => {
        const L = R[i], M = MODEL[marketOf(p)], v = L.points, won = L.result === 'win', over = p.side === 'OVER';
        const scale = Math.max(Math.floor(p.line) + 1, v ?? 0, 1), fill = v != null ? Math.min(v / scale, 1) * 100 : 0, mark = p.line / scale * 100;
        const lg = { DraftKings: 'draftkings', FanDuel: 'fanduel', BetMGM: 'betmgm', Caesars: 'caesars' }[p.book];
        return { cls: won ? 'up' : L.result === 'loss' ? 'down' : '', html: `<p class="rk">Bet ${i + 1} of ${picks.length} · ${esc(p.team)} vs ${esc(p.opp || p.opponent)}</p>
          <h2>${esc(p.player)}</h2><p class="rbet">${cap(p.side)} ${p.line} ${M.unit} <span>${odds(p.price)}${lg ? ` <img src="img/${lg}.png" alt="">` : ''} ${esc(p.book)}</span></p>
          <div class="rres ${won ? 'pos' : L.result === 'loss' ? 'neg' : ''}">${NL.RES[L.result] || ''}</div>
          ${v != null ? `<div class="rbar ${won ? 'win' : 'loss'}"><i style="width:${fill.toFixed(1)}%"></i><s style="left:${mark.toFixed(1)}%"></s></div>
          <p class="rstat"><b>${v}</b> ${NL.unitFor(M.m, v)} · needed ${over ? `${Math.floor(p.line) + 1}+` : `${Math.floor(p.line)} or fewer`}</p>` : ''}
          <div class="rmoney ${cls(L.units || 0)}">${NL.money(L.units || 0)}</div>` };
      }),
      { cls: S.t.units >= 0 ? 'up' : 'down', html: `<p class="rk">${esc(S.season)} season</p><h2>Season so far</h2>
        <div class="rbig${`${S.t.wins}${S.t.losses}`.length > 4 ? ' long' : ''}">${S.t.wins}–${S.t.losses}</div><div class="rmoney ${cls(S.t.units)}">${NL.money(S.t.units, 1)}</div>${S.svg}
        <p class="rsub">Every bet at the noon price · ${sgn(S.t.roi * 100)}% return</p>` },
      { cls: '', last: true, html: `<h2>That’s the night</h2><p class="rsub">Send it to the group chat.</p>
        <button class="slipbtn rshare" type="button">Share last night</button><button class="textbtn rdone" type="button">Done</button>` },
    ];
    const el = document.createElement('div');
    el.className = 'recap'; el.setAttribute('role', 'dialog'); el.setAttribute('aria-modal', 'true'); el.setAttribute('aria-label', 'Last night’s recap');
    el.innerHTML = `<div class="rbars">${slides.map(() => '<i><b></b></i>').join('')}</div><button class="rx" type="button" aria-label="Close">✕</button>
      <div class="rslide" aria-live="polite"></div><p class="rhint">Tap for next</p>`;
    document.body.appendChild(el);
    let i = 0, timer = null, held = false;
    const DUR = 5000, reduce = matchMedia('(prefers-reduced-motion: reduce)').matches;
    const close = () => { clearTimeout(timer); el.classList.remove('in'); setTimeout(() => el.remove(), 250); document.removeEventListener('keydown', key); };
    const go = n => {
      if (n >= slides.length) return close();
      i = Math.max(0, n);
      const sl = slides[i];
      el.className = 'recap in ' + sl.cls;
      el.querySelector('.rslide').innerHTML = sl.html;
      el.querySelectorAll('.rbars i').forEach((b, j) => { b.className = j < i || (sl.last && j === i) ? 'done' : j === i ? 'now' : ''; b.style.setProperty('--dur', DUR + 'ms'); });
      el.querySelector('.rhint').hidden = !!sl.last;
      clearTimeout(timer);
      if (!sl.last && !reduce) timer = setTimeout(() => !held && go(i + 1), DUR);
      if (sl.last) {
        el.querySelector('.rshare').onclick = () => { close(); shareBtn.click(); };
        el.querySelector('.rdone').onclick = close;
      }
    };
    el.addEventListener('click', e => {
      if (e.target.closest('.rx')) return close();
      if (e.target.closest('button')) return;
      go(e.clientX < innerWidth / 3 ? i - 1 : i + 1);
    });
    el.addEventListener('pointerdown', () => { held = true; el.classList.add('held'); });
    el.addEventListener('pointerup', () => { held = false; el.classList.remove('held'); if (!slides[i].last && !reduce) { clearTimeout(timer); timer = setTimeout(() => !held && go(i + 1), 2500); } });
    const key = e => { if (e.key === 'Escape') close(); if (e.key === 'ArrowRight') go(i + 1); if (e.key === 'ArrowLeft') go(i - 1); };
    document.addEventListener('keydown', key);
    requestAnimationFrame(() => go(0));
  }
})();
