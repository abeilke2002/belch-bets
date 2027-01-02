// The live hit-chance model in the browser (trained by live_model.py, trees in live_model.json, loaded only when a bet is
// live). From an ESPN summary it rebuilds where the player stands (minutes, on the floor and for how long, fouls, score
// margin, time gone) the same way live_states.py does for training, then gives P(the bet hits).
// NHL shots on goal: nhl_live_model.py, trees in live_model_nhl.json; where the skater stands comes straight from ESPN's
// live box score (ice time, shots, missed shots) and scoreboard (period, clock, score): chanceNHL().
(function (root) {
  let MODEL = null, LOADING = null;
  const load = () => MODEL ? Promise.resolve(MODEL) : (LOADING ||= fetch('live_model.json').then(r => r.ok ? r.json() : null)
    .then(m => (MODEL = m)).catch(() => null));

  const raw = (trees, x) => {
    let s = 0;
    for (const [F, V, L, R] of trees) { let i = 0; while (F[i] >= 0) i = x[F[i]] <= V[i] ? L[i] : R[i]; s += V[i]; }
    return s;
  };
  // P(X >= need) for a negative binomial with mean mu, Var = mu + alpha mu^2
  function nbAtLeast(mu, alpha, need) {
    if (need <= 0) return 1;
    mu = Math.max(mu, 1e-6);
    const r = 1 / Math.max(alpha, 1e-6), p = r / (r + mu);
    let pmf = Math.pow(p, r), cdf = pmf;
    for (let x = 0; x < need - 1; x++) { pmf *= (x + r) / (x + 1) * (1 - p); cdf += pmf; }
    return Math.min(Math.max(1 - cdf, 0), 1);
  }

  // the honest chance from the raw one: a monotone map fit on held-out games (live_model.py calib_fit; it pulls in the
  // tails, where the raw model was too sure). Older model files carry a straight-line (Platt) fit instead.
  function calibrate(mk, p) {
    const z = Math.log(Math.min(Math.max(p, 1e-6), 1 - 1e-6) / Math.min(Math.max(1 - p, 1e-6), 1));
    if (mk.calib) {
      const [X, Y] = mk.calib;
      if (z <= X[0]) return Y[0];
      if (z >= X[X.length - 1]) return Y[Y.length - 1];
      let lo = 0, hi = X.length - 1;
      while (hi - lo > 1) { const m = (lo + hi) >> 1; if (X[m] <= z) lo = m; else hi = m; }
      return X[hi] === X[lo] ? Y[hi] : Y[lo] + (Y[hi] - Y[lo]) * (z - X[lo]) / (X[hi] - X[lo]);
    }
    if (mk.platt) return 1 / (1 + Math.exp(-(mk.platt[0] * z + mk.platt[1])));
    return p;
  }
  // what the app shows: 1% to 99% while a bet is live (a lock only once it's decided)
  const shown = p => Math.min(99, Math.max(1, Math.round(p * 100)));

  /* ---- where the player stands, from the play-by-play (live_states.py's replay, for one player) ---- */
  const clockS = c => { c = String(c ?? '0'); if (c.includes(':')) { const [m, s] = c.split(':').slice(-2); return (+m * 60 + +s) || 0; } return +c || 0; };
  const pLen = p => p <= 4 ? 720 : 300, pStart = p => 720 * Math.min(p - 1, 4) + 300 * Math.max(p - 5, 0);
  const elapsed = (p, c) => pStart(p) + pLen(p) - clockS(c);
  const isSub = pl => pl.ty === 'Substitution' && pl.who.length >= 2;
  const isFoul = pl => { const t = pl.ty || ''; return t.includes('Foul') && !t.includes('Turnover') && !t.includes('Technical') && !t.startsWith('Flagrant') && pl.who.length; };

  function startersOf(plays, p, teamOf) {
    const seen = [], cameIn = new Set();
    for (const pl of plays) {
      if (pl.p !== p) continue;
      if (isSub(pl)) { const [i, o] = pl.who; if (!cameIn.has(o) && !seen.includes(o)) seen.push(o); cameIn.add(i); continue; }
      if (['Full Timeout', 'Timeout', 'End Period', 'End Game'].includes(pl.ty) || (pl.ty || '').includes('Technical')) continue;
      for (const w of pl.who.slice(0, 2)) if (teamOf[w] && !cameIn.has(w) && !seen.includes(w)) seen.push(w);
    }
    const on = {}, out = new Set();
    for (const w of seen) { const t = teamOf[w]; on[t] = on[t] || 0; if (on[t] < 5) { on[t]++; out.add(w); } }
    return out;
  }

  // summary: ESPN /summary JSON; pid: the player's ESPN id; clock: the scoreboard's {period, displayClock} (the summary
  // has no clock). -> {t, margin, min, on, stint, pf, starter} or null
  function standing(summary, pid, clock) {
    const teamOf = {}, starter = {};
    for (const team of summary.boxscore?.players || []) for (const blk of team.statistics || []) for (const a of blk.athletes || []) {
      teamOf[a.athlete.id] = team.team.id; starter[a.athlete.id] = !!a.starter;
    }
    const comp = summary.header?.competitions?.[0], home = comp?.competitors?.find(c => c.homeAway === 'home')?.team?.id;
    const plays = (summary.plays || []).filter(x => x.period?.number).map(x => ({ p: x.period.number, c: x.clock?.displayValue, h: x.homeScore, a: x.awayScore,
      ty: x.type?.text, who: (x.participants || []).map(y => y.athlete?.id).filter(Boolean) }));
    if (!plays.length || !teamOf[pid]) return null;
    let on = false, since = 0, min = 0, pf = 0, tPrev = 0, cur = 0, h = 0, a = 0;
    const adv = t => { if (on) min += Math.max(t - tPrev, 0) / 60; tPrev = Math.max(t, tPrev); };
    for (const pl of plays) {
      if (pl.p !== cur) {
        adv(pStart(pl.p)); cur = pl.p;
        const now = startersOf(plays, pl.p, teamOf).has(pid);
        if (now !== on) since = pStart(pl.p);
        on = now;
      }
      const t = elapsed(pl.p, pl.c);
      adv(t);
      if (isSub(pl)) { if (pl.who[0] === pid) { on = true; since = t; } else if (pl.who[1] === pid) { on = false; since = t; } }
      else if (isFoul(pl) && pl.who[0] === pid) pf++;
      if (pl.h != null) { h = +pl.h; a = +pl.a; }
    }
    // the clock now: the scoreboard's, else the last play's
    const st = clock || comp?.status, tNow = st?.period ? Math.max(elapsed(st.period, st.displayClock), tPrev) : tPrev;
    adv(tNow);
    const mine = teamOf[pid] === home;
    return { t: Math.min(tNow / 60, 48), margin: mine ? h - a : a - h, min, on: on ? 1 : 0, stint: (tNow - since) / 60, pf, starter: starter[pid] ? 1 : 0 };
  }

  // the chance the bet hits. s: standing(); soFar: the stat so far (box score); prior: {stat, min} pregame (the bet model's)
  async function chance(market, side, line, s, soFar, prior) {
    const M = await load();
    const mk = M?.markets?.[market];
    if (!mk || !s) return null;
    const f = { t: s.t, margin: s.margin, amargin: Math.abs(s.margin), min: s.min, on: s.on, stint: s.stint, pf: s.pf, starter: s.starter,
                so_far: soFar, prior_min: prior.min, prior_stat: prior.stat };
    f.prior_rate = f.prior_stat / Math.max(f.prior_min, 4);
    f.min_left_exp = Math.max(f.prior_min - f.min, 0);
    const mu = Math.exp(raw(mk.trees, mk.features.map(k => f[k])));
    const bins = M.alpha_bins, i = Math.max(0, Math.min(mk.alpha.length - 1, bins.findIndex((b, j) => s.t >= b && s.t < bins[j + 1])));
    let over = nbAtLeast(mu, mk.alpha[i], Math.floor(line - soFar) + 1);
    if (over > 0 && over < 1) over = calibrate(mk, over);
    const mm = M.minutes, minsLeft = mm ? Math.max(raw(mm.trees, mm.features.map(k => f[k])), 0) : null;
    return { p: side === 'OVER' ? over : 1 - over, mu, minsLeft };
  }

  /* ---- NHL: shots on goal ---- */
  let NHL = null, NHL_LOADING = null;
  const loadNHL = () => NHL ? Promise.resolve(NHL) : (NHL_LOADING ||= fetch('live_model_nhl.json').then(r => r.ok ? r.json() : null)
    .then(m => (NHL = m)).catch(() => null));
  const mmss = v => { const [m, s] = String(v ?? '0').split(':'); return (+m || 0) + (+s || 0) / 60; };
  // clock: the scoreboard's {period, displayClock} (20-minute periods counting down; overtime counts as the 60th minute);
  // margin: the skater's team minus the other; st: his box score line (timeOnIce 'mm:ss', shotsMissed)
  function standingNHL(clock, margin, st) {
    if (!clock?.period) return null;
    const t = Math.min((clock.period - 1) * 20 + (20 - mmss(clock.displayClock)), 60);
    return { t: Math.max(t, 0), margin: +margin || 0, toi: mmss(st?.timeOnIce), miss: +st?.shotsMissed || 0 };
  }
  // the chance an NHL shots bet hits. s: standingNHL(); soFar: shots on goal so far; prior: {mu, toi} (the bet model's)
  async function chanceNHL(side, line, s, soFar, prior) {
    const M = await loadNHL(), mk = M?.markets?.shots;
    if (!mk || !s || !(prior.mu > 0) || !(prior.toi > 0)) return null;
    const f = { t: s.t, margin: s.margin, amargin: Math.abs(s.margin), toi: s.toi, so_far: soFar, miss: s.miss, prior_mu: prior.mu,
                prior_toi: prior.toi };
    f.toi_pace = s.t >= 5 ? s.toi / Math.max(s.t, 1) * 60 : prior.toi;
    f.toi_left_exp = Math.max(prior.toi * (60 - s.t) / 60, 0);
    f.prior_rate = prior.mu / Math.max(prior.toi, 5);
    const mu = Math.exp(raw(mk.trees, mk.features.map(k => f[k])));
    const bins = M.alpha_bins, i = Math.max(0, Math.min(mk.alpha.length - 1, bins.findIndex((b, j) => s.t >= b && s.t < bins[j + 1])));
    let over = nbAtLeast(mu, mk.alpha[i < 0 ? mk.alpha.length - 1 : i], Math.floor(line - soFar) + 1);
    if (over > 0 && over < 1) over = calibrate(mk, over);
    return { p: side === 'OVER' ? over : 1 - over, mu, minsLeft: null };
  }

  root.LiveModel = { load, chance, standing, shown, standingNHL, chanceNHL, _raw: raw, _nb: nbAtLeast, _calibrate: calibrate };
})(window);
