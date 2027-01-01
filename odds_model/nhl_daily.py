"""NHL shots on goal, live: the noon bets and the morning results, on their own page (nhl.html) and record.

Runs inside the daily GitHub workflow after the NBA run, and never affects it (its own step, its own files):
  picks     noon ET: yesterday's stats, tonight's projected shots, the noon lines at your four books, the bets
  results   9 AM ET: yesterday's stats, grade the bets, tonight's games for the page
  train     on the Mac, after pull_nhl.py / nhl_backtest.py: fit the live models on every season, write the base data

The method is the backtest's (nhl_backtest.py, 2023-24 to 2026-27): the model's chance blended with the market's
no-vig chance (weights fitted on the backtest's lines), a bet where the blend beats the best price's break-even by
2%+, one per game, the day's top 5 by edge. Nearly all are unders.

Files (committed, so the cloud run has them): data/nhl_live/ (stats since last season, daily stat pulls, the noon
odds, the ledger) and data/models/nhl_*.{txt,json}. The page reads data/site/nhl.json and data/site/nhl_history/.
The Odds API key: ODDS_API_KEY_3 (GitHub secret), or odds_model/.odds_api_key_3 on the Mac.

    python nhl_daily.py train
    python nhl_daily.py picks [--date YYYY-MM-DD] [--deploy] [--dry]
    python nhl_daily.py results [--deploy]
"""
import argparse
import datetime as dt
import json
import os
import sys
from zoneinfo import ZoneInfo

import lightgbm as lgb
import numpy as np
import pandas as pd
import requests
from scipy.special import logit, expit
from scipy.stats import poisson

import nhl_backtest as NB
import nhl_model as NM
import pull_nhl
from config import DATA, ROOT
from parse_odds import american_to_decimal, american_to_prob

ET = ZoneInfo('America/New_York')
LIVE = DATA / 'nhl_live'
MODELS = DATA / 'models'
SITE = DATA / 'site'
HIST = SITE / 'nhl_history'
LEDGER = LIVE / 'ledger.json'
SPORT = 'icehockey_nhl'
MARKET = 'player_shots_on_goal'
BOOK_NAMES = {'draftkings': 'DraftKings', 'fanduel': 'FanDuel', 'betmgm': 'BetMGM', 'williamhill_us': 'Caesars'}
MIN_EDGE = 0.02          # blend chance minus the best price's break-even
TOP = 5                  # bets a day at most, one per game
PAPER = True             # tracked, not yet bet: the page says so (flip once the paper record looks right)


# ---------------------------------------------------------------- data

def now_et():
    return dt.datetime.now(ET)


def history():
    """Every played skater-game the live run knows: last season on (base) plus the daily pulls since."""
    parts = [pd.read_parquet(LIVE / 'base.parquet')] + [pd.read_parquet(p) for p in sorted((LIVE / 'days').glob('*.parquet'))]
    h = pd.concat([p for p in parts if len(p)], ignore_index=True)
    return h.drop_duplicates(['gameId', 'playerId'], keep='last')


def update(today):
    """Pull every day's stats from the last stored game day (again: late corrections) through yesterday."""
    h = history()
    last = str(h.gameDate.max())[:10]
    end = (today - dt.timedelta(days=1)).isoformat()
    if last > end:
        return 'stats: up to date'
    d = pull_nhl.days(last, end)
    if d.empty:
        return f'stats: no games {last} to {end}'
    (LIVE / 'days').mkdir(parents=True, exist_ok=True)
    for day, g in d.groupby(d.gameDate.astype(str).str[:10]):
        g.to_parquet(LIVE / 'days' / f'{day}.parquet')
    return f'stats: {d.gameId.nunique()} games, {last} to {end}'


def schedule(day):
    """The day's regular-season games from the NHL: id, start (UTC), teams, state."""
    r = requests.get(f'https://api-web.nhle.com/v1/schedule/{day}', timeout=30)
    r.raise_for_status()
    week = [w for w in r.json().get('gameWeek', []) if w.get('date') == str(day)]
    return [{'gameId': g['id'], 'start': g['startTimeUTC'], 'away': g['awayTeam']['abbrev'], 'home': g['homeTeam']['abbrev'],
             'state': g.get('gameState')} for w in week for g in w['games'] if g.get('gameType') == 2]


