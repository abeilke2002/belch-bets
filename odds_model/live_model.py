"""The live hit-chance model: from where a game stands, the chance a player's points / rebounds / assists finish over a line.

Trained on ESPN play-by-play snapshots (live_states.py). For each market a gradient-boosted Poisson model predicts what the
player adds from here on (the stat still to come), from the time left, the score margin (blowouts: starters sit), his
fouls, whether he's on the floor and for how long, his minutes so far against his usual minutes, starter or bench, and his
pregame rate. A negative binomial around that mean (its spread fit by time left) turns it into P(final > line).
A second model predicts the minutes still to come (shown in the bet sheet).

Train on 2024-25, stop early and calibrate (Platt scaling of P(over)) on 2025-26, test on 2026-27, and export that same
tested model as compact JSON for the app (site/live_model.json).

    python live_model.py            # evaluate, then export
    python live_model.py --eval     # evaluate only
"""
import argparse
import json

import lightgbm as lgb
import numpy as np
import pandas as pd
from scipy import stats
from scipy.optimize import minimize_scalar

from config import DATA, ROOT

STATES = DATA / 'live_states.parquet'
EXPORT = ROOT / 'site' / 'live_model.json'
MARKETS = {'points': 'pts', 'rebounds': 'reb', 'assists': 'ast'}
FEATS = ['t', 'margin', 'amargin', 'min', 'on', 'stint', 'pf', 'starter', 'so_far', 'prior_min', 'prior_stat', 'prior_rate', 'min_left_exp']
MIN_FEATS = ['t', 'margin', 'amargin', 'min', 'on', 'stint', 'pf', 'starter', 'prior_min', 'min_left_exp']
PARAMS = dict(objective='poisson', learning_rate=0.15, num_leaves=15, min_data_in_leaf=400, feature_fraction=0.9,
              bagging_fraction=0.7, bagging_freq=1, lambda_l2=1.0, verbose=-1, num_threads=8)
ALPHA_BINS = [0, 6, 12, 18, 24, 30, 36, 42, 48.01]      # elapsed-minute bins for the NB spread
SHRINK = 5                                           # games of weight on the fallback prior early in a season


def priors(df):
    """Each player-game's pregame expectations: season-to-date averages (before that game), shrunk toward last season's
    (or the league's starter / bench average) early on. The app uses the bet model's projection in their place."""
    g = df[df['t'] == 0][['game', 'date', 'season', 'pid', 'starter', 'fin_min', 'fin_pts', 'fin_reb', 'fin_ast']].copy()
    g = g.sort_values(['date', 'game'])
    cols = ['fin_min', 'fin_pts', 'fin_reb', 'fin_ast']
    grp = g.groupby(['season', 'pid'])
    n = grp.cumcount()
    std = grp[cols].transform(lambda s: s.shift().expanding().mean())
    last = g.groupby(['season', 'pid'])[cols].mean().reset_index()
    order = sorted(g['season'].unique())
    nxt = {s: order[i + 1] for i, s in enumerate(order[:-1])}
    last['season'] = last['season'].map(nxt)
    last = last.dropna(subset=['season']).rename(columns={c: 'last_' + c for c in cols})
    g = g.merge(last, on=['season', 'pid'], how='left')
    league = g.groupby('starter')[cols].mean()
    for c in cols:
        fb = g['last_' + c].fillna(g['starter'].map(league[c]))
        s = std[c].values
        g['prior_' + c[4:]] = np.where(n.values > 0, (np.nan_to_num(s) * n.values + fb * SHRINK) / (n.values + SHRINK), fb)
    return g[['game', 'pid', 'prior_min', 'prior_pts', 'prior_reb', 'prior_ast']]


def features(df, market):
    k = MARKETS[market]
    X = pd.DataFrame({'t': df['t'], 'margin': df['margin'], 'amargin': df['margin'].abs(), 'min': df['min'], 'on': df['on'],
                      'stint': df['stint'], 'pf': df['pf'], 'starter': df['starter'], 'so_far': df[k],
                      'prior_min': df['prior_min'], 'prior_stat': df['prior_' + k]})
    X['prior_rate'] = X['prior_stat'] / X['prior_min'].clip(lower=4)
    X['min_left_exp'] = (X['prior_min'] - X['min']).clip(lower=0)
    return X


def nb_p_over(mu, alpha, need):
    """P(remaining >= need) for a negative binomial with mean mu and Var = mu + alpha mu^2 (need: integer)."""
    mu = np.maximum(mu, 1e-6)
    r = 1 / np.maximum(alpha, 1e-6)
    p = r / (r + mu)
    return np.where(need <= 0, 1.0, stats.nbinom.sf(need - 1, r, p))


