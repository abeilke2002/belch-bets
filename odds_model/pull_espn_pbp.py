"""ESPN play-by-play for past regular-season games: the training data for the live hit-chance model (live_model.py).

One small gzipped JSON per game in data/pbp/<season>/<event id>.json.gz: the teams, each player's box line (with starter
flag) and every play (period, clock, score, type, text, the players in it). Resumable: games already saved are skipped.

    python pull_espn_pbp.py --start 2024-10-22 --end 2026-12-30
"""
import argparse
import gzip
import json
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta

import requests

from config import DATA

OUT = DATA / 'pbp'
HOSTS = ['https://site.web.api.espn.com', 'https://site.api.espn.com']
UA = {'User-Agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)', 'Accept': 'application/json'}
S = requests.Session()


def get(path, tries=4):
    for i in range(tries):
        for h in HOSTS:
            try:
                r = S.get(h + '/apis/site/v2/sports/basketball/nba' + path, headers=UA, timeout=30)
                if r.ok:
                    return r.json()
            except (requests.RequestException, ValueError):
                pass
        time.sleep(2 * (i + 1))
    return None


def season_of(d):
    s = d.year if d.month >= 8 else d.year - 1
    return f'{s}-{(s + 1) % 100:02d}'


def compact(ev, d):
    """The parts of a summary the model needs."""
    comp = (d.get('header', {}).get('competitions') or [{}])[0]
    teams = {c.get('homeAway'): {'id': c['team']['id'], 'abbr': c['team'].get('abbreviation'), 'score': c.get('score')}
             for c in comp.get('competitors', [])}
    players = []
    for t in d.get('boxscore', {}).get('players', []):
        for blk in t.get('statistics', []):
            keys = blk.get('keys', [])
            for a in blk.get('athletes', []):
                players.append({'id': a['athlete']['id'], 'name': a['athlete'].get('displayName'), 'team': t['team']['id'],
                                'starter': bool(a.get('starter')), 'dnp': bool(a.get('didNotPlay')) or not a.get('stats'),
                                'stats': dict(zip(keys, a.get('stats') or []))})
    plays = [{'p': p.get('period', {}).get('number'), 'c': p.get('clock', {}).get('displayValue'),
              'a': p.get('awayScore'), 'h': p.get('homeScore'), 'ty': p.get('type', {}).get('text'), 'tx': p.get('text'),
              'tm': (p.get('team') or {}).get('id'), 'sv': p.get('scoreValue'), 'sc': p.get('scoringPlay'),
              'who': [x['athlete']['id'] for x in p.get('participants', []) if x.get('athlete')]}
             for p in d.get('plays', [])]
    return {'id': ev, 'teams': teams, 'players': players, 'plays': plays}


def save_game(ev, day):
    path = OUT / season_of(day) / f'{ev}.json.gz'
    if path.exists():
        return 'have'
    d = get(f'/summary?event={ev}')
    if not d or not d.get('plays'):
        return 'missing'
    g = compact(ev, d)
    g['date'] = day.isoformat()
    path.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(path, 'wt') as f:
        json.dump(g, f, separators=(',', ':'))
    return 'saved'


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--start', default='2024-10-22')
    ap.add_argument('--end', default=(date.today() - timedelta(days=1)).isoformat())
    a = ap.parse_args()
    day, end, n = date.fromisoformat(a.start), date.fromisoformat(a.end), {'saved': 0, 'have': 0, 'missing': 0}
    with ThreadPoolExecutor(4) as pool:
        while day <= end:
            sb = get(f"/scoreboard?dates={day:%Y%m%d}") or {}
            evs = [e['id'] for e in sb.get('events', []) if e.get('season', {}).get('type') == 2
                   and e.get('status', {}).get('type', {}).get('state') == 'post']
            for r in pool.map(lambda e: save_game(e, day), evs):
                n[r] += 1
            if evs:
                print(f'{day}: {len(evs)} games · total {n}', flush=True)
            day += timedelta(days=1)
    print('done', n)


if __name__ == '__main__':
    main()
