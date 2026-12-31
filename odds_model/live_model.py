"""The live hit-chance model: from where a game stands, the chance a player's points / rebounds / assists finish over a line.

Trained on ESPN play-by-play snapshots (live_states.py). For each market a gradient-boosted Poisson model predicts what the
player adds from here on (the stat still to come), from the time left, the score margin (blowouts: starters sit), his
fouls, whether he's on the floor and for how long, his minutes so far against his usual minutes, starter or bench, and his
pregame projection. A negative binomial around that mean (its spread fit by time left) turns it into P(final > line).
A second model predicts the minutes still to come (shown in the bet sheet).

The pregame projection is the bet model's own (its walk-forward backtest projections: points, rebounds, assists and
projected minutes, each season made by a model trained only on earlier seasons), so the live model learns how much our
number is worth as a game goes on, and in the app it starts from the same projection the bet was made on.
Train on 2023-24 and 2024-25, stop early and calibrate (Platt scaling of P(over)) on 2025-26 before January, test on
2025-26 from January on, and export that same tested model as compact JSON for the app (site/live_model.json).
For comparison it also trains the earlier version (season-average priors) on the same rows.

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
SPLIT = {'train': lambda d: d.season.isin(['2023-24', '2024-25']),
         'valid': lambda d: (d.season == '2025-26') & (d.date < '2026-01-01'),
         'test': lambda d: (d.season == '2025-26') & (d.date >= '2026-01-01')}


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
    return g[['game', 'pid', 'prior_min', 'prior_pts', 'prior_reb', 'prior_ast']].rename(columns=lambda c: c.replace('prior_', 'avg_') if c.startswith('prior_') else c)


def our_priors(df):
    """The bet model's backtest projections for each player-game (ESPN ids matched to NBA ids by date and name)."""
    from name_map import norm
    g = df[df['t'] == 0][['game', 'date', 'pid', 'name']].copy()
    pg = pd.read_parquet(DATA / 'player_games.parquet', columns=['GAME_DATE', 'player_name', 'PLAYER_ID'])
    pg['date'], pg['key'] = pg['GAME_DATE'].dt.strftime('%Y-%m-%d'), pg['player_name'].map(norm)
    pg = pg.drop_duplicates(['date', 'key']).drop_duplicates(['date', 'key', 'PLAYER_ID'])
    g['key'] = g['name'].map(norm)
    m = g.merge(pg[['date', 'key', 'PLAYER_ID']], on=['date', 'key'], how='left')
    ids = m.dropna(subset=['PLAYER_ID']).groupby('pid')['PLAYER_ID'].agg(lambda s: s.mode().iloc[0])    # an ESPN id is one player
    g['PLAYER_ID'] = g['pid'].map(ids)
    print(f"ESPN -> NBA ids: {g['PLAYER_ID'].notna().mean():.1%} of player-games matched")
    r = pd.read_parquet(DATA / 'stat_preds_rebounds_noon.parquet', columns=['PLAYER_ID', 'GAME_DATE', 'pred_minutes', 'proj'])
    a = pd.read_parquet(DATA / 'stat_preds_assists_noon.parquet', columns=['PLAYER_ID', 'GAME_ID', 'proj'])
    p = pd.read_parquet(DATA / 'noon_projections.parquet')
    ra = r.assign(GAME_ID=pd.read_parquet(DATA / 'stat_preds_rebounds_noon.parquet', columns=['GAME_ID'])['GAME_ID'])
    pr = ra.merge(a, on=['PLAYER_ID', 'GAME_ID'], suffixes=('_r', '_a')).merge(p, on=['PLAYER_ID', 'GAME_ID'])
    pr['date'] = pd.to_datetime(pr['GAME_DATE']).dt.strftime('%Y-%m-%d')
    pr = pr.rename(columns={'pred_minutes': 'our_min', 'pred_noon': 'our_pts', 'proj_r': 'our_reb', 'proj_a': 'our_ast'})
    out = g.merge(pr[['PLAYER_ID', 'date', 'our_min', 'our_pts', 'our_reb', 'our_ast']].drop_duplicates(['PLAYER_ID', 'date']),
                  on=['PLAYER_ID', 'date'], how='left')
    return out[['game', 'pid', 'our_min', 'our_pts', 'our_reb', 'our_ast']]


