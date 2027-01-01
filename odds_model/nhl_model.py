"""NHL shots-on-goal model, first pass: is a player's shot count predictable beyond simple averages?

Features use only games before the one predicted (what's known at noon): ice time (total, even strength, power play,
shorthanded) season-to-date and recent, shots and shot attempts per 60, shooting share of the team, last season,
team and opponent shot rates, rest, home/away, position. Two LightGBM models, walk-forward by season (train on every
earlier season, predict the next): ice time (regression), then shots (Poisson, with the predicted ice time as a feature).

Compared with: season-to-date shots per game (last season's before 5 games), and the last 10 games' average, each as a
Poisson mean. Scored on the played games of each test season: log-likelihood per game, MAE, and the Brier score of
"over" at the common lines 1.5, 2.5 and 3.5.

    python nhl_model.py
"""
import numpy as np
import pandas as pd
import lightgbm as lgb
from scipy.stats import poisson

from config import DATA

NHL = DATA / 'nhl'
TEST = [2023, 2024, 2025, 2026]          # season start years: 2023-24 ... 2026-27 (to date)
LINES = [1.5, 2.5, 3.5]


def base(d=None):
    """Played games (skater_games.parquet by default), plus any rows still to be played (future=True, stats blank)."""
    d = pd.read_parquet(NHL / 'skater_games.parquet') if d is None else d
    fut = d['future'].eq(True) if 'future' in d else False
    d = d[(d.timeOnIce > 0) | fut].copy()
    d['date'] = pd.to_datetime(d.gameDate)
    d['yr'] = d.season                                            # gameId // 1e6 = season start year
    d['D'] = (d.positionCode == 'D').astype(int)
    d['home'] = (d.homeRoad == 'H').astype(int)
    for c in ('timeOnIce', 'evTimeOnIce', 'ppTimeOnIce', 'shTimeOnIce'):
        d[c] = d[c] / 60.0                                        # minutes
    if 'totalShotAttempts' in d:                                  # the API has attempts from 2022-23 on only;
        d['att'] = d.totalShotAttempts                            # earlier seasons stay missing (LightGBM copes)
    else:
        print('shot attempts missing: using shots in their place')
        d['att'] = d.shots
    return d.sort_values(['playerId', 'date']).reset_index(drop=True)


def roll(g, col, n):
    return g[col].transform(lambda x: x.shift().rolling(n, min_periods=1).mean())


def features(d):
    # team and opponent context per game (sums over the team's skaters), then prior-game rolling
    tg = d.groupby(['gameId', 'teamAbbrev', 'opponentTeamAbbrev', 'date', 'yr'], as_index=False).agg(
        t_shots=('shots', 'sum'), t_att=('att', 'sum'), t_pp=('ppTimeOnIce', 'max'))
    opp = tg[['gameId', 'teamAbbrev', 't_shots', 't_att']].rename(
        columns={'teamAbbrev': 'opponentTeamAbbrev', 't_shots': 'o_shots', 't_att': 'o_att'})
    tg = tg.merge(opp, on=['gameId', 'opponentTeamAbbrev'])      # o_* = what the opponent shot in that game
    tg = tg.sort_values('date')
    gt = tg.groupby(['teamAbbrev', 'yr'])
    tg['team_sf'] = gt.t_shots.transform(lambda x: x.shift().expanding().mean())
    tg['team_sf10'] = gt.t_shots.transform(lambda x: x.shift().rolling(10, min_periods=1).mean())
    tg['team_sa'] = gt.o_shots.transform(lambda x: x.shift().expanding().mean())   # shots the team allows
    tg['team_sa10'] = gt.o_shots.transform(lambda x: x.shift().rolling(10, min_periods=1).mean())
    tg['team_pp'] = gt.t_pp.transform(lambda x: x.shift().rolling(10, min_periods=1).mean())
    tg['team_gp'] = gt.cumcount()
    tg['rest'] = tg.groupby('teamAbbrev').date.diff().dt.days.clip(upper=5)
    o = tg[['gameId', 'teamAbbrev', 'team_sa', 'team_sa10', 'team_sf', 'team_pp']].rename(columns={
        'teamAbbrev': 'opponentTeamAbbrev', 'team_sa': 'opp_sa', 'team_sa10': 'opp_sa10', 'team_sf': 'opp_sf',
        'team_pp': 'opp_pp'})
    d = d.merge(tg[['gameId', 'teamAbbrev', 'team_sf', 'team_sf10', 'team_sa', 'team_pp', 'team_gp', 'rest', 't_shots']],
                on=['gameId', 'teamAbbrev'], how='left').merge(o, on=['gameId', 'opponentTeamAbbrev'], how='left')
    d = d.sort_values(['playerId', 'date']).reset_index(drop=True)

    g = d.groupby(['playerId', 'yr'])
    d['gp'] = g.cumcount()
    for c, nm in (('timeOnIce', 'toi'), ('evTimeOnIce', 'ev'), ('ppTimeOnIce', 'pp'), ('shTimeOnIce', 'sh'),
                  ('shots', 'sog'), ('att', 'att')):
        d[f'{nm}_s'] = g[c].transform(lambda x: x.shift().expanding().mean())
        d[f'{nm}_10'] = roll(g, c, 10)
        d[f'{nm}_3'] = roll(g, c, 3)
    d['toi_last'] = g.timeOnIce.shift()
    d['pp_last'] = g.ppTimeOnIce.shift()
    d['sog60_s'] = d.sog_s / d.toi_s * 60
    d['sog60_10'] = d.sog_10 / d.toi_10 * 60
    d['att60_s'] = d.att_s / d.toi_s * 60
    d['att60_10'] = d.att_10 / d.toi_10 * 60
    before = lambda c: g[c].transform(lambda x: x.shift().cumsum())          # season sum over earlier games
    d['share'] = before('shots') / before('t_shots').replace(0, np.nan)
    d['days_off'] = d.groupby('playerId').date.diff().dt.days.clip(upper=30)
    # last season, per game
    ps = d.groupby(['playerId', 'yr']).agg(p_toi=('timeOnIce', 'mean'), p_pp=('ppTimeOnIce', 'mean'),
                                           p_sog=('shots', 'mean'), p_att=('att', 'mean'), p_gp=('shots', 'size')).reset_index()
    ps['yr'] += 1
    d = d.merge(ps, on=['playerId', 'yr'], how='left')
    # baselines
    d['b_season'] = np.where(d.gp >= 5, d.sog_s, d.p_sog.fillna(d.sog_s))
    d['b_l10'] = d.sog_10.fillna(d.b_season)
    return d


