"""Post to X: the day's bets after the noon picks run, last night's results after the 9 AM results run.

daily_pipeline.py calls post_picks (picks mode) and post_results (results mode) once the site is published.
Credentials (GitHub secrets), either kind; without them nothing is posted:
  OAuth 2.0 (what X's developer console issues now): X_CLIENT_ID, X_CLIENT_SECRET, X_REFRESH_TOKEN (the refresh token
    from "Generate" on the app's Access Token, Read and write) and X_TOKEN_KEY (any long random string). X access
    tokens last 2 hours and every refresh token works once, so each post refreshes and keeps the new refresh token
    encrypted with X_TOKEN_KEY in data/live/x_token.enc (committed by the run like the rest of data/live). Setting a
    new X_REFRESH_TOKEN secret (re-authorising) takes precedence over the saved one.
  OAuth 1.0a: X_API_KEY, X_API_SECRET, X_ACCESS_TOKEN, X_ACCESS_SECRET.
NHL (nhl_daily.py, right after the NBA run): a noon post of the shots bets with the same card, and a 9 AM NHL month
card. Noon: one post per model, each bet as player, side, line and sportsbook, with picks_card.py's image of the numbers and
reasons behind each; a model with no bets gets a short "No bets today" post saying why. (RECEIPTS, off: at 9 AM, quote
each model's noon post with its results.) 9 AM: a thread of month cards (month_card.py): this month's calendar of
nightly profit at $50 a unit with last night called out, then each earlier month's final card as a reply, newest first
(the site's ledger, so they agree). Text only for a card that fails to upload. Each post goes out once (data/live/x_posted.json); nothing on days without games; the
update only once the night's bets are all settled; text only, no site link (the site is private, and a link costs more per post).

    python post_x.py --dry-run       # print what today's posts would say
    ANNOUNCE='text' python post_x.py --announce     # one-off post (the workflow's 'announce' mode)
    ANNOUNCE='picks' python post_x.py --announce    # repost today's picks after a rerun changed them ("Updated")
    python post_x.py --connect       # on your computer: approve posting (text and images) in X, saves X_REFRESH_TOKEN
    python post_x.py --check         # sign in and report the account and permissions, post nothing (workflow 'xcheck')
"""
import base64
import hashlib
import hmac
import json
import os
import secrets
import subprocess
import sys
import time
import urllib.parse
from datetime import date

from config import DATA

URL = 'https://api.x.com/2/tweets'
POSTED = DATA / 'live' / 'x_posted.json'
KEYS = ['X_API_KEY', 'X_API_SECRET', 'X_ACCESS_TOKEN', 'X_ACCESS_SECRET']                # OAuth 1.0a
OAUTH2 = ['X_CLIENT_ID', 'X_CLIENT_SECRET', 'X_REFRESH_TOKEN', 'X_TOKEN_KEY']            # OAuth 2.0
TOKEN_URL = 'https://api.x.com/2/oauth2/token'
TOKEN_FILE = DATA / 'live' / 'x_token.enc'
SCOPES = None                                               # the OAuth 2.0 token's scopes, for error messages
LIMIT = 280
SETTLED = ('win', 'loss', 'push', 'void')

side = lambda b: 'O' if b['side'] == 'OVER' else 'U'
STAT = {'points': 'pts', 'rebounds': 'reb', 'assists': 'ast', 'shots': 'SOG'}
stat = lambda b: STAT.get(b.get('market') or 'points', 'pts')        # bets before markets existed are points
units = lambda v: (lambda r: f"{'+' if r >= 0 else '-'}{abs(r):.1f}u")(round(v, 1) + 0.0)        # rounded first: no '-0.0u'
day_label = lambda d: f"{date.fromisoformat(d):%a %b} {date.fromisoformat(d).day}"