def use_priors(df, kind):
    """prior_min / prior_pts / ... from 'avg' (season averages) or 'our' (the bet model's projections)."""
    d = df.copy()
    for c in ('min', 'pts', 'reb', 'ast'):
        d['prior_' + c] = d[f'{kind}_{c}']
    return d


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
    df = df.merge(priors(df), on=['game', 'pid'], how='left').merge(our_priors(df), on=['game', 'pid'], how='left')
    return df[df['our_min'].notna()]               # rows with our projection only, so every version is tested on the same rows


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


OFFSETS = (-1, 0, 1)                                 # calibration lines: below, at and above our projection


def logit(p, eps=1e-6):
    return np.log(np.clip(p, eps, 1 - eps) / np.clip(1 - p, eps, 1))


def calib_fit(p_raw, hit, knots=80):
    """A monotone map from the model's raw P(over) to the honest one (isotonic regression on the log-odds), as at most
    `knots` points to interpolate between. Unlike a straight-line (Platt) fit it can bend in the tails, where the raw
    model was too sure (Jan 2027 check: at a stated 99.5%+ misses ran 3x what it claimed)."""
    from sklearn.isotonic import IsotonicRegression
    z = logit(p_raw)
    iso = IsotonicRegression(out_of_bounds='clip', y_min=0.001, y_max=0.999).fit(z, hit)
    xs, ys = iso.X_thresholds_, iso.y_thresholds_
    if len(xs) > knots:                                  # thin, keeping the ends (the tails are what matter)
        keep = np.unique(np.r_[0, np.linspace(0, len(xs) - 1, knots).round().astype(int), len(xs) - 1])
        xs, ys = xs[keep], ys[keep]
    return [round(float(x), 4) for x in xs], [round(float(y), 5) for y in ys]


def calib_apply(p_raw, knots):
    return np.interp(logit(p_raw), knots[0], knots[1])


def calib_rows(d, mu, alpha_bins_alpha, market):
    """Raw P(over) and the outcome for every undecided live snapshot, at each calibration line."""
    k = MARKETS[market]
    P, H = [], []
    for off in OFFSETS:
        line = np.floor(d['prior_' + k].values) + 0.5 + off
        need = np.floor(line - d[k].values).astype(int) + 1
        ok = (need > 0) & (d['t'].values > 0)
        P.append(nb_p_over(mu, alpha_bins_alpha, need)[ok]); H.append((d['fin_' + k].values > line)[ok])
    return np.concatenate(P), np.concatenate(H)


def fit_market(tr, va, market):
    """One market's model, NB spread and calibration (trees stop early on the validation rows)."""
    k = MARKETS[market]
    X, Xv = features(tr, market), features(va, market)
    y, yv = (tr['fin_' + k] - tr[k]).clip(lower=0), (va['fin_' + k] - va[k]).clip(lower=0)
    m, it = train(X, y, Xv, yv)
    muv = m.predict(Xv)
    A = alphas(va['t'].values, yv.values, muv)
    pv, hv = calib_rows(va, muv, alpha_of(va['t'].values, A), market)
    return dict(model=m, iters=it, alpha=A, calib=calib_fit(pv, hv), features=list(X.columns),
                imp=dict(zip(X.columns, m.feature_importance('gain').round())))


def p_over(fit, d, market, line):
    """Calibrated P(final > line) for each row, plus whether the bet is still undecided."""
    k = MARKETS[market]
    need = np.floor(line - d[k].values).astype(int) + 1
    p = nb_p_over(fit['model'].predict(features(d, market)), alpha_of(d['t'].values, fit['alpha']), need)
    return np.where(need <= 0, 1.0, calib_apply(p, fit['calib'])), need > 0