TOI_X = ['D', 'home', 'gp', 'toi_s', 'toi_10', 'toi_3', 'ev_s', 'ev_10', 'pp_s', 'pp_10', 'pp_3', 'sh_s', 'sh_10',
         'toi_last', 'pp_last', 'p_toi', 'p_pp', 'p_gp', 'team_pp', 'opp_pp', 'rest', 'days_off', 'team_gp']
SOG_X = TOI_X + ['toi_hat', 'sog_s', 'sog_10', 'sog_3', 'att_s', 'att_10', 'att_3', 'sog60_s', 'sog60_10', 'att60_s',
                 'att60_10', 'share', 'p_sog', 'p_att', 'team_sf', 'team_sf10', 'team_sa', 'opp_sa', 'opp_sa10', 'opp_sf']
P_TOI = dict(objective='regression', learning_rate=0.05, num_leaves=31, min_data_in_leaf=200, feature_fraction=0.8,
             bagging_fraction=0.8, bagging_freq=1, verbose=-1)
P_SOG = dict(P_TOI, objective='poisson')
PRED_COLS = ['gameId', 'playerId', 'date', 'yr', 'teamAbbrev', 'opponentTeamAbbrev', 'skaterFullName', 'gp',
             'shots', 'timeOnIce', 'toi_hat', 'mu', 'b_season']


def fit(params, X, y, rounds):
    return lgb.train(params, lgb.Dataset(X, y), rounds)


def score(y, mu):
    mu = np.clip(mu, 0.05, None)
    out = {'loglik': poisson.logpmf(y, mu).mean(), 'MAE': np.abs(y - mu).mean()}
    for L in LINES:
        p = 1 - poisson.cdf(np.floor(L), mu)
        out[f'Brier>{L}'] = ((p - (y > L)) ** 2).mean()
    return out


def main():
    d = features(base())
    d = d[d.yr >= 2020]                                           # 2019-20 only feeds last-season features
    rows, toi_rows, preds = [], [], []
    for yr in TEST:
        tr, te = d[d.yr < yr].copy(), d[d.yr == yr].copy()
        if te.empty:
            continue
        mt = fit(P_TOI, tr[TOI_X], tr.timeOnIce, 600)
        # in-sample ice time for training rows would leak; use out-of-fold by season for the training set
        tr['toi_hat'] = np.nan
        for y2 in tr.yr.unique():
            m2 = fit(P_TOI, tr.loc[tr.yr != y2, TOI_X], tr.loc[tr.yr != y2, 'timeOnIce'], 600)
            tr.loc[tr.yr == y2, 'toi_hat'] = m2.predict(tr.loc[tr.yr == y2, TOI_X])
        te['toi_hat'] = mt.predict(te[TOI_X])
        ms = fit(P_SOG, tr[SOG_X], tr.shots, 800)
        te['mu'] = ms.predict(te[SOG_X])
        ok = te.b_season.notna() & (te.gp >= 1)
        t = te[ok]
        preds.append(t[PRED_COLS])
        toi_base = np.where(t.gp >= 5, t.toi_s, t.p_toi.fillna(t.toi_s))
        toi_rows.append({'season': f'{yr}-{str(yr + 1)[2:]}', 'games': len(t),
                         'TOI MAE model': np.abs(t.timeOnIce - t.toi_hat).mean(),
                         'TOI MAE season avg': np.nanmean(np.abs(t.timeOnIce - toi_base)),
                         'TOI MAE last 10': np.nanmean(np.abs(t.timeOnIce - t.toi_10))})
        for name, mu in (('model', t.mu), ('season avg', t.b_season), ('last 10', t.b_l10)):
            rows.append({'season': f'{yr}-{str(yr + 1)[2:]}', 'method': name, 'n': len(t), **score(t.shots.values, mu.values)})
        if yr == TEST[-2]:
            imp = pd.Series(ms.feature_importance('gain'), index=SOG_X).sort_values(ascending=False)
            print('shots model, top features by gain:', ', '.join(imp.index[:10]))
    pd.set_option('display.width', 160)
    print(pd.DataFrame(toi_rows).round(3).to_string(index=False))
    r = pd.DataFrame(rows)
    print(r.round(4).to_string(index=False))
    r.to_csv(NHL / 'sog_walkforward.csv', index=False)
    pd.concat(preds).to_parquet(NHL / 'sog_preds.parquet')       # per player-game, for nhl_backtest.py


if __name__ == '__main__':
    main()