BOOK = {'DraftKings': 'DK', 'FanDuel': 'FD', 'BetMGM': 'MGM', 'Caesars': 'CZR'}
TAGS_PICKS = '#NBA #NBAPicks #PlayerProps'                  # two or three tags, on the first post of a thread only
TAGS_RESULTS = '#NBA #NBABets'
TAGS_NHL_PICKS = '#NHL #NHLPicks #PlayerProps'
TAGS_NHL_RESULTS = '#NHL #NHLBets'


def pick_line(p):
    """'Kobe Sanders U 12.5 pts · -108 DK' (and the stake when it isn't 1u)."""
    size = f" · {p['stake']:g}u" if p.get('stake', 1) != 1 else ''
    return f"{p['player']} {side(p)} {p['line']:g} {stat(p)} · {p['price']:+d} {BOOK.get(p['book'], p['book'])}{size}"


MODELS = [('points', 'Points'), ('rebounds', 'Rebounds'), ('assists', 'Assists')]
market_of = lambda b: b.get('market') or 'points'
ledger_of = lambda site: (site.get('record') or {}).get('x_ledger') or (site.get('record') or {}).get('ledger', [])   # what X reports
site_ledger_of = lambda site: (site.get('record') or {}).get('site_ledger') or (site.get('record') or {}).get('ledger', [])   # the site's season records
def no_bets_reason(site, market):
    """Why a model has no bets today, in a few words."""
    if site.get('message', '').startswith('No bets: the site sits out'):
        return 'the site sits out the last two weeks of the season'
    board = site.get('board') if market == 'points' else ((site.get('markets') or {}).get(market) or {}).get('board')
    if not board:
        return f'no {market} lines posted for tonight\'s games'
    top = [r for r in board if r.get('play') != 'skip']
    return f"best eligible edge {max(r['edge'] for r in top):+.1%}, under the 2% minimum" if top else 'every prop skipped (injury report, back-to-back)'


def picks_posts(site, market, note='', name=None, tags=TAGS_PICKS, reason=None):
    """One model's bets today, best edge first, one line each (no records); bets that don't fit continue in replies.
    No bets: one post saying so, and why. name/tags/reason: the NHL post's (nhl_picks_posts)."""
    bets = sorted([p for p in site.get('picks') or [] if market_of(p) == market], key=lambda p: -p['edge'])
    head = f"The Noon Line · {name or dict(MODELS)[market]} · {day_label(site['date'])}{note}"
    if not bets:
        return [f"{head}\n\nNo {market} bets today: {reason or no_bets_reason(site, market)}.\n\n{tags}"]
    posts, cur = [], [head, '']
    for line in map(pick_line, bets):
        tail = ['', tags] if not posts else []
        if len('\n'.join(cur + [line] + tail)) > LIMIT and len(cur) > (2 if not posts else 0):
            posts.append('\n'.join(cur + tail)); cur = []
        cur.append(line)
    posts.append('\n'.join(cur + (['', tags] if not posts else [])))
    return posts


def picks_text(site):
    return '\n\n=====\n\n'.join('\n\n---\n\n'.join(picks_posts(site, m)) for m, _ in MODELS)     # for --dry-run


def night(site, market=None):
    """The page day's bets (one model's, or all) from the ledger, or [] if none or any is still unsettled."""
    bets = [b for b in ledger_of(site) if b['date'] == site['date'] and (market is None or market_of(b) == market)
            and not (b.get('added') and b.get('result') not in SETTLED)]       # an added bet that can't be graded never holds up a post
    return bets if bets and all(b.get('result') in SETTLED for b in bets) else []


def xlen(text):
    """Length as X counts it: Latin and common punctuation 1, everything else (e.g. the minus sign) 2."""
    one = lambda o: o <= 0x10FF or 0x2000 <= o <= 0x200D or 0x2010 <= o <= 0x201F or 0x2032 <= o <= 0x2037
    return sum(1 if one(ord(ch)) else 2 for ch in text)