def fit_alpha(y, mu):
    nll = lambda a: -stats.nbinom.logpmf(y, 1 / a, (1 / a) / (1 / a + mu)).mean()
    return minimize_scalar(nll, bounds=(1e-4, 3), method='bounded').x


def alphas(t, y, mu):
    out = []
    for lo, hi in zip(ALPHA_BINS[:-1], ALPHA_BINS[1:]):
        m = (t >= lo) & (t < hi)
        out.append(float(fit_alpha(y[m], mu[m])) if m.sum() > 1000 else 0.05)
    return out


def alpha_of(t, A):
    return np.array(A)[np.clip(np.searchsorted(ALPHA_BINS, t, side='right') - 1, 0, len(A) - 1)]


def load():
    df = pd.read_parquet(STATES)
    df = df[df['fin_min'].notna() & (df['fin_min'] > 0)]
    df = df.merge(priors(df), on=['game', 'pid'], how='left')
    return df


def train(X, y, Xv=None, yv=None, rounds=None, params=PARAMS):
    d = lgb.Dataset(X, y)
    if Xv is not None:
        m = lgb.train(params, d, 1500, valid_sets=[lgb.Dataset(Xv, yv)], callbacks=[lgb.early_stopping(50, verbose=False)])
        return m, m.best_iteration
    return lgb.train(params, d, rounds), rounds


def pace_mu(df, k):
    """The naive baseline: his rate tonight (shrunk a little toward his pregame rate) x minutes at tonight's pace."""
    t = df['t'].clip(lower=1)
    min_left = df['min'] / t * (48 - df['t'])
    rate = (df[k] + df['prior_' + k] / df['prior_min'].clip(lower=4) * 6) / (df['min'] + 6)
    return (rate * min_left).clip(lower=0.01).values


def evaluate(df):
    tr, va, te = (df[df.season == s] for s in ('2024-25', '2025-26', '2026-27'))
    report, best = {}, {}
    for market, k in MARKETS.items():
        X, Xv, Xt = (features(d, market) for d in (tr, va, te))
        y, yv, yt = (d['fin_' + k] - d[k] for d in (tr, va, te))
        m, it = train(X, y.clip(lower=0), Xv, yv.clip(lower=0))
        best[market] = it
        muv, mut = m.predict(Xv), m.predict(Xt)
        A = alphas(va['t'].values, yv.clip(lower=0).values, muv)
        # Platt scaling on the validation season, same kind of lines
        lv = np.floor(va['prior_' + k].values) + 0.5
        nv = np.floor(lv - va[k].values).astype(int) + 1
        okv = (nv > 0) & (va['t'].values > 0)
        pv = nb_p_over(muv, alpha_of(va['t'].values, A), nv)[okv]
        zv = np.log(np.clip(pv, 1e-4, 1 - 1e-4) / np.clip(1 - pv, 1e-4, 1))
        from sklearn.linear_model import LogisticRegression
        lr = LogisticRegression(C=1e6).fit(zv.reshape(-1, 1), (va['fin_' + k].values > lv)[okv])
        cal_ab = (float(lr.coef_[0][0]), float(lr.intercept_[0]))
        platt = lambda p: 1 / (1 + np.exp(-(cal_ab[0] * np.log(np.clip(p, 1e-4, 1 - 1e-4) / np.clip(1 - p, 1e-4, 1)) + cal_ab[1])))
        # a line near his usual number, as the books set them; only snapshots where the bet isn't decided yet
        line = np.floor(te['prior_' + k].values) + 0.5
        need = np.floor(line - te[k].values).astype(int) + 1               # still to come for the over
        live = (need > 0) & (te['t'].values > 0)
        hit = (te['fin_' + k].values > line)[live]
        a = alpha_of(te['t'].values, A)
        p_raw = nb_p_over(mut, a, need)[live]
        p_model = platt(p_raw)
        p_pace = nb_p_over(pace_mu(te, k), a, need)[live]
        p0 = nb_p_over(np.maximum(te['prior_' + k].values - 0, 0.01), alpha_of(np.zeros(len(te)), A), np.floor(line).astype(int) + 1)[live]
        ll = lambda p, m: -np.mean(hit[m] * np.log(np.clip(p[m], 1e-6, 1)) + (1 - hit[m]) * np.log(np.clip(1 - p[m], 1e-6, 1)))
        br = lambda p, m: np.mean((p[m] - hit[m]) ** 2)
        tt, mg, st = te['t'].values[live], te['margin'].abs().values[live], te['starter'].values[live]
        rows = []
        for name, mask in [('all', np.ones_like(hit, bool)), ('1st half', tt < 24), ('3rd qtr', (tt >= 24) & (tt < 36)),
                           ('4th qtr', tt >= 36), ('4th, margin 15+', (tt >= 36) & (mg >= 15)),
                           ('4th, margin 15+, starters', (tt >= 36) & (mg >= 15) & (st == 1))]:
            rows.append(dict(slice=name, n=int(mask.sum()), model_brier=br(p_model, mask), raw_brier=br(p_raw, mask), pace_brier=br(p_pace, mask),
                             pregame_brier=br(p0, mask), model_ll=ll(p_model, mask), pace_ll=ll(p_pace, mask)))
        cal = pd.DataFrame({'p': p_model, 'hit': hit})
        cal['bin'] = pd.cut(cal['p'], np.linspace(0, 1, 11))
        report[market] = dict(table=pd.DataFrame(rows), caltab=cal.groupby('bin', observed=True).agg(n=('hit', 'size'), said=('p', 'mean'), hit=('hit', 'mean')),
                              alpha=A, iters=it, imp=dict(zip(X.columns, m.feature_importance('gain').round())),
                              model=m, platt=cal_ab, features=list(X.columns))
    for market, r in report.items():
        print(f'\n=== {market} (trees {r["iters"]}) ===')
        print(r['table'].round(4).to_string(index=False))
        print('calibration (test season):')
        print(r['caltab'].round(3).to_string())
        imp = sorted(r['imp'].items(), key=lambda x: -x[1])
        print('importance:', ', '.join(f'{k} {v / sum(r["imp"].values()):.0%}' for k, v in imp[:8]))
    # remaining minutes (shown in the bet sheet), same split
    Xm, ym = features(tr, 'points')[MIN_FEATS], (tr['fin_min'] - tr['min']).clip(lower=0)
    Xmv, ymv = features(va, 'points')[MIN_FEATS], (va['fin_min'] - va['min']).clip(lower=0)
    mm, _ = train(Xm, ym, Xmv, ymv, params={**PARAMS, 'objective': 'regression'})
    Xmt, ymt = features(te, 'points')[MIN_FEATS], (te['fin_min'] - te['min']).clip(lower=0)
    print(f"\nminutes left: MAE {np.abs(mm.predict(Xmt) - ymt).mean():.2f} min (test), naive prior-minus-played {np.abs(Xmt['min_left_exp'] - ymt).mean():.2f}")
    report['_minutes'] = mm
    return report


