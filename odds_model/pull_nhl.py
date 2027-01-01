"""Pull NHL regular-season per-game player stats (free, api.nhle.com stats REST) into data/nhl/.

Four reports, one row per player per game:
  skater/timeonice   total, even-strength, power-play and shorthanded TOI (seconds), shifts
  skater/realtime    shot attempts (total, missed, blocked by the opponent), hits, blocks, giveaways
  skater/summary     goals, assists, shots on goal, PP points, position
  goalie/summary     starts, shots against, saves, TOI
The API pages 100 rows at a time and filters by date, so each season is pulled month by month and cached as
data/nhl/raw/<report>/<YYYY-MM>.parquet (resumable; the current and previous month are always refreshed).
Then merged into data/nhl/skater_games.parquet and data/nhl/goalie_games.parquet.

    python pull_nhl.py                 # 2019-20 to today
    python pull_nhl.py --from 2025-10  # refresh from a month on
"""
import argparse
import datetime as dt
import json
import time
from concurrent.futures import ThreadPoolExecutor

import pandas as pd
import requests

from config import DATA

API = 'https://api.nhle.com/stats/rest/en/'
REPORTS = ['skater/timeonice', 'skater/summary', 'goalie/summary', 'skater/realtime']   # attempts last: optional
OUT = DATA / 'nhl'
RAW = OUT / 'raw'
FIRST = '2019-10'
PAGE = 100
PACE = 1.0
S = requests.Session()
SORT = json.dumps([{'property': 'gameId', 'direction': 'ASC'}, {'property': 'playerId', 'direction': 'ASC'}],
                  separators=(',', ':'))             # the API rejects the sort with spaces in it


def get(report, exp, start):
    last = ''
    for attempt in range(8):
        wait = min(60, 5 * 2 ** attempt)
        try:
            r = S.get(API + report, timeout=30, params={
                'isAggregate': 'false', 'isGame': 'true', 'start': start, 'limit': PAGE, 'cayenneExp': exp,
                'sort': SORT})
            if r.status_code == 200:
                time.sleep(PACE)                       # the API rate-limits (HTTP 429) at roughly 1 request/second
                return r.json()
            last = f'HTTP {r.status_code}'
            if r.status_code == 400:                   # a bad request stays bad: say why, don't retry
                raise RuntimeError(f'{report}: {r.text[:200]}')
            if r.status_code == 429 and r.headers.get('Retry-After', '').isdigit():
                wait = max(wait, int(r.headers['Retry-After']))
        except requests.RequestException as e:
            last = type(e).__name__
        time.sleep(wait)
    raise RuntimeError(f'{report} {exp} start={start} kept failing ({last})')


def month(report, ym):
    """Every row of one report for one calendar month (regular season only)."""
    y, m = map(int, ym.split('-'))
    last = (dt.date(y + m // 12, m % 12 + 1, 1) - dt.timedelta(days=1)).isoformat()
    return span(report, f'{ym}-01', last)


def span(report, first_day, last_day):
    """Every row of one report for games from first_day to last_day (YYYY-MM-DD, inclusive; regular season only)."""
    exp = f'gameDate<="{last_day} 23:59:59" and gameDate>="{first_day}" and gameTypeId=2'
    first = get(report, exp, 0)
    rows, total = list(first.get('data', [])), first.get('total', 0)
    for start in range(PAGE, total, PAGE):
        rows += get(report, exp, start).get('data', [])
    return pd.DataFrame(rows)


def months(since):
    y, m = map(int, since.split('-'))
    today = dt.date.today()
    while (y, m) <= (today.year, today.month):
        if m not in (8, 9):                        # no regular season in August/September (2020-21 ran Jan-May)
            yield f'{y}-{m:02d}'
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)


def pull(since):
    today = dt.date.today()
    fresh = {f'{today:%Y-%m}', f'{(today.replace(day=1) - dt.timedelta(days=1)):%Y-%m}'}
    jobs = [(r, ym) for r in REPORTS for ym in months(since)
            if ym in fresh or not (RAW / r.replace('/', '_') / f'{ym}.parquet').exists()]

    def one(job):
        r, ym = job
        try:
            df = month(r, ym)
        except RuntimeError as e:                   # skip the month; the next run picks it up
            return r, ym, f'FAILED: {e}'
        p = RAW / r.replace('/', '_') / f'{ym}.parquet'
        p.parent.mkdir(parents=True, exist_ok=True)
        df.to_parquet(p)
        return r, ym, len(df)

    failed = 0
    with ThreadPoolExecutor(1) as ex:
        for r, ym, n in ex.map(one, jobs):
            failed += isinstance(n, str)
            print(f'{r:18s} {ym}  {n if isinstance(n, str) else f"{n:6d} rows"}', flush=True)
    if failed:
        print(f'{failed} month(s) failed: run again to fill them in', flush=True)


def load(report):
    d = RAW / report.replace('/', '_')
    parts = [pd.read_parquet(p) for p in sorted(d.glob('*.parquet'))]
    return pd.concat([p for p in parts if len(p)], ignore_index=True) if parts else pd.DataFrame()


def combine(toi, sm, rt):
    """One row per skater-game: ice time + scoring summary (+ shot attempts when pulled)."""
    key = ['gameId', 'playerId']
    toi = toi[key + ['gameDate', 'teamAbbrev', 'opponentTeamAbbrev', 'homeRoad', 'skaterFullName', 'positionCode',
                     'timeOnIce', 'evTimeOnIce', 'ppTimeOnIce', 'shTimeOnIce', 'otTimeOnIce', 'shifts']]
    sm = sm[key + ['goals', 'assists', 'points', 'shots', 'ppGoals', 'ppPoints', 'plusMinus', 'penaltyMinutes']]
    sk = toi.merge(sm, on=key, how='left')
    if len(rt):                                    # shot attempts are pulled last and are optional
        rt = rt[key + ['totalShotAttempts', 'missedShots', 'shotAttemptsBlocked', 'blockedShots', 'hits',
                       'giveaways', 'takeaways']]
        sk = sk.merge(rt, on=key, how='left')
    sk = sk.drop_duplicates(key)
    sk['season'] = (sk.gameId // 1_000_000).astype(int)
    return sk


def days(first_day, last_day):
    """Skater rows for a short date range (the daily run: yesterday's games), or an empty frame if none were played."""
    toi = span('skater/timeonice', first_day, last_day)
    if toi.empty:
        return toi
    return combine(toi, span('skater/summary', first_day, last_day), span('skater/realtime', first_day, last_day))


def merge():
    sk = combine(load('skater/timeonice'), load('skater/summary'), load('skater/realtime'))
    sk.to_parquet(OUT / 'skater_games.parquet')
    key = ['gameId', 'playerId']
    g = load('goalie/summary').drop_duplicates(key)
    g['season'] = (g.gameId // 1_000_000).astype(int)
    g.to_parquet(OUT / 'goalie_games.parquet')
    print(f'skater_games: {len(sk):,} rows, {sk.gameId.nunique():,} games; goalie_games: {len(g):,} rows')
    print(sk.groupby('season').gameId.nunique().to_string())


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('--from', dest='since', default=FIRST)
    a = ap.parse_args()
    pull(a.since)
    merge()