def update_text(site, title='Model update', tags=TAGS_RESULTS):
    """The 9 AM post's text, under the month card (month_card.py): last night, this month, then each earlier month and
    the season, at $50 a unit like the card. Oldest months drop first if it runs long."""
    import calendar
    import month_card as MC
    led = [b for b in site_ledger_of(site) if b['date'] <= site['date'] and b.get('result') in SETTLED]
    line = lambda bets: (lambda s: f"{MC.record(s)} · {MC.money(s['profit'])} · {MC.units(s['units'])}")(MC.summary(bets))
    d, month = date.fromisoformat(site['date']), site['date'][:7]
    head = [f"The Noon Line · {title} · {day_label(site['date'])}", '',
            f"Last night: {line([b for b in led if b['date'] == site['date']])}",
            f"{calendar.month_name[d.month]}: {line([b for b in led if b['date'][:7] == month])}"]
    months = sorted({b['date'][:7] for b in led if b['date'][:7] < month})
    prev = [f"{calendar.month_abbr[int(m[5:])]}: {line([b for b in led if b['date'][:7] == m])}" for m in months]
    season = f"Season: {line(led)}" if prev else None
    while True:
        body = head + ([''] + prev if prev else []) + ([season] if season else []) + ['', tags]
        text = '\n'.join(body)
        if xlen(text) <= LIMIT or not prev:
            return text
        prev = prev[1:]


RECEIPTS = False                                            # off: the month card already covers results
MARK = {'win': '✅', 'loss': '❌', 'push': '➖', 'void': '⚪'}


def noon_post_id(m, day, done):
    """The id of that day's latest post of one model's bets (an 'Updated' repost if the picks changed), or None."""
    ids = [v for k, v in done.items() if k == f'{day}:{m}' or k.startswith(f'{day}:{m}:update:')]
    return ids[-1] if ids else None


def receipt_text(site, m):
    """The 9 AM quote of one model's noon post: 'Receipts · Rebounds · Wed Dec 31: 2-1 · +1.0u' then each bet as
    ✅/❌ with the final stat. None if the model had no bets that night."""
    import month_card as MC
    bets = sorted(night(site, m), key=lambda b: -(b.get('edge') or 0))
    if not bets:
        return None
    s = MC.summary([b for b in bets if b['result'] in SETTLED])
    head = f"Receipts · {dict(MODELS)[m]} · {day_label(site['date'])}: {MC.record(s)} · {units(s['units'])}"
    rows = [f"{MARK.get(b['result'], '')} {b['player']} {side(b)} {b['line']:g} {stat(b)}"
            + (f" ({b['points']:g})" if isinstance(b.get('points'), (int, float)) else '') for b in bets]
    while rows:
        more = len(bets) - len(rows)
        text = '\n'.join([head, ''] + rows + ([f'+{more} more'] if more else []))
        if xlen(text) <= LIMIT:
            return text
        rows = rows[:-1]
    return head


def post_receipts(site):
    """9 AM: quote each model's noon post with how its bets did (once per model and night)."""
    done, out = posted_keys(), []
    for m, _ in MODELS:
        qid, text = noon_post_id(m, site['date'], done), receipt_text(site, m)
        if qid and text:
            out.append(post_once(f"receipt:{site['date']}:{m}", text, quote=qid))
    return '; '.join(out) or 'X: no receipts to post'


def past_month_cards(site, **card):
    """[(month 'YYYY-MM', PNG or None)] for each earlier month with settled bets this season, newest first: the 9 AM
    thread's replies under this month's card."""
    import month_card as MC
    led = [b for b in site_ledger_of(site) if b['date'] < site['date'][:7] and b.get('result') in SETTLED]
    out = []
    for m in sorted({b['date'][:7] for b in led}, reverse=True):
        try:
            out.append((m, MC.render(led, m + '-01', final=True, **card)))
        except Exception as e:
            print(f'X: {m} card failed ({type(e).__name__}: {e})', flush=True)
            out.append((m, None))
    return out


