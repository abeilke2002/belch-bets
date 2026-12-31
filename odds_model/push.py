"""Phone alerts for the home-screen app (Web Push): the day's bets at noon, last night's results at 9 AM.

Phones sign up from the app (site/pwa.js -> worker.js /api/push/subscribe, stored in the Worker's KV). The daily run
reads the sign-ups from /api/push/subs with PUSH_TOKEN and sends each alert with the VAPID key (GitHub secrets
PUSH_TOKEN and VAPID_PRIVATE_KEY; unset = nothing is sent). Each alert goes out once (data/live/push_sent.json); a
picks rerun that changes the bets sends one "Bets updated" alert. Never fails the run.

    python push.py --test "message"     # send a test alert to every signed-up phone (keys from the env or .push_secrets.json)
    python push.py --list               # how many phones are signed up
    python push.py                      # show today's alerts as they'd go out, send nothing
"""
import calendar
import hashlib
import json
import os
import sys
from datetime import date, datetime, timezone

import requests

from config import DATA, ROOT

SITE = 'https://belch-bets.odds-model.workers.dev'
SENT = DATA / 'live' / 'push_sent.json'
SETTLED = ('win', 'loss', 'push', 'void')
BOOK = {'DraftKings': 'DK', 'FanDuel': 'FD', 'BetMGM': 'MGM', 'Caesars': 'CZR'}
STAT = {'points': 'pts', 'rebounds': 'reb', 'assists': 'ast'}


def _secret(name):
    if os.environ.get(name):
        return os.environ[name]
    local = ROOT / '.push_secrets.json'                     # on the Mac (gitignored)
    return json.loads(local.read_text()).get(name) if local.exists() else None


def subscribers():
    r = requests.get(f'{SITE}/api/push/subs', headers={'authorization': f"Bearer {_secret('PUSH_TOKEN')}"}, timeout=20)
    r.raise_for_status()
    return r.json()


def send_all(title, body, url='/', tag=None, kind=None, badge=None):
    """Send to every signed-up phone that wants this kind of alert (its prefs: picks, updates, summary); drop the ones the
    push service says are gone. `badge`: the number for the app icon (0 clears it). Returns (sent, failed, gone)."""
    from pywebpush import WebPushException, webpush
    payload = json.dumps({'title': title, 'body': body, 'url': url, 'tag': tag, **({'badge': badge} if badge is not None else {})})
    sent, failed, gone = 0, 0, []
    for s in subscribers():
        if kind and (s.get('prefs') or {}).get(kind) is False:
            continue
        try:
            webpush(s['sub'], payload, vapid_private_key=_secret('VAPID_PRIVATE_KEY'), vapid_claims={'sub': SITE},
                    ttl=6 * 3600, headers={'Urgency': 'high'}, timeout=20)
            sent += 1
        except WebPushException as e:
            code = getattr(e.response, 'status_code', None)
            if code in (404, 410):                          # the phone turned alerts off or removed the app
                gone.append(s['id'])
            else:
                failed += 1
                print(f'push: {code} {str(e)[:150]}', flush=True)
    if gone:
        requests.post(f'{SITE}/api/push/drop', json={'ids': gone},
                      headers={'authorization': f"Bearer {_secret('PUSH_TOKEN')}"}, timeout=20)
    return sent, failed, len(gone)


def _sent():
    return json.loads(SENT.read_text()) if SENT.exists() else {}


DRY = False


def send_once(key, title, body, url='/', tag=None, kind=None, badge=None):
    if DRY:
        return f'push (dry run) {key}\n  {title}\n  ' + body.replace('\n', '\n  ')
    if not (_secret('PUSH_TOKEN') and _secret('VAPID_PRIVATE_KEY')):
        return 'push: keys not set, nothing sent'
    done = _sent()
    if key in done:
        return f'push: already sent {key}'
    try:
        n, bad, gone = send_all(title, body, url, tag, kind, badge)
    except Exception as e:
        return f'push: failed ({type(e).__name__}: {e})'
    done[key] = {'at': datetime.now(timezone.utc).isoformat(timespec='seconds'), 'sent': n}
    SENT.parent.mkdir(parents=True, exist_ok=True)
    SENT.write_text(json.dumps(done, indent=1))
    return f"push: sent {key} to {n} phone{'' if n == 1 else 's'}" + (f', {bad} failed' if bad else '') + (f', {gone} gone' if gone else '')


