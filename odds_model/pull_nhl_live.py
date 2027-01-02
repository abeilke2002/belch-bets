"""In-game NHL data for the live hit-chance model: every shot (with the score) and every shift, per game.

From the NHL's free APIs: play-by-play (api-web.nhle.com gamecenter/{id}/play-by-play) and shift charts
(api.nhle.com/stats/rest/en/shiftcharts). Saved compact, one file per game, in data/nhl/live_raw/{gameId}.json:
  ev      [period, seconds into the period, kind ('sog', 'goal', 'miss', 'block'), shooter id, team id]
  shifts  [player id, team id, period, start s, end s]
  home, away   team ids
Resumable: saved games are skipped. nhl_live_model.py turns them into snapshots.

    python pull_nhl_live.py --seasons 2024 2025 2026
"""
import argparse
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pandas as pd
import requests

from config import DATA

NHL = DATA / 'nhl'
RAW = NHL / 'live_raw'
KIND = {'shot-on-goal': 'sog', 'goal': 'goal', 'missed-shot': 'miss', 'blocked-shot': 'block'}
S = requests.Session()
PACE = threading.Lock()                                   # api.nhle.com allows about one request a second
LAST = [0.0]


def paced():
    with PACE:
        wait = LAST[0] + 1.05 - time.time()
        if wait > 0:
            time.sleep(wait)
        LAST[0] = time.time()


def get(url):
    for attempt in range(8):
        try:
            if 'api.nhle.com' in url:
                paced()
            r = S.get(url, timeout=(10, 30))
            if r.status_code == 200:
                return r.json()
            if r.status_code == 429:
                print(f'429 {url[:60]} retry-after {r.headers.get("Retry-After")}', flush=True)
                time.sleep(min(float(r.headers.get('Retry-After') or 5), 30) + 5 * attempt)
                continue
        except (requests.RequestException, ValueError):
            pass
        time.sleep(2 * (attempt + 1))
    raise RuntimeError(url)


sec = lambda s: int(s.split(':')[0]) * 60 + int(s.split(':')[1]) if s else None


def one(gid):
    out = RAW / f'{gid}.json'
    if out.exists():
        return 0
    try:
        p = get(f'https://api-web.nhle.com/v1/gamecenter/{gid}/play-by-play')
        sh = get(f'https://api.nhle.com/stats/rest/en/shiftcharts?cayenneExp=gameId={gid}')
    except RuntimeError as e:                           # one game that won't load never stops the rest
        print(f'skipped {gid}: {e}', flush=True)
        return 0
    ev = []
    for x in p.get('plays', []):
        k = KIND.get(x['typeDescKey'])
        per = x['periodDescriptor']['number']
        if not k or x['periodDescriptor'].get('periodType') == 'SO':
            continue
        d = x.get('details', {})
        who = d.get('scoringPlayerId') if k == 'goal' else d.get('shootingPlayerId')
        ev.append([per, sec(x['timeInPeriod']), k, who, d.get('eventOwnerTeamId')])
    shifts = [[s['playerId'], s['teamId'], s['period'], sec(s['startTime']), sec(s['endTime'])]
              for s in sh.get('data', []) if s.get('typeCode') == 517 and s.get('startTime') and s.get('endTime')]
    out.write_text(json.dumps({'ev': ev, 'shifts': shifts, 'home': p['homeTeam']['id'], 'away': p['awayTeam']['id']},
                              separators=(',', ':')))
    return 1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--seasons', nargs='+', type=int, required=True)
    a = ap.parse_args()
    RAW.mkdir(parents=True, exist_ok=True)
    s = pd.read_parquet(NHL / 'skater_games.parquet', columns=['gameId', 'season'])
    games = sorted(s[s.season.isin(a.seasons)].gameId.unique(), reverse=True)      # newest first
    done = 0
    with ThreadPoolExecutor(3) as ex:
        for i, n in enumerate(ex.map(one, games), 1):
            done += n
            if i % 100 == 0:
                print(f'{i}/{len(games)} games ({done} pulled)', flush=True)
    print(f'done: {len(games)} games, {done} pulled now')


if __name__ == '__main__':
    main()