def month_line(site, m):
    """'November 2026 final: 64-58 · +$288 · +5.8u' (a reply's text if its card doesn't upload)."""
    import calendar
    import month_card as MC
    s = MC.summary([b for b in site_ledger_of(site) if b['date'][:7] == m and b.get('result') in SETTLED])
    return f"{calendar.month_name[int(m[5:])]} {m[:4]} final: {MC.record(s)} · {MC.money(s['profit'])} · {MC.units(s['units'])}"


def month_card(site, **card):
    """The month card PNG for the page day (last night), or None if it can't be drawn (the post goes out as text)."""
    try:
        import month_card as MC
        return MC.render(site_ledger_of(site), site['date'], **card)
    except Exception as e:
        print(f'X: month card failed ({type(e).__name__}: {e})', flush=True)
        return None


def update_text_v1(site):
    """(Before Dec 2026) The 9 AM model update: each model's units last night (or 'no bets') and on the season, then all models."""
    led = [b for b in site_ledger_of(site) if b['date'] <= site['date'] and b.get('result') in SETTLED]
    u = lambda bets: units(sum(b['units'] or 0 for b in bets))
    lines = []
    for m, name in MODELS + [(None, 'All models')]:
        mine = [b for b in led if m is None or market_of(b) == m]
        last = [b for b in mine if b['date'] == site['date']]
        if mine:
            lines.append(f"{name}: {u(last) + ' last night' if last else 'no bets'} · {u(mine)} season")
    return '\n'.join([f"The Noon Line · Model update · {day_label(site['date'])}", '', *lines, '', TAGS_RESULTS])


def oauth_header(method, url, keys, params=None):
    """OAuth 1.0a (HMAC-SHA1) header. A JSON body is not part of the signature; `params` (query or form fields)
    would be (used to check it against the worked example in X's OAuth docs, signature hCtSmYh+iHYCEqBWrE7C7hYmtUk=)."""
    q = lambda s: urllib.parse.quote(str(s), safe='~')
    p = {'oauth_consumer_key': keys['X_API_KEY'], 'oauth_nonce': secrets.token_hex(16),
         'oauth_signature_method': 'HMAC-SHA1', 'oauth_timestamp': str(int(time.time())),
         'oauth_token': keys['X_ACCESS_TOKEN'], 'oauth_version': '1.0'}
    signed = {**p, **(params or {})}
    base = '&'.join([method, q(url), q('&'.join(f'{q(k)}={q(v)}' for k, v in sorted(signed.items())))])
    key = f"{q(keys['X_API_SECRET'])}&{q(keys['X_ACCESS_SECRET'])}"
    p['oauth_signature'] = base64.b64encode(hmac.new(key.encode(), base.encode(), hashlib.sha1).digest()).decode()
    return 'OAuth ' + ', '.join(f'{q(k)}="{q(v)}"' for k, v in sorted(p.items()))


def _crypt(text, decrypt=False):
    """AES-256 with the X_TOKEN_KEY secret (openssl), base64 on one line."""
    return subprocess.run(['openssl', 'enc', '-aes-256-cbc', '-pbkdf2', '-salt', '-a', '-A', *(['-d'] if decrypt else []),
                           '-pass', 'env:X_TOKEN_KEY'], input=text, capture_output=True, text=True, check=True).stdout