def trees_eval(trees, X):
    """The exported JSON trees on a numpy matrix (what the app computes), for checking a shipped model."""
    s = np.zeros(len(X))
    for F, V, L, R in trees:
        F, V, L, R = map(np.array, (F, V, L, R))
        idx = np.zeros(len(X), int)
        while True:
            f = F[idx]
            ii = np.where(f >= 0)[0]
            if not len(ii):
                break
            idx[ii] = np.where(X[ii, f[ii]] <= V[idx[ii]], L[idx[ii]], R[idx[ii]])
        s += V[idx]
    return s


def tail_table(q, win):
    bins = [0.5, 0.8, 0.9, 0.95, 0.98, 0.99, 0.995, 1.0001]
    d = pd.DataFrame({'q': q, 'win': win})
    d['bin'] = pd.cut(d['q'], bins, right=False)
    t = d.groupby('bin', observed=True).agg(n=('win', 'size'), said=('q', 'mean'), hit=('win', 'mean'))
    t['miss_x'] = (1 - t['hit']) / (1 - t['said'])
    return t


def recalibrate(df):
    """Refit the calibration of the shipped trees (site/live_model.json) on the validation rows, show the before / after
    on the test rows, and write it into the JSON. The trees and spreads stay exactly as tested."""
    M = json.loads(EXPORT.read_text())
    ours = use_priors(df, 'our')
    va, te = ours[SPLIT['valid'](ours)], ours[SPLIT['test'](ours)]
    for market, mk in M['markets'].items():
        A = mk['alpha']
        mu = lambda d: np.exp(trees_eval(mk['trees'], features(d, market)[mk['features']].values.astype(float)))
        av = lambda d: np.array(A)[np.clip(np.searchsorted(ALPHA_BINS, d['t'].values, side='right') - 1, 0, len(A) - 1)]
        pv, hv = calib_rows(va, mu(va), av(va), market)
        knots = calib_fit(pv, hv)
        pt, ht = calib_rows(te, mu(te), av(te), market)
        before = 1 / (1 + np.exp(-(mk['platt'][0] * logit(pt, 1e-4) + mk['platt'][1]))) if 'platt' in mk else pt
        after = calib_apply(pt, knots)
        for name, p in (('before (Platt)', before), ('after (refit)', after)):
            q = np.maximum(p, 1 - p); win = np.where(p >= 0.5, ht, ~ht)
            print(f'\n=== {market}: {name} · test rows · Brier {np.mean((p - ht) ** 2):.4f} ===')
            print(tail_table(q, win).round(4).to_string())
        mk['calib'] = knots
        mk.pop('platt', None)
    M['calibration'] = 'isotonic on 2025-26 to Dec, lines at projection -1/0/+1'
    EXPORT.write_text(json.dumps(M, separators=(',', ':')))
    print(f'\nwrote calibration into {EXPORT}')