def tree_json(m, digits=4):
    """LightGBM trees as flat arrays: per tree, split feature (-1 = leaf), threshold or leaf value, left, right."""
    out = []
    for t in m.dump_model()['tree_info']:
        F, V, L, R = [], [], [], []

        def walk(n):
            i = len(F)
            F.append(-1); V.append(0); L.append(-1); R.append(-1)
            if 'leaf_value' in n:
                V[i] = round(n['leaf_value'], 6)
                return i
            assert n['decision_type'] == '<='
            F[i] = n['split_feature']; V[i] = float(n['threshold'])
            L[i] = walk(n['left_child']); R[i] = walk(n['right_child'])
            return i
        walk(t['tree_structure'])
        out.append([F, V, L, R])
    return out


def export(df, report):
    """The tested models (trained on 2024-25, calibrated on 2025-26) as JSON for the app, plus test rows for checking the
    app's evaluator gives the same numbers."""
    model = {'version': 1, 'trained': '2024-25', 'calibrated': '2025-26', 'alpha_bins': ALPHA_BINS, 'markets': {}}
    te = df[df.season == '2026-27'].sample(300, random_state=1)
    check = []
    for market in MARKETS:
        r = report[market]
        model['markets'][market] = {'features': r['features'], 'alpha': [round(a, 4) for a in r['alpha']],
                                    'platt': [round(x, 5) for x in r['platt']], 'trees': tree_json(r['model'])}
        X = features(te, market)
        check.append({'market': market, 'X': X.values.tolist(), 'mu': r['model'].predict(X).tolist()})
    model['minutes'] = {'features': MIN_FEATS, 'trees': tree_json(report['_minutes'], 3)}
    EXPORT.write_text(json.dumps(model, separators=(',', ':')))
    print(f'exported {EXPORT} ({EXPORT.stat().st_size / 1e3:.0f} KB)')
    (DATA / 'live_model_check.json').write_text(json.dumps(check))


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('--eval', action='store_true')
    a = ap.parse_args()
    df = load()
    print(f'{len(df):,} snapshots, seasons {sorted(df.season.unique())}')
    report = evaluate(df)
    if not a.eval:
        export(df, report)