def oauth2_bearer():
    """A fresh OAuth 2.0 access token. Uses the saved refresh token unless the X_REFRESH_TOKEN secret has changed since
    it was saved, then stores the new (rotated) refresh token before returning."""
    import requests
    seed = hashlib.sha256(os.environ['X_REFRESH_TOKEN'].encode()).hexdigest()[:16]
    saved = json.loads(_crypt(TOKEN_FILE.read_text(), decrypt=True)) if TOKEN_FILE.exists() else {}
    refresh = saved['refresh'] if saved.get('seed') == seed else os.environ['X_REFRESH_TOKEN']
    cid = os.environ['X_CLIENT_ID']
    r = requests.post(TOKEN_URL, data={'grant_type': 'refresh_token', 'refresh_token': refresh, 'client_id': cid},
                      auth=(cid, os.environ['X_CLIENT_SECRET']), timeout=30)
    if r.status_code != 200:
        raise RuntimeError(f'token refresh failed ({r.status_code}): {r.text[:200]}')
    tok = r.json()
    global SCOPES
    SCOPES = tok.get('scope', '')                       # e.g. 'tweet.write users.read tweet.read offline.access'
    TOKEN_FILE.parent.mkdir(exist_ok=True)
    TOKEN_FILE.write_text(_crypt(json.dumps({'seed': seed, 'refresh': tok['refresh_token']})))
    return tok['access_token']


REDIRECT = 'https://x.com/NoonLineNBA'                     # the app's callback URI (must match it exactly)


def authorize(code, verifier):
    """Swap an authorization code (from the consent link, PKCE 'plain') for tokens that can post, and save the refresh
    token so the next post uses it (seeded to the current X_REFRESH_TOKEN secret). Returns the granted scopes."""
    import requests
    cid = os.environ['X_CLIENT_ID']
    r = requests.post(TOKEN_URL, data={'grant_type': 'authorization_code', 'code': code, 'redirect_uri': REDIRECT,
                                       'code_verifier': verifier, 'client_id': cid},
                      auth=(cid, os.environ['X_CLIENT_SECRET']), timeout=30)
    if r.status_code != 200:
        raise RuntimeError(f"code exchange failed ({r.status_code}): {' '.join(r.text.split())[:300]}")
    tok = r.json()
    seed = hashlib.sha256(os.environ['X_REFRESH_TOKEN'].encode()).hexdigest()[:16]
    TOKEN_FILE.parent.mkdir(exist_ok=True)
    TOKEN_FILE.write_text(_crypt(json.dumps({'seed': seed, 'refresh': tok['refresh_token']})))
    return tok.get('scope', '')


def connect(repo='abeilke2002/belch-bets', client_id='Ri1IdEtoWXFPckxteEFkR1RrRUQ6MTpjaQ'):
    """Run on your own computer: approve posting for @NoonLineNBA in the browser, and the new refresh token goes
    straight into the X_REFRESH_TOKEN GitHub secret. X's codes last ~30 seconds, too short for a cloud run."""
    import getpass, subprocess, webbrowser, requests
    secret = getpass.getpass('X Client Secret (from the app\'s Keys and tokens page; hidden as you paste): ').strip()
    verifier = secrets.token_urlsafe(48)
    link = ('https://x.com/i/oauth2/authorize?' + urllib.parse.urlencode({
        'response_type': 'code', 'client_id': client_id, 'redirect_uri': REDIRECT, 'state': 'noonline',
        'scope': 'tweet.read tweet.write users.read offline.access media.write', 'code_challenge': verifier,
        'code_challenge_method': 'plain'}, quote_via=urllib.parse.quote))
    print('\nOpening X. Click "Authorize app", then paste the address you land on here, right away.\n' + link + '\n')
    webbrowser.open(link)
    landed = input('Address you landed on: ').strip()
    code = urllib.parse.parse_qs(urllib.parse.urlparse(landed).query).get('code', [''])[0]
    r = requests.post(TOKEN_URL, auth=(client_id, secret), timeout=30, data={
        'grant_type': 'authorization_code', 'code': code, 'redirect_uri': REDIRECT, 'code_verifier': verifier,
        'client_id': client_id})
    if r.status_code != 200:
        print(f"Failed ({r.status_code}): {' '.join(r.text.split())[:300]}. Run it again and paste faster.")
        return
    tok = r.json()
    if 'tweet.write' not in tok.get('scope', ''):
        print('Approved, but without posting permission (scopes: ' + tok.get('scope', '') + '). Nothing saved.')
        return
    if 'media.write' not in tok.get('scope', ''):
        print('Note: approved without image permission (media.write); posts will go out as text only.')
    subprocess.run(['gh', 'secret', 'set', 'X_REFRESH_TOKEN', '-R', repo], input=tok['refresh_token'], text=True, check=True)
    print('Done: X_REFRESH_TOKEN updated with a token that can post (' + tok['scope'] + ').')