def pick_line(p):
    """'Kobe Sanders U12.5 pts −108 DK' (and the stake when it isn't 1u)."""
    side = 'O' if p['side'] == 'OVER' else 'U'
    size = f" · {p['stake']:g}u" if p.get('stake', 1) != 1 else ''
    price = f"{p['price']:+d}".replace('-', '−')
    return f"{p['player']} {side}{p['line']:g} {STAT.get(p.get('market') or 'points', 'pts')} {price} {BOOK.get(p['book'], p['book'])}{size}"


def notify_picks(site):
    """Noon: the day's bets (or that there are none). A rerun that changes them: one 'Bets updated' alert."""
    if not site.get('games') or site.get('status') == 'error':
        return 'push: no games or the run failed, nothing sent'
    if site.get('slate', {}).get('report') in ('missing', 'early'):
        return 'push: waiting for the injury report'
    bets = sorted(site.get('picks') or [], key=lambda p: -p['edge'])
    lines = [pick_line(p) for p in bets]
    day = site['date']
    key = f"picks:{day}:" + hashlib.sha256('|'.join(lines).encode()).hexdigest()[:10]
    again = any(k.startswith(f'picks:{day}:') for k in _sent())
    if not bets:
        title, body = ('Bets updated: no bets today' if again else 'No bets today'), 'Nothing cleared the 2% edge minimum.'
    else:
        n = len(bets)
        title = f"{'Bets updated' if again else 'Today’s bets are up'} · {n} bet{'' if n == 1 else 's'}"
        body = '\n'.join(lines[:6] + ([f'+{n - 6} more'] if n > 6 else []))
    return send_once(key, title, body, '/', tag=f'picks-{day}', kind='updates' if again else 'picks', badge=len(bets))


def notify_results(site):
    """9 AM: last night's result and the month so far, once every bet from last night is settled."""
    import month_card as MC
    led = [b for b in ((site.get('record') or {}).get('site_ledger') or (site.get('record') or {}).get('ledger') or [])
           if b['date'] <= site['date']]
    night = [b for b in led if b['date'] == site['date']]
    if not night or any(b.get('result') not in SETTLED for b in night):
        return 'push: last night not settled, nothing sent'
    s = MC.summary(night)
    m = [b for b in led if b['date'][:7] == site['date'][:7] and b.get('result') in SETTLED]
    ms = MC.summary(m)
    title = f"Last night: {MC.money(s['profit'])} ({MC.units(s['units'])}) · {MC.record(s)}"
    body = f"{calendar.month_name[date.fromisoformat(site['date']).month]}: {MC.money(ms['profit'])} ({MC.units(ms['units'])}) · {MC.record(ms)}"
    return send_once(f"results:{site['date']}", title, body, '/results.html', tag=f"results-{site['date']}", kind='summary', badge=0)


if __name__ == '__main__':
    if '--list' in sys.argv:
        subs = subscribers()
        print(f'{len(subs)} phone(s) signed up')
        for s in subs:
            print(' ', s['at'][:16], s.get('device', '')[:70])
    elif '--test' in sys.argv:
        msg = sys.argv[sys.argv.index('--test') + 1] if len(sys.argv) > sys.argv.index('--test') + 1 else 'Test alert: alerts are working.'
        print(send_all('The Noon Line', msg))
    else:
        DRY = True
        site = json.loads((DATA / 'site' / 'picks.json').read_text())
        print(notify_picks(site)); print(notify_results(site))