def evaluate(df):
    ours, avg = use_priors(df, 'our'), use_priors(df, 'avg')
    tr, va, te = (ours[SPLIT[s](ours)] for s in ('train', 'valid', 'test'))
    tra, vaa, tea = (avg[SPLIT[s](avg)] for s in ('train', 'valid', 'test'))
    print(f'train {tr.game.nunique()} games, valid {va.game.nunique()}, test {te.game.nunique()}')
    report = {}
    for market, k in MARKETS.items():
        new, old = fit_market(tr, va, market), fit_market(tra, vaa, market)
        line = np.floor(te['prior_' + k].values) + 0.5          # a line at our projection, as the books' lines sit near it
        hit_all = te['fin_' + k].values > line
        p_new, und = p_over(new, te, market, line)
        p_old_ours, _ = p_over(old, te, market, line)            # the earlier version as the app ran it: fed our projection
        p_old_avg, _ = p_over(old, tea, market, line)            # the earlier version as trained: season averages
        need = np.floor(line - te[k].values).astype(int) + 1
        p_pace = nb_p_over(pace_mu(te, k), alpha_of(te['t'].values, new['alpha']), need)
        tt, mg, st = te['t'].values, te['margin'].abs().values, te['starter'].values
        br = lambda p, m: np.mean((p[m] - hit_all[m]) ** 2)
        rows = []
        for name, mask in [('at tip', tt == 0), ('live, all', und & (tt > 0)), ('1st half', und & (tt > 0) & (tt < 24)),
                           ('3rd qtr', und & (tt >= 24) & (tt < 36)), ('4th qtr', und & (tt >= 36)),
                           ('4th, margin 15+, starters', und & (tt >= 36) & (mg >= 15) & (st == 1))]:
            rows.append({'slice': name, 'n': int(mask.sum()), 'new': br(p_new, mask), 'old (app now)': br(p_old_ours, mask),
                         'old (as trained)': br(p_old_avg, mask), 'pace': br(p_pace, mask)})
        live = und & (tt > 0)
        cal = pd.DataFrame({'p': p_new[live], 'hit': hit_all[live]})
        cal['bin'] = pd.cut(cal['p'], np.linspace(0, 1, 11))
        report[market] = {**new, 'table': pd.DataFrame(rows),
                          'caltab': cal.groupby('bin', observed=True).agg(n=('hit', 'size'), said=('p', 'mean'), hit=('hit', 'mean'))}
    for market, r in report.items():
        print(f'\n=== {market} (trees {r["iters"]}) · Brier, lower is better ===')
        print(r['table'].round(4).to_string(index=False))
        print('calibration, new (test, live):')
        print(r['caltab'].round(3).to_string())
        imp = sorted(r['imp'].items(), key=lambda x: -x[1])
        print('importance:', ', '.join(f'{k} {v / sum(r["imp"].values()):.0%}' for k, v in imp[:8]))
    # remaining minutes (shown in the bet sheet), same split
    Xm, ym = features(tr, 'points')[MIN_FEATS], (tr['fin_min'] - tr['min']).clip(lower=0)
    Xmv, ymv = features(va, 'points')[MIN_FEATS], (va['fin_min'] - va['min']).clip(lower=0)
    mm, _ = train(Xm, ym, Xmv, ymv, params={**PARAMS, 'objective': 'regression', 'learning_rate': 0.4})
    Xmt, ymt = features(te, 'points')[MIN_FEATS], (te['fin_min'] - te['min']).clip(lower=0)
    print(f"\nminutes left: MAE {np.abs(mm.predict(Xmt) - ymt).mean():.2f} min (test), naive projection-minus-played {np.abs(Xmt['min_left_exp'] - ymt).mean():.2f}")
    report['_minutes'] = mm
    report['_test'] = te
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
    """The tested models as JSON for the app, plus test rows for checking the app's evaluator gives the same numbers."""
    model = {'version': 2, 'priors': 'bet model projections', 'trained': '2023-24, 2024-25', 'calibrated': '2025-26 to Dec',
             'tested': '2025-26 from Jan', 'alpha_bins': ALPHA_BINS, 'markets': {}}
    te = report['_test'].sample(300, random_state=1)
    check = []
    for market in MARKETS:
        r = report[market]
        model['markets'][market] = {'features': r['features'], 'alpha': [round(a, 4) for a in r['alpha']],
                                    'calib': r['calib'], 'trees': tree_json(r['model'])}
        X = features(te, market)
        check.append({'market': market, 'X': X.values.tolist(), 'mu': r['model'].predict(X).tolist()})
    model['minutes'] = {'features': MIN_FEATS, 'trees': tree_json(report['_minutes'], 3)}
    EXPORT.write_text(json.dumps(model, separators=(',', ':')))
    print(f'exported {EXPORT} ({EXPORT.stat().st_size / 1e3:.0f} KB)')
    (DATA / 'live_model_check.json').write_text(json.dumps(check))


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('--eval', action='store_true')
    ap.add_argument('--recalibrate', action='store_true', help='refit only the calibration of the shipped model')
    a = ap.parse_args()
    df = load()
    if a.recalibrate:
        recalibrate(df)
        raise SystemExit
    print(f'{len(df):,} snapshots, seasons {sorted(df.season.unique())}')
    report = evaluate(df)
    if not a.eval:
        export(df, report)