def auth_header():
    """Authorization for POST /2/tweets: OAuth 2.0 if its four secrets are set, else OAuth 1.0a, else None."""
    if all(os.environ.get(k) for k in OAUTH2):
        return 'Bearer ' + oauth2_bearer()
    keys = {k: os.environ.get(k) for k in KEYS}
    return oauth_header('POST', URL, keys) if all(keys.values()) else None


MEDIA_URL = 'https://api.x.com/2/media/upload'


def upload_image(png, auth):
    """Media id for a PNG, or None (no media.write permission, or any failure: the post goes out as text)."""
    import requests
    try:
        r = requests.post(MEDIA_URL, headers={'Authorization': auth}, timeout=60,
                          files={'media': ('card.png', png, 'image/png')}, data={'media_category': 'tweet_image'})
        if r.status_code not in (200, 201):
            print(f"X: image upload failed ({r.status_code}): {' '.join(r.text.split())[:200]}", flush=True)
            return None
        return r.json()['data']['id']
    except Exception as e:
        print(f'X: image upload failed ({type(e).__name__}: {e})', flush=True)
        return None


def post_once(key, text, image=None, fallback=None, reply_images=None, quote=None):
    """Post `text` (or a list of posts, as a thread) unless `key` was already posted; `image` (PNG bytes, or a list of
    them, up to 4) goes on the first post when it uploads, and reply_images[i] (one PNG or None) on post i + 1. A post
    with text '' and an image is the image alone, or its `fallback` (text; a list gives one per post) if the image
    doesn't upload. `quote`: a post id the first post quotes. Returns a one-line status; never raises (posting must not
    fail a run)."""
    try:
        if not (all(os.environ.get(k) for k in OAUTH2) or all(os.environ.get(k) for k in KEYS)):
            return 'X: keys not set, nothing posted'
        done = json.loads(POSTED.read_text()) if POSTED.exists() else {}
        if key in done:
            return f'X: already posted {key}'
        import requests
        auth, first, prev = auth_header(), None, None
        images = [i for i in (image if isinstance(image, list) else [image]) if i][:4]
        media = [m for m in (upload_image(i, auth) for i in images) if m] if images and auth.startswith('Bearer') else []
        for i, t in enumerate([text] if isinstance(text, str) else text):
            here = media if i == 0 else ([m for m in [upload_image(reply_images[i - 1], auth)] if m]
                                         if reply_images and i - 1 < len(reply_images) and reply_images[i - 1]
                                         and auth.startswith('Bearer') else [])
            if not t and not here:                      # an image-only post whose image didn't upload: the text instead
                t = (fallback[i] if isinstance(fallback, list) else fallback if i == 0 else '') or ''
            if not t and not here:
                continue                                 # nothing to post for this reply
            body = {**({'text': t} if t else {}), **({'reply': {'in_reply_to_tweet_id': prev}} if prev else {}),
                    **({'media': {'media_ids': here}} if here else {}), **({'quote_tweet_id': quote} if quote and i == 0 else {})}
            r = requests.post(URL, json=body, timeout=30, headers={'Authorization': auth})
            if r.status_code != 201:
                scope = f' [token scopes: {SCOPES}]' if SCOPES is not None else ''
                if first:                                # part of the thread is up: record it so it isn't reposted
                    done[key] = first
                    POSTED.write_text(json.dumps(done, indent=1))
                return f"X: post failed ({r.status_code}): {' '.join(r.text.split())[:300]}{scope}"
            prev = r.json()['data']['id']
            first = first or prev
        done[key] = first
        POSTED.parent.mkdir(exist_ok=True)
        POSTED.write_text(json.dumps(done, indent=1))
        return f"X: posted {key} ({done[key]}){f' with {len(media)} image' + ('s' if len(media) > 1 else '') if media else ''}"
    except Exception as e:
        return f'X: post failed ({type(e).__name__}: {e})'


