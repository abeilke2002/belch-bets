"""Game states from ESPN play-by-play (pull_espn_pbp.py): the training rows for the live hit-chance model (live_model.py).

For each game it replays the plays, keeping who is on the floor, the score, each player's minutes, points, rebounds,
assists and fouls, and takes a snapshot of every player who played every STEP game-minutes. Each snapshot also gets the
final numbers, so the model learns what's left (minutes and the stat) from where things stand.

The NBA doesn't log substitutions between quarters, so a quarter's starting five are the players who show up in its plays
before they're subbed in (and anyone subbed out first). check() compares the rebuilt minutes with the box score.

    python live_states.py            # build data/live_states.parquet
    python live_states.py --check    # how well minutes / stats match the box scores
"""
import argparse
import glob
import gzip
import json
from collections import defaultdict

import numpy as np
import pandas as pd

from config import DATA

STEP = 1.0                                   # minutes between snapshots
OUT = DATA / 'live_states.parquet'


def clock_s(c):
    """'11:31' / '45.3' / '0.0' -> seconds left in the period."""
    c = str(c or '0')
    try:
        if ':' in c:
            m, s = c.split(':')[-2:]                     # a few come as '0:11:31'
            return int(m) * 60 + float(s)
        return float(c)
    except ValueError:
        return 0.0


def period_len(p):
    return 720 if p <= 4 else 300


def period_start(p):
    return 720 * min(p - 1, 4) + 300 * max(p - 5, 0)


def elapsed(p, c):
    return period_start(p) + period_len(p) - clock_s(c)


def is_sub(pl):
    return pl['ty'] == 'Substitution' and len(pl['who']) >= 2


def is_foul(pl):
    t = pl['ty'] or ''
    return 'Foul' in t and 'Turnover' not in t and 'Technical' not in t and 'Flagrant' not in t.split()[0:1] and pl['who']


def is_reb(pl):
    return 'Rebound' in (pl['ty'] or '') and pl['who']


def period_starters(plays, p, team_of):
    """The five per team on the floor when period p starts."""
    seen, came_in = [], set()
    for pl in plays:
        if pl['p'] != p:
            continue
        if is_sub(pl):
            i, o = pl['who'][0], pl['who'][1]
            if o not in came_in and o not in seen:
                seen.append(o)
            came_in.add(i)
            continue
        if pl['ty'] in ('Full Timeout', 'Timeout', 'End Period', 'End Game') or 'Technical' in (pl['ty'] or ''):
            continue                                   # techs can hit players on the bench
        for w in pl['who'][:2]:
            if w in team_of and w not in came_in and w not in seen:
                seen.append(w)
    on = defaultdict(list)
    for w in seen:
        if len(on[team_of[w]]) < 5:
            on[team_of[w]].append(w)
    return {w for v in on.values() for w in v}


