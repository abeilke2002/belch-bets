"""Pull historical NHL player-prop lines (noon ET snapshot per game) from The Odds API, with the paid key.

The key is read from odds_model/.odds_api_key_3 (gitignored), so the NBA keys are never touched. Game dates come
from data/nhl/goalie_games.parquet (pull_nhl.py). Resumable: each response is saved under data/nhl/odds_raw/ and
existing files are skipped; each day's event list is cached under data/nhl/odds_events/.

Cost: 1 credit per day (event list) + 10 per market per game.

    python pull_nhl_odds.py --sample                                     # a few games on 4 dates: coverage check
    python pull_nhl_odds.py --seasons 2025 2026 --max-credits 20000       # full pull, shots on goal
    python pull_nhl_odds.py --seasons 2025 2026 --markets player_total_saves --max-credits 20000
"""
import argparse
import datetime as dt
import json
from zoneinfo import ZoneInfo

import pandas as pd

from config import DATA, ROOT
from odds_api import CreditLimit, OddsAPI

ET = ZoneInfo('America/New_York')
SPORT = 'icehockey_nhl'
REGIONS = 'us'
NHL = DATA / 'nhl'
RAW = NHL / 'odds_raw'
EVENTS = NHL / 'odds_events'
KEY_FILE = ROOT / '.odds_api_key_3'
NOON_ET = 12
MIN_LEAD = dt.timedelta(minutes=30)      # early (12:30/1 PM) puck drops: snapshot 30 minutes before instead
SAMPLE = ['2023-11-15', '2024-02-10', '2025-01-16', '2026-11-19']


def iso(t):
    return t.astimezone(dt.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def parse_time(s):
    return dt.datetime.fromisoformat(s.replace('Z', '+00:00'))


def snap_time(commence):
    d = commence.astimezone(ET).date()
    return min(dt.datetime(d.year, d.month, d.day, NOON_ET, tzinfo=ET), commence - MIN_LEAD)


def game_dates(seasons):
    g = pd.read_parquet(NHL / 'goalie_games.parquet', columns=['season', 'gameDate'])
    today = dt.date.today().isoformat()
    return sorted(d for d in g[g.season.isin(seasons)].gameDate.astype(str).str[:10].unique() if d < today)


def events_for_date(api, date):
    """Games starting on this ET date, from the event list at 10 AM ET (cached: reruns cost nothing)."""
    cache = EVENTS / f'{date}.json'
    if cache.exists():
        resp = json.loads(cache.read_text())
    else:
        resp = api.get(f'/historical/sports/{SPORT}/events', expected_cost=1, date=f'{date}T15:00:00Z') or {'data': []}
        cache.write_text(json.dumps(resp))
    return [e for e in resp.get('data', []) if parse_time(e['commence_time']).astimezone(ET).date().isoformat() == date]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--seasons', nargs='+', type=int, default=[2025, 2026], help='season start years')
    ap.add_argument('--markets', default='player_shots_on_goal', help='comma-separated Odds API market keys')
    ap.add_argument('--sample', action='store_true', help=f'3 games on each of {SAMPLE}, shots + saves')
    ap.add_argument('--max-credits', type=int, required=True, help='stop before spending more than this')
    a = ap.parse_args()
    if not KEY_FILE.exists():
        raise SystemExit(f'No key file at {KEY_FILE}')
    markets = 'player_shots_on_goal,player_total_saves' if a.sample else a.markets
    tag = markets.replace('player_', '').replace(',', '+')
    dates, per_day = (SAMPLE, 3) if a.sample else (game_dates(a.seasons), None)
    RAW.mkdir(parents=True, exist_ok=True)
    EVENTS.mkdir(parents=True, exist_ok=True)

    api = OddsAPI(key=KEY_FILE.read_text().strip(), max_credits=a.max_credits)
    games = empty = 0
    done = []
    try:
        for date in dates:
            events = events_for_date(api, date)[:per_day]
            for e in events:
                out = RAW / f"{e['id']}_{tag}.json"
                done.append(out)
                if out.exists():
                    continue
                resp = api.get(f"/historical/sports/{SPORT}/events/{e['id']}/odds",
                               expected_cost=10 * len(markets.split(',')), regions=REGIONS, markets=markets,
                               oddsFormat='american', date=iso(snap_time(parse_time(e['commence_time']))))
                resp = resp or {'data': None}
                resp['_meta'] = {'event': e, 'date': date, 'markets': markets}
                out.write_text(json.dumps(resp))
                games += 1
                empty += not (resp.get('data') or {}).get('bookmakers')
            print(f'{date}: {len(events)} games | spent {api.spent} | remaining {api.remaining}', flush=True)
    except CreditLimit as ex:
        print(f'Stopped: {ex}')
    print(f'\nGames pulled: {games} (no lines: {empty}) | credits spent: {api.spent} | remaining: {api.remaining}')
    if a.sample:
        coverage(done)


def coverage(files):
    """Per game and market: how many books posted lines and for how many players."""
    rows = []
    for f in files:
        if not f.exists():
            continue
        r = json.loads(f.read_text())
        d = r.get('data') or {}
        for m in r['_meta']['markets'].split(','):
            books = [b for b in d.get('bookmakers', []) if any(x['key'] == m for x in b['markets'])]
            players = {o.get('description') for b in books for x in b['markets'] if x['key'] == m for o in x['outcomes']}
            lines = sorted({o.get('point') for b in books for x in b['markets'] if x['key'] == m for o in x['outcomes']})
            rows.append({'date': r['_meta']['date'], 'game': f"{d.get('away_team', '?')} @ {d.get('home_team', '?')}",
                         'market': m.replace('player_', ''), 'books': len(books),
                         'book names': ','.join(sorted(b['key'] for b in books))[:60],
                         'players': len(players), 'lines': ' '.join(f'{p:g}' for p in lines if p is not None)[:30]})
    print(pd.DataFrame(rows).to_string(index=False))


if __name__ == '__main__':
    main()