def picks_cards(m, site):
    """The noon post's images for one model (picks_card.py), [] if none or they can't be drawn (the post goes out as text)."""
    try:
        import picks_card
        return picks_card.cards(site, m)
    except Exception as e:
        print(f'X: {m} picks card failed ({type(e).__name__}: {e})', flush=True)
        return []


def posted_keys():
    return json.loads(POSTED.read_text()) if POSTED.exists() else {}


def post_picks(site):
    """NHL (nhl_daily.py, right after the NBA run): a noon post of the shots bets with the same card, and a 9 AM NHL month
card. Noon: one post per model, bets or not (nothing on days without games or when the run failed)."""
    if not site.get('games') or site.get('status') == 'error':
        return 'X: no games or no picks today, nothing posted'
    if site['date'] in posted_keys():                   # posted before the per-model format: don't repost the day
        return f"X: already posted {site['date']}"
    return '; '.join(post_once(f"{site['date']}:{m}", picks_posts(site, m), image=picks_cards(m, site)) for m, _ in MODELS)


def post_results(site):
    """9 AM: the model update for last night (once its bets are all settled)."""
    done = posted_keys()
    if 'results:' + site['date'] in done or any(f"results:{site['date']}:{m}" in done for m, _ in MODELS):
        out = [f"X: already posted results for {site['date']}"]            # the old per-model results format
    elif night(site):
        past = past_month_cards(site)                   # earlier months' final cards, as replies, newest first
        out = [post_once('update:' + site['date'], [''] * (1 + len(past)), image=month_card(site),
                         fallback=[update_text(site)] + [month_line(site, m) for m, _ in past],
                         reply_images=[png for _, png in past])]
    else:
        out = ['X: no settled bets for that night, nothing posted']
    if RECEIPTS and night(site):
        out.append(post_receipts(site))             # each noon post quoted with its results
    return '; '.join(out)



# ---------------------------------------------------------------- NHL shots on goal (nhl_daily.py calls these)
NHL_NAME = 'NHL Shots on Goal'


def nhl_site(site):
    """nhl.json with every bet tagged market 'shots', so the NBA helpers (and the cards) read it as one more model."""
    tag = lambda L: [{**b, 'market': 'shots'} for b in L or []]
    rec = site.get('record') or {}
    return {**site, 'picks': tag(site.get('picks')), 'record': {**rec, 'ledger': tag(rec.get('ledger'))}}


def nhl_no_bets_reason(site):
    board = site.get('board') or []
    if not board:
        return "no shots lines posted for tonight's games"
    return f"best edge {max(r['edge'] for r in board):+.1%}, under the 2% minimum"


def nhl_picks_posts(site):
    site = nhl_site(site)
    return picks_posts(site, 'shots', name=NHL_NAME, tags=TAGS_NHL_PICKS, reason=nhl_no_bets_reason(site))


def post_nhl_picks(site):
    """Noon, after the NHL bets are made: one post (a thread if long) with the bets card; 'no bets' says why. Nothing on
    days without NHL games or when the run failed; once a day."""
    if not site.get('games') or site.get('status') == 'error':
        return 'X: no NHL games today, nothing posted'
    import picks_card
    try:
        cards = picks_card.cards(nhl_site(site), 'shots')
    except Exception as e:
        print(f'X: NHL picks card failed ({type(e).__name__}: {e})', flush=True)
        cards = []
    return post_once(f"{site['date']}:shots", nhl_picks_posts(site), image=cards)


