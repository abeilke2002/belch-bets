"""NHL shots-on-goal backtest against real noon lines: does the model beat the price at your four books?

Inputs: data/nhl/odds_raw/*_shots_on_goal.json (pull_nhl_odds.py) and data/nhl/sog_preds.parquet (nhl_model.py,
walk-forward: every prediction comes from a model trained on earlier seasons only).

For each player, line and side: the best noon price at DraftKings / FanDuel / BetMGM / Caesars, the market's
no-vig chance (average over those books that post both sides), and two model chances:
  raw      Poisson chance from the model's projected shots
  blended  logistic blend of the raw chance and the market's, fitted on earlier seasons only (walk-forward)
A bet is the side whose chance beats the price's break-even by at least the edge threshold; at most one bet per
player-game (the biggest edge). Players who didn't play are void (no action), as at the books.

    python nhl_backtest.py
"""
import glob
import json
import re
import unicodedata
from pathlib import Path

import numpy as np
import pandas as pd
from scipy.special import logit
from scipy.stats import poisson
from sklearn.linear_model import LogisticRegression

from config import BOOKS, DATA
from parse_odds import american_to_decimal
from selection import clustered_ci

NHL = DATA / 'nhl'
TEAMS = {'Anaheim Ducks': 'ANA', 'Arizona Coyotes': 'ARI', 'Boston Bruins': 'BOS', 'Buffalo Sabres': 'BUF',
         'Calgary Flames': 'CGY', 'Carolina Hurricanes': 'CAR', 'Chicago Blackhawks': 'CHI', 'Colorado Avalanche': 'COL',
         'Columbus Blue Jackets': 'CBJ', 'Dallas Stars': 'DAL', 'Detroit Red Wings': 'DET', 'Edmonton Oilers': 'EDM',
         'Florida Panthers': 'FLA', 'Los Angeles Kings': 'LAK', 'Minnesota Wild': 'MIN', 'Montreal Canadiens': 'MTL',
         'Nashville Predators': 'NSH', 'New Jersey Devils': 'NJD', 'New York Islanders': 'NYI', 'New York Rangers': 'NYR',
         'Ottawa Senators': 'OTT', 'Philadelphia Flyers': 'PHI', 'Pittsburgh Penguins': 'PIT', 'San Jose Sharks': 'SJS',
         'Seattle Kraken': 'SEA', 'St Louis Blues': 'STL', 'Tampa Bay Lightning': 'TBL', 'Toronto Maple Leafs': 'TOR',
         'Utah Hockey Club': 'UTA', 'Utah Mammoth': 'UTA', 'Vancouver Canucks': 'VAN', 'Vegas Golden Knights': 'VGK',
         'Washington Capitals': 'WSH', 'Winnipeg Jets': 'WPG'}
EDGES = [0.0, 0.02, 0.04, 0.06, 0.08]


def norm(s):
    s = unicodedata.normalize('NFKD', str(s)).encode('ascii', 'ignore').decode().lower()
    s = re.sub(r'\(.*?\)', '', s)                    # "Sebastian Aho (CAR)"
    return re.sub(r'[^a-z ]', '', s.replace('-', ' ')).replace(' jr', '').split()


def key(s):
    w = norm(s)
    return f'{w[0][:3]} {w[-1]}' if w else ''          # "mitch marner" ~ "mitchell marner"


ALIAS = {'yegor': 'egor', 'yevgeni': 'evgeni', 'yevgeny': 'evgeny', 'alexander': 'alex'}


def surname(s):
    """'e chinakhov' style: first initial + surname; a bare surname for a one-word name."""
    w = norm(s)
    if not w:
        return ''
    return w[0] if len(w) == 1 else f'{ALIAS.get(w[0], w[0])[0]} {w[-1]}'


def team(s):
    return TEAMS.get(unicodedata.normalize('NFKD', s).encode('ascii', 'ignore').decode().replace('.', ''))


def lines():
    """One row per (game, player, line): best over/under price at your books and the no-vig market chance."""
    rows = []
    for f in glob.glob(str(NHL / 'odds_raw' / '*_shots_on_goal.json')):
        r = json.load(open(f))
        d = r.get('data') or {}
        if not d.get('bookmakers'):
            continue
        date = r['_meta']['date']
        teams = {team(d['home_team']), team(d['away_team'])}
        for b in d['bookmakers']:
            if b['key'] not in BOOKS:
                continue
            for m in b['markets']:
                if m['key'] != 'player_shots_on_goal':
                    continue
                for o in m['outcomes']:
                    if o.get('point') is not None:
                        rows.append((date, d['id'], *sorted(t or '?' for t in teams), o['description'], o['point'],
                                     o['name'] == 'Over', b['key'], o['price']))
    x = pd.DataFrame(rows, columns=['date', 'event', 't1', 't2', 'player', 'line', 'over', 'book', 'price'])
    x['dec'] = american_to_decimal(x.price)
    g = ['date', 'event', 't1', 't2', 'player', 'line']
    best = x.pivot_table(index=g, columns='over', values='price', aggfunc='max')
    best = best.rename(columns={True: 'over_price', False: 'under_price'})
    for side, col in ((True, 'over_book'), (False, 'under_book')):      # which book had that best price
        y = x[x.over == side].sort_values('price').groupby(g).tail(1).set_index(g)
        best = best.join(y[['book']].rename(columns={'book': col}))
    pair = x.pivot_table(index=g + ['book'], columns='over', values='dec', aggfunc='max').dropna()
    pair['p'] = (1 / pair[True]) / (1 / pair[True] + 1 / pair[False])
    mkt = pair.groupby(level=g).p.mean().rename('p_mkt')
    books = x.groupby(g).book.nunique().rename('books')
    return best.join(mkt).join(books).reset_index()