def replay(g):
    """Snapshots for one game: a list of dicts, one per (player, snapshot time)."""
    team_of = {x['id']: x['team'] for x in g['players']}
    played = {x['id'] for x in g['players'] if not x['dnp']}
    starter = {x['id']: x['starter'] for x in g['players']}
    home = g['teams']['home']['id']
    plays = [pl for pl in g['plays'] if pl['p']]
    if not plays:
        return [], {}
    last_p = max(pl['p'] for pl in plays)
    end = period_start(last_p) + period_len(last_p)

    st = {w: dict(min=0.0, pts=0, reb=0, ast=0, pf=0, on=False, since=0.0) for w in played}
    on, t_prev, cur_p = set(), 0.0, 0
    score = {'h': 0, 'a': 0}
    snaps, next_snap = [], 0.0

    def advance(t):
        nonlocal t_prev, next_snap
        while next_snap <= t + 1e-9 and next_snap < end - 1e-9:
            dt = next_snap - t_prev
            for w in on:
                if w in st:
                    st[w]['min'] += dt / 60
            t_prev = next_snap
            take(next_snap)
            next_snap += STEP * 60
        dt = t - t_prev
        if dt > 0:
            for w in on:
                if w in st:
                    st[w]['min'] += dt / 60
            t_prev = t

    def take(t):
        if t >= 2880 - 1e-9:                          # overtime: rare, its own beast; the model covers regulation
            return
        for w, s in st.items():
            mine = home if team_of.get(w) == home else None
            margin = (score['h'] - score['a']) if team_of.get(w) == home else (score['a'] - score['h'])
            snaps.append(dict(pid=w, t=t / 60, margin=margin, min=s['min'], pts=s['pts'], reb=s['reb'], ast=s['ast'],
                              pf=s['pf'], on=int(w in on), stint=(t - s['since']) / 60, starter=int(starter.get(w, False)),
                              home=int(mine is not None)))

    for pl in plays:
        p = pl['p']
        if p != cur_p:                                 # new period: the clock runs from its start; set its five
            advance(period_start(p))
            cur_p = p
            new_on = period_starters(plays, p, team_of)
            t0 = period_start(p)
            for w in st:
                was, now = w in on, w in new_on
                if was != now:
                    st[w]['since'] = t0
            on = set(new_on)
        t = elapsed(p, pl['c'])
        advance(t)
        if is_sub(pl):
            i, o = pl['who'][0], pl['who'][1]
            on.discard(o)
            on.add(i)
            if o in st:
                st[o]['since'] = t
            if i in st:
                st[i]['since'] = t
        if pl['sc'] and pl['who']:
            w = pl['who'][0]
            if w in st:
                st[w]['pts'] += int(pl['sv'] or 0)
            if len(pl['who']) > 1 and 'assist' in (pl['tx'] or ''):
                a = pl['who'][1]
                if a in st:
                    st[a]['ast'] += 1
        elif is_reb(pl):
            w = pl['who'][0]
            if w in st:
                st[w]['reb'] += 1
        elif is_foul(pl):
            w = pl['who'][0]
            if w in st:
                st[w]['pf'] += 1
        if pl['h'] is not None:
            score['h'], score['a'] = int(pl['h']), int(pl['a'])
    advance(end)
    final = {w: dict(s) for w, s in st.items()}
    return snaps, final


def box_final(g):
    out = {}
    for x in g['players']:
        if x['dnp']:
            continue
        s = x['stats']
        try:
            out[x['id']] = dict(min=float(s.get('minutes') or 0), pts=int(s.get('points') or 0), reb=int(s.get('rebounds') or 0),
                                ast=int(s.get('assists') or 0), name=x['name'])
        except ValueError:
            pass
    return out


def files():
    return sorted(glob.glob(str(DATA / 'pbp' / '*' / '*.json.gz')))


def load(f):
    with gzip.open(f, 'rt') as fh:
        return json.load(fh)


def check(n=300):
    rows = []
    for f in files()[-n:]:
        g = load(f)
        _, fin = replay(g)
        box = box_final(g)
        for w, b in box.items():
            r = fin.get(w)
            if r:
                rows.append(dict(dmin=r['min'] - b['min'], dpts=r['pts'] - b['pts'], dreb=r['reb'] - b['reb'], dast=r['ast'] - b['ast']))
    d = pd.DataFrame(rows)
    print(f'{len(d)} player-games')
    for c in d:
        print(f"{c}: mean {d[c].mean():+.3f}  |err|>1: {(d[c].abs() > 1).mean():.1%}  |err|>3: {(d[c].abs() > 3).mean():.1%}")


def build():
    out = []
    for i, f in enumerate(files()):
        g = load(f)
        snaps, fin = replay(g)
        box = box_final(g)
        if not snaps:
            continue
        d = pd.DataFrame(snaps)
        # final numbers from the box score (the official ones bets settle on); the replay gives the running counts
        for k in ('min', 'pts', 'reb', 'ast'):
            d[f'fin_{k}'] = d['pid'].map(lambda w: box.get(w, {}).get(k, np.nan))
        d['game'] = g['id']
        d['date'] = g['date']
        d['name'] = d['pid'].map(lambda w: box.get(w, {}).get('name'))
        out.append(d)
        if i % 500 == 0:
            print(i, flush=True)
    df = pd.concat(out, ignore_index=True)
    df['season'] = df['date'].map(lambda s: f"{int(s[:4]) - (int(s[5:7]) < 8)}-{(int(s[:4]) - (int(s[5:7]) < 8) + 1) % 100:02d}")
    df.to_parquet(OUT, index=False)
    print(f'{len(df):,} snapshots from {df.game.nunique()} games -> {OUT}')


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('--check', action='store_true')
    a = ap.parse_args()
    check() if a.check else build()
