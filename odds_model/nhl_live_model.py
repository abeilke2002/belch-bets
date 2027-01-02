"""The NHL live hit-chance model: from where a game stands, the chance a skater's shots on goal finish over a line.

Same recipe as live_model.py (the NBA's). Snapshots every 2 minutes of game time from the NHL's play-by-play and shift
charts (pull_nhl_live.py), each with what the app can read from ESPN's live box score: time gone, the score margin, the
player's ice time so far, his shots on goal and missed shots so far; plus the bet model's pregame projection (shots and
ice time, walk-forward: each season's made by models trained on earlier seasons only). A gradient-boosted Poisson model
predicts the shots still to come; a negative binomial around it (spread fit by time gone) gives P(final > line), then a
monotone calibration fit on held-out games.

Train on 2024-25; stop early, fit the spread and calibrate on 2025-26 before January; test on 2025-26 from January on and
2026-27 to date. That tested model is exported for the app (site/live_model_nhl.json).

    python nhl_live_model.py            # build snapshots, evaluate, export
    python nhl_live_model.py --eval     # evaluate only
"""
import argparse
import glob
import json

import numpy as np
import pandas as pd

from config import DATA, ROOT
from live_model import calib_apply, calib_fit, fit_alpha, nb_p_over, tail_table, train, tree_json, trees_eval

NHL = DATA / 'nhl'
RAW = NHL / 'live_raw'
SNAPS = NHL / 'live_snaps.parquet'
EXPORT = ROOT / 'site' / 'live_model_nhl.json'
STEP = 2                                              # minutes between snapshots
ALPHA_BINS = [0, 10, 20, 30, 40, 50, 60.01]
FEATS = ['t', 'margin', 'amargin', 'toi', 'so_far', 'miss', 'prior_mu', 'prior_toi', 'toi_pace', 'toi_left_exp', 'prior_rate']
PARAMS = dict(objective='poisson', learning_rate=0.1, num_leaves=15, min_data_in_leaf=400, feature_fraction=0.9,
              bagging_fraction=0.7, bagging_freq=1, lambda_l2=1.0, verbose=-1, num_threads=8)
OFFSETS = (-1, 0, 1)


def game_snaps(gid, g, pri, final):
    """Snapshots for one game's projected skaters: t = 0, STEP, ... 58 minutes gone."""
    ev = pd.DataFrame(g['ev'], columns=['per', 's', 'kind', 'who', 'team'])
    ev['t'] = (ev.per - 1) * 20 + ev.s / 60
    sh = pd.DataFrame(g['shifts'], columns=['pid', 'team', 'per', 'a', 'b'])
    sh['ta'], sh['tb'] = (sh.per - 1) * 20 + sh.a / 60, (sh.per - 1) * 20 + sh.b / 60
    goals = ev[ev.kind == 'goal']
    team_of = sh.drop_duplicates('pid').set_index('pid').team.to_dict()
    rows = []
    ts = np.arange(0, 60, STEP)
    for r in pri.itertuples():
        tm = team_of.get(r.playerId)
        if tm is None:
            continue
        mine = ev[ev.who == r.playerId]
        sog_t = np.sort(mine[mine.kind.isin(['sog', 'goal'])].t.values)
        miss_t = np.sort(mine[mine.kind == 'miss'].t.values)
        s = sh[sh.pid == r.playerId]
        sa, sb = s.ta.values, s.tb.values
        gf, ga = np.sort(goals[goals.team == tm].t.values), np.sort(goals[goals.team != tm].t.values)
        for t in ts:
            toi = float(np.clip(np.minimum(sb, t) - sa, 0, None).sum())
            rows.append((gid, r.playerId, t, np.searchsorted(gf, t, 'right') - np.searchsorted(ga, t, 'right'), toi,
                         np.searchsorted(sog_t, t, 'right'), np.searchsorted(miss_t, t, 'right'), r.mu, r.toi_hat,
                         final.get(r.playerId)))
    return rows


def build():
    P = pd.read_parquet(NHL / 'sog_preds.parquet')
    P = P[P.yr >= 2024]
    rows = []
    for f in glob.glob(str(RAW / '*.json')):
        gid = int(f.split('/')[-1][:-5])
        pri = P[P.gameId == gid]
        if pri.empty:
            continue
        rows += game_snaps(gid, json.load(open(f)), pri, pri.set_index('playerId').shots.to_dict())
    d = pd.DataFrame(rows, columns=['gameId', 'playerId', 't', 'margin', 'toi', 'so_far', 'miss', 'prior_mu', 'prior_toi', 'fin'])
    d = d.merge(P[['gameId', 'playerId', 'date', 'yr']], on=['gameId', 'playerId'])
    d['date'] = pd.to_datetime(d.date).dt.strftime('%Y-%m-%d')
    d.to_parquet(SNAPS)
    return d


def features(d):
    X = pd.DataFrame({'t': d.t, 'margin': d.margin, 'amargin': d.margin.abs(), 'toi': d.toi, 'so_far': d.so_far,
                      'miss': d.miss, 'prior_mu': d.prior_mu, 'prior_toi': d.prior_toi})
    X['toi_pace'] = np.where(d.t >= 5, d.toi / d.t.clip(lower=1) * 60, d.prior_toi)      # full-game ice time at tonight's pace
    X['toi_left_exp'] = (d.prior_toi * (60 - d.t) / 60).clip(lower=0)
    X['prior_rate'] = d.prior_mu / d.prior_toi.clip(lower=5)
    return X[FEATS]