def attach(L, P):
    """Match lines to model predictions by date, one of the game's two teams and name: first initial-ish + surname,
    then first initial + surname where that's unique on the team that night (Mike/Michael, JJ/John-Jason, Yegor/Egor),
    or surname alone for a surname-only line ("Heinen"). A different first initial never matches: that's a teammate or
    opponent with the same surname, and the lined player didn't play (a void)."""
    P = P.assign(date=P.date.dt.strftime('%Y-%m-%d'), k=P.skaterFullName.map(key), last=P.skaterFullName.map(surname))
    L = L.assign(k=L.player.map(key), last=L.player.map(surname))
    on = lambda c, t: dict(left_on=['date', c, t], right_on=['date', c, 'teamAbbrev'])
    m = pd.concat([L.merge(P.drop(columns='last'), **on('k', t)) for t in ('t1', 't2')])
    left = L[~L.set_index(['event', 'player']).index.isin(m.set_index(['event', 'player']).index)]
    uniq = P[~P.duplicated(['date', 'teamAbbrev', 'last'], keep=False)].drop(columns='k')
    m2 = pd.concat([left.drop(columns='k').merge(uniq, **on('last', t)) for t in ('t1', 't2')])
    one = left[~left['last'].str.contains(' ')].assign(last=lambda d: d['last'])        # surname-only lines
    bare = P.assign(last=P.skaterFullName.map(lambda x: (norm(x) or [''])[-1])).drop(columns='k')
    bare = bare[~bare.duplicated(['date', 'teamAbbrev', 'last'], keep=False)]
    m3 = pd.concat([one.drop(columns='k').merge(bare, **on('last', t)) for t in ('t1', 't2')])
    m2 = pd.concat([m2, m3])
    return pd.concat([m, m2]).drop_duplicates(['event', 'player', 'line']).drop(columns='last', errors='ignore')


def bets(m, col, edge):
    o = m[col] - 1 / american_to_decimal(m.over_price)
    u = (1 - m[col]) - 1 / american_to_decimal(m.under_price)
    b = m.assign(side_over=o >= u, edge=np.fmax(o.fillna(-1), u.fillna(-1)))
    b = b[b.edge >= edge].sort_values('edge', ascending=False).drop_duplicates(['gameId', 'playerId'])
    price = np.where(b.side_over, b.over_price, b.under_price)
    win = np.where(b.side_over, b.shots > b.line, b.shots < b.line)
    push = b.shots == b.line
    return b.assign(price=price, win=win, profit=np.where(push, 0, np.where(win, american_to_decimal(price) - 1, -1)))


def summary(b, label):
    r = {'model': label, 'bets': len(b), 'per day': round(len(b) / max(1, b.date.nunique()), 1),
         'win %': f'{b.win.mean():.1%}', 'avg price': f'{np.median(b.price):+.0f}'}
    if len(b) >= 30:
        mean, lo, hi = clustered_ci(b.profit.values, b.date.values)
        r['ROI'] = f'{mean:+.1%} [{lo:+.1%}, {hi:+.1%}]'
    for yr, u in b.groupby('yr').profit.sum().items():
        r[f'u {yr}-{str(yr + 1)[2:]}'] = f'{u:+.1f}'
    r['units'] = f'{b.profit.sum():+.1f}'
    r['overs'] = f'{b.side_over.mean():.0%}'
    return r