def post_nhl_results(site):
    """9 AM, after last night's NHL bets are graded: the NHL month card (calendar of nights, Shots row), earlier months'
    final cards as replies. Text if a card doesn't upload."""
    import month_card as MC
    site = nhl_site(site)
    if not night(site):
        return 'X: no settled NHL bets for that night, nothing posted'
    past = past_month_cards(site, **MC.NHL)
    return post_once('update:nhl:' + site['date'], [''] * (1 + len(past)), image=month_card(site, **MC.NHL),
                     fallback=[update_text(site, NHL_NAME, TAGS_NHL_RESULTS)] + [month_line(site, m) for m, _ in past],
                     reply_images=[png for _, png in past])


if __name__ == '__main__':
    site = json.loads((DATA / 'site' / 'picks.json').read_text())
    if '--connect' in sys.argv:                           # on your own computer: authorize and store the token
        connect()
    elif '--check' in sys.argv:                             # workflow 'xcheck' mode: sign in like a post would, post nothing
        import requests
        auth = auth_header()
        if not auth:
            print('X check: keys not set'); sys.exit(1)
        me = requests.get('https://api.x.com/2/users/me', headers={'Authorization': auth}, timeout=30)
        user = me.json().get('data', {}).get('username') if me.status_code == 200 else f'error {me.status_code}: {me.text[:150]}'
        print(f'X check: signed in as @{user}; token scopes: {SCOPES}')
        print('X check: images', 'ENABLED (media.write)' if SCOPES and 'media.write' in SCOPES else 'NOT enabled: posts go out as text')
    elif '--authorize' in sys.argv:                         # workflow 'xauth' mode: $ANNOUNCE = "<code> <verifier>"
        code, verifier = os.environ.get('ANNOUNCE', '').split()
        print('X: authorized, token scopes:', authorize(code, verifier))
    elif '--announce' in sys.argv:                          # one-off post (workflow 'announce' mode), text from $ANNOUNCE
        text = os.environ.get('ANNOUNCE', '').strip()
        if text.lower() == 'picks':                       # the day's picks changed after the noon post
            for m, _ in MODELS:                            # one update per model, each distinct version posted once
                posts = picks_posts(site, m, ' · Updated')
                print(post_once(f"{site['date']}:{m}:update:" + hashlib.sha256('|'.join(posts).encode()).hexdigest()[:12], posts,
                                image=picks_cards(m, site)))
            try:
                import push
                print(push.notify_picks(site, push.load_nhl()))   # the app's "Bets updated" alert, both leagues
            except Exception as e:
                print(f'push: skipped ({type(e).__name__}: {e})')
            sys.exit()
        print(post_once('announce:' + hashlib.sha256(text.encode()).hexdigest()[:12], text) if text else 'X: no text given')
    elif '--dry-run' in sys.argv:
        print(picks_text(site), '\n=====')
        nhl_path = DATA / 'site' / 'nhl.json'
        if nhl_path.exists():
            ns = json.loads(nhl_path.read_text())
            print('\n---\n\n'.join(nhl_picks_posts(ns)), '\n=====')
            print(update_text(nhl_site(ns), NHL_NAME, TAGS_NHL_RESULTS) if night(nhl_site(ns)) else 'NHL update: nothing settled', '\n=====')
        print(update_text(site) if night(site) else 'update: nothing settled for that night', '\n---')
        for m, _ in MODELS:
            t = receipt_text(site, m)
            if t:
                print(f"[quotes {noon_post_id(m, site['date'], posted_keys())}]\n{t}\n---")
        (DATA / 'x_cards').mkdir(exist_ok=True)
        for m, _ in MODELS:
            for i, png in enumerate(picks_cards(m, site)):
                (DATA / 'x_cards' / f'picks_{m}{"_" + str(i + 1) if i else ""}.png').write_bytes(png)
        if night(site):
            (DATA / 'x_cards').mkdir(exist_ok=True)
            (DATA / 'x_cards' / 'month.png').write_bytes(month_card(site) or b'')
            print('month card:', DATA / 'x_cards' / 'month.png')
    else:
        print(post_picks(site))