def future_rows(h, games, day):
    """Tonight's rows to project: each team's skaters from its most recent game (stats blank)."""
    rows = []
    h = h[h.timeOnIce > 0]
    for g in games:
        for team, opp, ha in ((g['home'], g['away'], 'H'), (g['away'], g['home'], 'R')):
            t = h[h.teamAbbrev == team]
            if t.empty:
                continue
            last = t[t.gameId == t.sort_values('gameDate').gameId.iloc[-1]]
            for r in last.itertuples():
                rows.append({'gameId': g['gameId'], 'playerId': r.playerId, 'gameDate': str(day), 'teamAbbrev': team,
                             'opponentTeamAbbrev': opp, 'homeRoad': ha, 'skaterFullName': r.skaterFullName,
                             'positionCode': r.positionCode, 'season': g['gameId'] // 1_000_000, 'future': True})
    return pd.DataFrame(rows)


def load_models():
    toi = lgb.Booster(model_file=str(MODELS / 'nhl_toi.txt'))
    sog = lgb.Booster(model_file=str(MODELS / 'nhl_sog.txt'))
    blend = json.loads((MODELS / 'nhl_blend.json').read_text())
    return toi, sog, blend


def project(day, games):
    """Tonight's projected ice time and shots for every skater on a team that plays."""
    h = history()
    fut = future_rows(h, games, day)
    if fut.empty:
        return fut
    d = NM.features(NM.base(pd.concat([h, fut], ignore_index=True)))
    t = d[d['future'].eq(True)].copy()
    t = t[t.gp >= 1]                                  # a first game of the season has nothing to go on
    toi, sog, _ = load_models()
    t['toi_hat'] = toi.predict(t[NM.TOI_X])
    t['mu'] = sog.predict(t[NM.SOG_X])
    return t


# ---------------------------------------------------------------- odds

def api_key():
    k = os.environ.get('ODDS_API_KEY_3')
    f = ROOT / '.odds_api_key_3'
    return k or (f.read_text().strip() if f.exists() else None)


def noon_odds(day):
    """The noon lines for tonight's games not yet started (1 credit each). A game's first snapshot is its record."""
    from odds_api import OddsAPI
    key = api_key()
    if not key:
        raise RuntimeError('no Odds API key for NHL (ODDS_API_KEY_3)')
    api = OddsAPI(key=key, max_credits=40)
    out = LIVE / 'odds' / str(day)
    out.mkdir(parents=True, exist_ok=True)
    now = dt.datetime.now(dt.timezone.utc)
    start = lambda e: dt.datetime.fromisoformat(e['commence_time'].replace('Z', '+00:00'))
    events = [e for e in api.get(f'/sports/{SPORT}/events', expected_cost=0) or []
              if start(e).astimezone(ET).date() == day and start(e) > now]
    new = 0
    for e in events:
        f = out / f"{e['id']}.json"
        if f.exists():
            continue
        data = api.get(f"/sports/{SPORT}/events/{e['id']}/odds", expected_cost=1, regions='us', markets=MARKET,
                       oddsFormat='american', includeLinks='true')
        f.write_text(json.dumps({'timestamp': now.strftime('%Y-%m-%dT%H:%M:%SZ'), 'data': data, '_meta': {'event': e}}))
        new += 1
    return f'odds: {len(events)} games, {new} new snapshots, credits left {api.remaining}'


def lines(day):
    """One row per (game, player, line): best over/under price at your books (with its bet-slip link), no-vig chance."""
    rows = []
    for f in sorted((LIVE / 'odds' / str(day)).glob('*.json')):
        r = json.loads(f.read_text())
        d = r.get('data') or {}
        e = r['_meta']['event']
        t1, t2 = sorted(NB.team(x) or '?' for x in (d.get('home_team', e['home_team']), d.get('away_team', e['away_team'])))
        for b in d.get('bookmakers', []):
            if b['key'] not in BOOK_NAMES:
                continue
            for m in b['markets']:
                if m['key'] != MARKET:
                    continue
                for o in m['outcomes']:
                    if o.get('point') is not None:
                        rows.append({'date': str(day), 'event': e['id'], 'commence_time': e['commence_time'], 't1': t1, 't2': t2,
                                     'player': o['description'], 'line': o['point'], 'over': o['name'] == 'Over',
                                     'book': b['key'], 'price': o['price'], 'link': o.get('link') or m.get('link') or b.get('link')})
    x = pd.DataFrame(rows)
    if x.empty:
        return x, x
    g = ['date', 'event', 'commence_time', 't1', 't2', 'player', 'line']
    out = []
    for k, grp in x.groupby(g):
        o, u = grp[grp.over], grp[~grp.over]
        if o.empty or u.empty:
            continue
        bo, bu = o.loc[o.price.idxmax()], u.loc[u.price.idxmax()]
        pair = o.merge(u, on='book', suffixes=('_o', '_u'))
        io, iu = 1 / american_to_decimal(pair.price_o), 1 / american_to_decimal(pair.price_u)
        out.append({**dict(zip(g, k)), 'over_price': int(bo.price), 'over_book': bo.book, 'over_link': bo.link,
                    'under_price': int(bu.price), 'under_book': bu.book, 'under_link': bu.link,
                    'p_mkt': float(np.mean(io / (io + iu))) if len(pair) else np.nan, 'books': int(grp.book.nunique())})
    return pd.DataFrame(out), x                      # x: every book's price, for the bet's detail sheet


# ---------------------------------------------------------------- the bets

def score(L, proj, blend):
    """Lines matched to tonight's projections, with the model's, the market's and the blended chance of each side."""
    P = proj.assign(date=pd.to_datetime(proj.date))
    m = NB.attach(L, P).dropna(subset=['p_mkt']).copy()
    if m.empty:
        return m
    m['p_raw'] = 1 - poisson.cdf(np.floor(m.line), np.clip(m.mu, 0.05, None))
    z = blend['intercept'] + blend['w_market'] * logit(m.p_mkt.clip(.02, .98)) + blend['w_model'] * logit(m.p_raw.clip(.02, .98))
    m['p_over'] = expit(z)
    eo = m.p_over - american_to_prob(m.over_price)
    eu = (1 - m.p_over) - american_to_prob(m.under_price)
    m['side'] = np.where(eo >= eu, 'OVER', 'UNDER')
    m['edge'] = np.fmax(eo, eu)
    return m.sort_values('edge', ascending=False).drop_duplicates(['gameId', 'playerId'])


def row(r):
    over = r.side == 'OVER'
    price = int(r.over_price if over else r.under_price)
    book = r.over_book if over else r.under_book
    return {'player': r.skaterFullName, 'playerId': int(r.playerId), 'gameId': int(r.gameId), 'team': r.teamAbbrev,
            'opp': r.opponentTeamAbbrev, 'home': bool(r.homeRoad == 'H'), 'commence_time': r.commence_time, 'side': r.side,
            'line': float(r.line), 'price': price, 'book': BOOK_NAMES.get(book, book),
            'link': NB_link(r.over_link if over else r.under_link), 'p': round(float(r.p_over if over else 1 - r.p_over), 4),
            'be': round(float(american_to_prob(price)), 4), 'edge': round(float(r.edge), 4), 'proj': round(float(r.mu), 2),
            'toi': round(float(r.toi_hat), 1), 'season': round(float(r.sog_s), 1) if pd.notna(r.sog_s) else None,
            'last10': round(float(r.sog_10), 1) if pd.notna(r.sog_10) else None,
            'mkt': round(float(r.p_mkt if over else 1 - r.p_mkt), 4), 'stake': 1.0}


def detail(b, r, raw, h, day):
    """What the app's bet sheet shows: every book's price for the side, the last 10 games, last 5 average."""
    over = b['side'] == 'OVER'
    mine = raw[(raw.event == r.event) & (raw.player == r.player) & (raw.over == over)]
    b['books'] = sorted(({'book': BOOK_NAMES.get(x.book, x.book), 'line': float(x.line), 'price': int(x.price),
                          'link': NB_link(x.link), 'edge': round(b['p'] - float(american_to_prob(x.price)), 4) if x.line == b['line'] else None}
                         for x in mine.itertuples()), key=lambda z: -999 if z['edge'] is None else -z['edge'])
    g = h[(h.playerId == b['playerId']) & (h.timeOnIce > 0) & (h.gameDate.astype(str) < str(day)) &
          (h.season == b['gameId'] // 1_000_000)].sort_values('gameDate').tail(10)
    b['recent'] = [{'d': pd.Timestamp(x.gameDate).strftime('%b %-d'), 'v': int(x.shots), 'min': int(round(x.timeOnIce / 60))}
                   for x in g.itertuples()]
    b['last5'] = round(float(g.shots.tail(5).mean()), 1) if len(g) else None
    return b


def NB_link(v):
    return v if isinstance(v, str) and v.startswith('http') else None


def choose(m):
    c = m[m.edge >= MIN_EDGE].drop_duplicates('gameId')
    return c.head(TOP)


# ---------------------------------------------------------------- ledger and site

def read_ledger():
    return json.loads(LEDGER.read_text()) if LEDGER.exists() else []


def write_ledger(L):
    LEDGER.write_text(json.dumps(L, indent=1))


def summary(L):
    done = [b for b in L if b.get('result') in ('win', 'loss')]
    units = sum(b.get('units') or 0 for b in L if b.get('result'))
    w = sum(b['result'] == 'win' for b in done)
    return {'bets': len(done), 'wins': w, 'losses': len(done) - w, 'units': round(units, 2),
            'roi': round(units / len(done), 4) if done else None}


def write_site(payload):
    HIST.mkdir(parents=True, exist_ok=True)
    L = read_ledger()
    payload['record'] = {'ledger': L, 'season': summary(L)}
    day = payload['date']
    (HIST / f'{day}.json').write_text(json.dumps({k: v for k, v in payload.items() if k not in ('record', 'tonight')}))
    (HIST / 'index.json').write_text(json.dumps(sorted(p.stem for p in HIST.glob('20*.json'))))
    latest = max(p.stem for p in HIST.glob('20*.json'))
    if day >= latest:
        (SITE / 'nhl.json').write_text(json.dumps(payload, indent=1, default=str))


def game_list(games):
    tip = lambda s: dt.datetime.fromisoformat(s.replace('Z', '+00:00')).astimezone(ET).strftime('%-I:%M %p')
    return [{'away': g['away'], 'home': g['home'], 'tip': tip(g['start']), 'start': g['start']} for g in games]


def run_picks(day, dry=False, force=False):
    made = HIST / f'{day}.json'
    if made.exists() and json.loads(made.read_text()).get('status') == 'ok' and not force:
        return f'{day}: NHL picks already made; noon bets stand'
    stamp = now_et()
    msgs = [update(day)]
    games = schedule(day)
    if not games:
        payload = {'date': str(day), 'updated': stamp.strftime('%Y-%m-%d %-I:%M %p'), 'status': 'ok', 'paper': PAPER,
                   'picks': [], 'board': [], 'games': [], 'message': 'No NHL games today.'}
        if not dry:
            write_site(payload)
        return f'{day}: no NHL games'
    proj = project(day, games)
    msgs.append(noon_odds(day) if not dry or api_key() else 'odds: skipped')
    L, raw = lines(day)
    _, _, blend = load_models()
    m = score(L, proj, blend) if len(L) and len(proj) else pd.DataFrame()
    h = history()
    picks = [detail(row(r), r, raw, h, day) for r in choose(m).itertuples()] if len(m) else []
    board = [row(r) for r in m.itertuples()] if len(m) else []          # every line the model projected, best edge first
    payload = {'date': str(day), 'updated': stamp.strftime('%Y-%m-%d %-I:%M %p'), 'status': 'ok', 'paper': PAPER,
               'picks': picks, 'board': board, 'games': game_list(games),
               'lines': {'players': int(L.player.nunique()) if len(L) else 0, 'matched': int(len(m))},
               'message': '' if picks else ('No lines posted yet.' if L.empty else
                                            f'No bets: best edge {m.edge.max():+.1%}, under the {MIN_EDGE:.0%} minimum.' if len(m) else
                                            'No lines matched a projection.')}
    if dry:
        return '\n'.join(msgs + [f'{day}: DRY RUN, {len(picks)} bet(s)'] +
                         [f"  {p['player']} {p['side']} {p['line']} @ {p['price']:+d} {p['book']} (edge {p['edge']:+.1%}, proj {p['proj']})" for p in picks])
    led = [b for b in read_ledger() if b['date'] != str(day)]
    led += [{'date': str(day), **p, 'result': None, 'shots': None, 'units': None} for p in picks]
    write_ledger(led)
    write_site(payload)
    return '\n'.join(msgs + [f'{day}: {len(picks)} NHL bet(s)'] +
                     [f"  BET {p['player']} {p['side']} {p['line']} shots @ {p['price']:+d} {p['book']} (edge {p['edge']:+.1%})" for p in picks])


def settle():
    """Grade every open bet whose game is in the stats: shots vs the line; a player who didn't play is void."""
    h = history()
    played = h[h.timeOnIce > 0].set_index(['gameId', 'playerId']).shots
    games_in = set(h.gameId)
    L, n = read_ledger(), 0
    for b in L:
        if b.get('result'):
            continue
        k = (b['gameId'], b['playerId'])
        if k in played.index:
            s = int(played.loc[k])
            win = s > b['line'] if b['side'] == 'OVER' else s < b['line']
            b.update(result='win' if win else 'loss', shots=s,
                     units=round(float(american_to_decimal(b['price']) - 1) * b['stake'] if win else -b['stake'], 3))
            n += 1
        elif b['gameId'] in games_in:                   # the game is in, the player isn't: scratched
            b.update(result='void', units=0.0)
            n += 1
    write_ledger(L)
    return n


def run_results(today):
    msg = update(today)
    n = settle()
    path = SITE / 'nhl.json'
    site = json.loads(path.read_text()) if path.exists() else {'date': str(today - dt.timedelta(days=1)), 'picks': [], 'status': 'ok'}
    try:
        if site.get('date') != str(today):
            site['tonight'] = {'date': str(today), 'games': game_list(schedule(today))}
    except Exception as e:
        print(f'tonight: skipped ({type(e).__name__}: {e})')
    L = read_ledger()
    site['record'] = {'ledger': L, 'season': summary(L)}
    path.write_text(json.dumps(site, indent=1, default=str))
    return f'{msg}; settled {n} NHL bet(s)'


# ---------------------------------------------------------------- training (on the Mac)

def train():
    d = NM.features(NM.base())
    d = d[d.yr >= 2020]
    mt = NM.fit(NM.P_TOI, d[NM.TOI_X], d.timeOnIce, 600)
    d['toi_hat'] = np.nan                               # out-of-fold ice time for the shots model, as in the backtest
    for y in d.yr.unique():
        m2 = NM.fit(NM.P_TOI, d.loc[d.yr != y, NM.TOI_X], d.loc[d.yr != y, 'timeOnIce'], 600)
        d.loc[d.yr == y, 'toi_hat'] = m2.predict(d.loc[d.yr == y, NM.TOI_X])
    ms = NM.fit(NM.P_SOG, d[NM.SOG_X], d.shots, 800)
    MODELS.mkdir(exist_ok=True)
    mt.save_model(str(MODELS / 'nhl_toi.txt'))
    ms.save_model(str(MODELS / 'nhl_sog.txt'))
    # the blend, on every backtest line (model chances there are walk-forward, as they'll be live: out of sample)
    from sklearn.linear_model import LogisticRegression
    m = pd.read_parquet(NM.NHL / 'sog_lines_matched.parquet').dropna(subset=['p_mkt'])
    X = np.column_stack([logit(m.p_mkt.clip(.02, .98)), logit(m.p_raw.clip(.02, .98))])
    lr = LogisticRegression(C=1.0).fit(X, m.y)
    blend = {'intercept': float(lr.intercept_[0]), 'w_market': float(lr.coef_[0][0]), 'w_model': float(lr.coef_[0][1]),
             'fitted_on': f'{len(m):,} backtest lines, {m.date.min()} to {m.date.max()}'}
    (MODELS / 'nhl_blend.json').write_text(json.dumps(blend, indent=1))
    # the stats the live run builds on: last season on
    sk = pd.read_parquet(NM.NHL / 'skater_games.parquet')
    cur = int(sk.season.max())
    LIVE.mkdir(exist_ok=True)
    sk[sk.season >= cur - 1].to_parquet(LIVE / 'base.parquet')
    return f"trained on {len(d):,} skater-games; blend {blend}; base {int((sk.season >= cur - 1).sum()):,} rows"


def deploy():
    import daily_pipeline as D
    from types import SimpleNamespace
    D.copy_pages(SimpleNamespace(site=SITE))
    return D.deploy(None)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('mode', choices=['picks', 'results', 'train'])
    ap.add_argument('--date', help='picks: the day (default today, ET)')
    ap.add_argument('--dry', action='store_true', help="picks: print the bets, write nothing")
    ap.add_argument('--force', action='store_true', help="picks: remake a day that already has picks")
    ap.add_argument('--deploy', action='store_true', help='publish the site afterwards')
    a = ap.parse_args()
    today = now_et().date()
    if a.mode == 'train':
        print(train())
        return
    if a.mode == 'picks':
        day = dt.date.fromisoformat(a.date) if a.date else today
        if not a.date and not a.dry and not 11 <= now_et().hour < 19:
            print(f'NHL picks at {now_et():%-I:%M %p} ET is outside 11 AM-7 PM; does nothing')
            return
        msg = run_picks(day, a.dry, a.force)
    else:
        msg = run_results(today)
    print(msg, flush=True)
    if a.deploy and not a.dry and 'already made' not in msg:
        print(deploy())
        try:                                            # X, once the page is live (post_x.py); never fails the run
            import post_x
            site = json.loads((SITE / 'nhl.json').read_text())
            print(post_x.post_nhl_picks(site) if a.mode == 'picks' else post_x.post_nhl_results(site))
        except Exception as e:
            print(f'X: NHL post skipped ({type(e).__name__}: {e})')


if __name__ == '__main__':
    try:
        main()
    except Exception as e:                              # its own step: say what broke, never take the NBA run down
        import traceback
        traceback.print_exc()
        print(f'NHL: failed ({type(e).__name__}: {e})')
        sys.exit(1)