def main():
    L = lines()
    P = pd.read_parquet(NHL / 'sog_preds.parquet')
    m = attach(L, P)
    m = m[m.books >= 1].dropna(subset=['over_price', 'under_price']).copy()
    print(f'lines: {len(L):,} player-lines; matched to a played game with a prediction: {len(m):,} '
          f'({m.groupby(["event", "player"]).ngroups:,} player-games)')
    m['p_raw'] = 1 - poisson.cdf(np.floor(m.line), np.clip(m.mu, 0.05, None))
    m['y'] = (m.shots > m.line).astype(int)

    # calibration check of the raw chance (and of the market's) by bin
    m['bin'] = pd.cut(m.p_raw, [0, .2, .3, .4, .5, .6, .7, 1])
    print('\nRaw model chance of the over vs how often it happened:')
    print(m.groupby('bin', observed=True).agg(n=('y', 'size'), model=('p_raw', 'mean'), market=('p_mkt', 'mean'),
                                              actual=('y', 'mean')).round(3).to_string())

    # walk-forward blend: fit on earlier seasons' matched lines only
    m['p_blend'] = np.nan
    seasons = sorted(m.yr.unique())
    feats = lambda d: np.column_stack([logit(d.p_mkt.clip(.02, .98)), logit(d.p_raw.clip(.02, .98))])
    for yr in seasons[1:]:
        tr = m[(m.yr < yr) & m.p_mkt.notna()]
        te = (m.yr == yr) & m.p_mkt.notna()
        lr = LogisticRegression(C=1.0).fit(feats(tr), tr.y)
        m.loc[te, 'p_blend'] = lr.predict_proba(feats(m[te]))[:, 1]
        print(f'blend fitted on seasons before {yr}: weight market {lr.coef_[0][0]:.2f}, model {lr.coef_[0][1]:.2f}')
    ll = lambda p, y: -np.mean(y * np.log(p) + (1 - y) * np.log(1 - p))
    t = m[m.p_blend.notna()]
    print(f'\nlog loss on {len(t):,} lines (seasons after the first): market {ll(t.p_mkt.clip(.01, .99), t.y):.4f} | '
          f'raw model {ll(t.p_raw.clip(.01, .99), t.y):.4f} | blend {ll(t.p_blend, t.y):.4f}  (lower is better)')

    rows = []
    for col, label in (('p_raw', 'raw'), ('p_blend', 'blend')):
        d = m if col == 'p_raw' else t
        for e in EDGES:
            rows.append({'edge ≥': e, **summary(bets(d, col, e), label)})
    pd.set_option('display.width', 220)
    print('\nOne bet per player-game, best noon price at your books, flat 1u:')
    print(pd.DataFrame(rows).to_string(index=False))

    b = bets(t, 'p_blend', 0.04)
    if len(b):
        print('\nBlend, edge ≥ 4%: by side and line')
        print(b.groupby(['side_over', 'line']).agg(bets=('profit', 'size'), win=('win', 'mean'),
                                                   units=('profit', 'sum')).round(2).to_string())
    m.drop(columns='bin').to_parquet(NHL / 'sog_lines_matched.parquet')


BOOK_NAMES = {'draftkings': 'DraftKings', 'fanduel': 'FanDuel', 'betmgm': 'BetMGM', 'williamhill_us': 'Caesars'}


def site_seasons(min_edge=0.02, top=5):
    """site/seasons_shots.json for the Results page: the live rule (nhl_daily.py) on each backtest season with a blend."""
    m = pd.read_parquet(NHL / 'sog_lines_matched.parquet')
    m = m[m.p_blend.notna()]
    b = bets(m, 'p_blend', min_edge).sort_values('edge', ascending=False).drop_duplicates('gameId')
    b = b.groupby('date', group_keys=False).head(top).sort_values(['date', 'edge'], ascending=[True, False])
    out = []
    for yr, g in b.groupby('yr'):
        rows = [{'date': r.date, 'player': r.skaterFullName, 'team': r.teamAbbrev, 'opponent': r.opponentTeamAbbrev,
                 'market': 'shots', 'side': 'OVER' if r.side_over else 'UNDER', 'line': float(r.line),
                 'price': int(r.price), 'book': BOOK_NAMES.get(r.over_book if r.side_over else r.under_book, '?'),
                 'edge': round(float(r.edge), 4), 'stake': 1.0, 'result': 'win' if r.win else 'loss', 'points': int(r.shots),
                 'units': round(float(r.profit), 3)} for r in g.itertuples()]
        out.append({'season': f'{yr}-{str(yr + 1)[2:]}', 'kind': 'backtest', 'bets': rows,
                    'note': (f'Backtest against real noon lines: models trained on earlier seasons only, the model-market blend '
                             f'fitted on earlier seasons\' lines, edge {min_edge:.0%}+, one bet per game, the night\'s top {top}')})
    live = f'{pd.Timestamp.today().year - (pd.Timestamp.today().month < 8)}'
    out = [s for s in out if not s['season'].startswith(live)]          # the live season shows the posted bets instead
    path = Path(__file__).resolve().parent / 'site' / 'seasons_shots.json'
    path.write_text(json.dumps({'seasons': sorted(out, key=lambda s: s['season'], reverse=True)}))
    return {s['season']: (len(s['bets']), round(sum(x['units'] for x in s['bets']), 1)) for s in out}


if __name__ == '__main__':
    import sys
    if sys.argv[1:] == ['--site']:
        print(site_seasons())
    else:
        main()