def alphas(t, y, mu):
    out = []
    for lo, hi in zip(ALPHA_BINS[:-1], ALPHA_BINS[1:]):
        m = (t >= lo) & (t < hi)
        out.append(float(fit_alpha(y[m], mu[m])) if m.sum() > 1000 else 0.05)
    return out


def alpha_of(t, A):
    """The NB spread for each snapshot's time gone (NHL bins; live_model's own alpha_of uses the NBA's 48-minute bins)."""
    return np.array(A)[np.clip(np.searchsorted(ALPHA_BINS, t, side='right') - 1, 0, len(A) - 1)]


def calib_rows(d, mu, a):
    P, H = [], []
    for off in OFFSETS:
        line = np.floor(d.prior_mu.values) + 0.5 + off
        line = np.maximum(line, 0.5)
        need = np.floor(line - d.so_far.values).astype(int) + 1
        ok = need > 0
        P.append(nb_p_over(mu, a, need)[ok]); H.append((d.fin.values > line)[ok])
    return np.concatenate(P), np.concatenate(H)


def naive_mu(d):
    """The baseline: the pregame projection for the time left (nothing learned from the game so far)."""
    return (d.prior_mu * (60 - d.t) / 60).clip(lower=0.01).values


def evaluate(d):
    tr = d[d.yr == 2024]
    va = d[(d.yr == 2025) & (d.date < '2026-01-01')]
    te = d[((d.yr == 2025) & (d.date >= '2026-01-01')) | (d.yr == 2026)]
    y = lambda x: (x.fin - x.so_far).clip(lower=0)
    m, it = train(features(tr), y(tr), features(va), y(va), params=PARAMS)
    muv = m.predict(features(va))
    A = alphas(va.t.values, y(va).values, muv)
    pv, hv = calib_rows(va, muv, alpha_of(va.t.values, A))
    cal = calib_fit(pv, hv)
    print(f'snapshots: train {len(tr):,}, valid {len(va):,}, test {len(te):,}; trees {it}; NB alpha by time {np.round(A, 3).tolist()}')
    # test: P(over) at lines around the projection, model vs the naive baseline (same NB spread)
    mut = m.predict(features(te))
    rows = []
    for name, mu in (('model', mut), ('pregame projection only', naive_mu(te))):
        P, H = calib_rows(te, mu, alpha_of(te.t.values, A))
        if name == 'model':
            P = calib_apply(P, cal)
            q = np.maximum(P, 1 - P)
            print('\ntest, how sure it said vs how often it was right (undecided bets):')
            print(tail_table(q, np.where(P >= 0.5, H, ~H)).round(3).to_string())
        P = np.clip(P, 1e-4, 1 - 1e-4)
        rows.append({'version': name, 'log loss': round(-np.mean(H * np.log(P) + (1 - H) * np.log(1 - P)), 4),
                     'Brier': round(np.mean((P - H) ** 2), 4), 'n': len(P)})
    print('\n' + pd.DataFrame(rows).to_string(index=False))
    # by time gone
    Pm, Hm = calib_rows(te, mut, alpha_of(te.t.values, A))
    Pm = calib_apply(Pm, cal)
    tt = np.concatenate([te.t.values[np.floor(np.maximum(np.floor(te.prior_mu.values) + .5 + o, .5) - te.so_far.values).astype(int) + 1 > 0] for o in OFFSETS])
    Pn, Hn = calib_rows(te, naive_mu(te), alpha_of(te.t.values, A))
    tb = pd.cut(tt, [0, 15, 30, 45, 60], right=False)
    bs = pd.DataFrame({'tb': tb, 'model': (Pm - Hm) ** 2, 'naive': (Pn - Hn) ** 2}).groupby('tb', observed=True).mean().round(4)
    print('\nBrier by minutes gone (lower is better):\n' + bs.to_string())
    imp = dict(zip(FEATS, m.feature_importance('gain').round()))
    print('\nfeature gain:', dict(sorted(imp.items(), key=lambda kv: -kv[1])))
    return dict(model=m, alpha=A, calib=cal, test=te)


def export(r):
    model = {'version': 1, 'sport': 'nhl', 'trained': '2024-25', 'calibrated': '2025-26 to Dec', 'tested': '2025-26 from Jan, 2026-27',
             'alpha_bins': ALPHA_BINS, 'markets': {'shots': {'features': FEATS, 'alpha': [round(a, 4) for a in r['alpha']],
                                                             'calib': r['calib'], 'trees': tree_json(r['model'])}}}
    EXPORT.write_text(json.dumps(model, separators=(',', ':')))
    X = features(r['test'].sample(300, random_state=1))
    gap = np.abs(np.exp(trees_eval(model['markets']['shots']['trees'], X.values)) - r['model'].predict(X)).max()
    print(f'exported {EXPORT} ({EXPORT.stat().st_size / 1e3:.0f} KB); exported trees vs LightGBM, max gap {gap:.2e}')
    (NHL / 'live_model_check.json').write_text(json.dumps({'X': X.values.tolist(), 'mu': r['model'].predict(X).tolist()}))


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('--eval', action='store_true')
    ap.add_argument('--rebuild', action='store_true', help='rebuild the snapshots from live_raw')
    a = ap.parse_args()
    d = build() if a.rebuild or not SNAPS.exists() else pd.read_parquet(SNAPS)
    r = evaluate(d)
    if not a.eval:
        export(r)
