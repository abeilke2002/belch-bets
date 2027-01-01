"""The noon X post's image: one model's bets with the numbers behind each (projection, chance to hit, what the price
needs) and the biggest reasons the projection sits where it does (the site's "What moved the projection" breakdown).

    python picks_card.py                  # today's cards -> data/x_cards/picks_<market>.png

1080 wide, the month card's dark theme; height fits the bets (up to PER_CARD a card; more go on extra images).
"""
import json
import sys
from datetime import date

import matplotlib

matplotlib.use('Agg')
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.patches import FancyBboxPatch  # noqa: E402

from config import DATA  # noqa: E402
from month_card import ACCENT, BG, COLOR, DPI, INK, INK2, LINE, M, MUTED, PANEL, W  # noqa: E402

PER_CARD = 5
HEAD, ROW, FOOT = 230, 212, 84
NAMES = {'points': 'Points', 'rebounds': 'Rebounds', 'assists': 'Assists'}
UNIT = {'points': 'pts', 'rebounds': 'reb', 'assists': 'ast', 'shots': 'shots'}
NHL_NAME = 'NHL Shots'                                  # cards(nhl_site, 'shots'): the NHL bets (post_x.nhl_site tags them)
BOOKS = {'DraftKings': 'DraftKings', 'FanDuel': 'FanDuel', 'BetMGM': 'BetMGM', 'Caesars': 'Caesars'}
SKIP = {'Everything else', 'Position'}
plt.rcParams['font.family'] = 'DejaVu Sans'


class Card:
    def __init__(self, h):
        self.h = h
        self.fig = plt.figure(figsize=(W / DPI, h / DPI), dpi=DPI, facecolor=BG)

    def text(self, x, y, s, size, color=INK, weight='normal', ha='left'):
        return self.fig.text(x / W, 1 - y / self.h, s, fontsize=size * 72 / DPI, color=color, weight=weight, ha=ha, va='baseline')

    def width(self, a):
        return a.get_window_extent(self.fig.canvas.get_renderer()).width

    def box(self, x, y, w, h, fill, edge=None, lw=0, r=14):
        self.fig.patches.append(FancyBboxPatch((x / W, 1 - (y + h) / self.h), w / W, h / self.h, transform=self.fig.transFigure,
                                               boxstyle=f'round,pad=0,rounding_size={r / W}', mutation_aspect=W / self.h,
                                               facecolor=fill, edgecolor=edge or fill, linewidth=lw))

    def png(self):
        import io
        buf = io.BytesIO()
        self.fig.savefig(buf, format='png', dpi=DPI, facecolor=BG)
        plt.close(self.fig)
        return buf.getvalue()


def nhl_reasons(p):
    """An NHL bet's numbers behind the projection: season and last-10 shots a game, the ice time the model expects."""
    out = [f"Season {p['season']:.1f} shots/g" if p.get('season') is not None else None,
           f"last 10 {p['last10']:.1f}" if p.get('last10') is not None else None,
           f"{p['toi']:.0f} min of ice time expected" if p.get('toi') else None]
    return ' · '.join(x for x in out if x)


def reasons(site, p, n=2):
    """The projection's biggest pushes toward the bet's side: ['Recent rebounds L5 8.4', ...] (may be empty when the edge
    is the price, not the projection)."""
    ex = (site.get('explain') or {}).get(f"{p.get('market') or 'points'}:{p.get('PLAYER_ID')}") or {}
    want = -1 if p['side'] == 'UNDER' else 1
    drv = [d for d in (ex.get('proj') or {}).get('drivers') or [] if d['label'] not in SKIP and d['contrib'] * want > 0.05
           and not (d.get('value') or '').startswith('0 ')]          # '0 min back': a default, not a reason
    drv.sort(key=lambda d: -abs(d['contrib']))
    return [say(d, UNIT[p.get('market') or 'points']) for d in drv[:n]]


def say(d, u):
    """A breakdown row as a reader would say it: 'Opponent allows 42.4 reb/g', 'Spread +10.5, total 230'."""
    lab, val = d['label'], (d['value'] or '').strip().replace(' ppg', '').replace(' / g', '')
    if lab == 'Game spread / total' and ' / ' in val:
        s, t = val.split(' / ', 1)
        return f'Spread {s}, total {t}'
    if lab == 'Teammates out' and val.endswith(' out'):
        return f"Teammates out ({val[:-4]} {u}/g)"
    if lab == 'Opponent' and val.startswith('allows '):
        v = val[7:]
        return f'Opponent allows {v} league average' if v.endswith('x') else f'Opponent allows {v} {u}/g'
    if lab.startswith('Recent ') and val.startswith('L5 '):
        return f'Last 5 games {val[3:]} {u}/g' if lab != 'Recent minutes' else f'Last 5 games {val[3:]} min'
    if lab.startswith('Season ') and lab != 'Season minutes':
        return f'Season {val} {u}/g'
    if lab == 'Last season':
        return f'Last season {val} {u}/g'
    return f'{lab} {val}'.strip()


def american(v):
    return f"{v:+d}".replace('-', '−')


def render(site, market, bets, first=0):
    """PNG bytes for up to PER_CARD bets of one model."""
    h = HEAD + ROW * len(bets) + FOOT
    c = Card(h)
    d = date.fromisoformat(site['date'])
    c.text(M, 74, 'THE NOON LINE', 22, ACCENT, 'bold')
    nhl = market == 'shots'
    c.text(W - M, 74, f"Posted at noon ET, before {'puck drop' if nhl else 'tip'}", 22, MUTED, ha='right')
    c.box(M, 112, 16, 16, COLOR[market], r=3)
    a = c.text(M + 28, 140, (NHL_NAME if nhl else NAMES[market]).upper(), 46, INK, 'bold')
    c.text(M + 28 + c.width(a) + 18, 140, f"{d:%a %b} {d.day}", 40, MUTED)
    n = len([p for p in site.get('picks') or [] if (p.get('market') or 'points') == market])
    count = f"{n} bet{'s' if n != 1 else ''}" if not first else f"Bets {first + 1}–{first + len(bets)} of {n}"
    c.text(M, 188, f"{count} · model chance vs what the price needs", 22, INK2)
    u = UNIT[market]
    for i, p in enumerate(bets):
        y = HEAD + i * ROW
        c.box(M, y, W - 2 * M, ROW - 18, PANEL, LINE, 1.2, r=18)
        stake = f"  ·  {p['stake']:g}u" if p.get('stake', 1) != 1 else ''
        c.text(M + 28, y + 50, p['player'], 34, INK, 'bold')
        c.text(W - M - 28, y + 50, f"{'OVER' if p['side'] == 'OVER' else 'UNDER'} {p['line']:g} {u}", 34, COLOR[market], 'bold', ha='right')
        c.text(M + 28, y + 90, f"{p['team']} {'at' if p.get('home') is False else 'vs'} {p.get('opp') or ''}", 22, MUTED)
        c.text(W - M - 28, y + 90, f"{american(p['price'])} {BOOKS.get(p['book'], p['book'])}{stake}", 24, INK2, ha='right')
        a = c.text(M + 28, y + 132, f"Projection {p['proj']:.1f}", 24, INK)
        b = c.text(M + 28 + c.width(a) + 26, y + 132, f"{p['p'] * 100:.0f}% to hit", 24, INK, 'bold')
        c.text(M + 28 + c.width(a) + 26 + c.width(b) + 26, y + 132, f"price needs {p['be'] * 100:.0f}%", 24, MUTED)
        why = [] if nhl else reasons(site, p)
        lead = 'Pulls the projection down: ' if p['side'] == 'UNDER' else 'Pushes the projection up: '
        line = nhl_reasons(p) if nhl else (lead + ' · '.join(why)) if why else 'The edge is the price more than the projection'
        if len(line) > 84 and len(why) > 1:              # about the row's width at this size: keep the bigger reason
            line = lead + why[0]
        c.text(M + 28, y + 170, line, 20, INK2)
    c.text(M, h - 34, f"{'NHL shots on goal' if nhl else 'NBA player props'} · every bet posted and graded · @NoonLineNBA", 18, MUTED)
    return c.png()


def cards(site, market):
    """[PNG] for one model's bets today, best edge first, PER_CARD a card (at most 4: X's image limit); [] with no bets."""
    bets = sorted([p for p in site.get('picks') or [] if (p.get('market') or 'points') == market], key=lambda p: -p['edge'])
    out = []
    for k in range(0, min(len(bets), 4 * PER_CARD), PER_CARD):
        try:
            out.append(render(site, market, bets[k:k + PER_CARD], k))
        except Exception as e:
            print(f'X: {market} picks card failed ({type(e).__name__}: {e})', flush=True)
            return []
    return out


if __name__ == '__main__':
    site = json.loads((DATA / 'site' / (sys.argv[1] if len(sys.argv) > 1 else 'picks.json')).read_text())
    (DATA / 'x_cards').mkdir(exist_ok=True)
    for m in NAMES:
        for i, png in enumerate(cards(site, m)):
            path = DATA / 'x_cards' / f'picks_{m}{"_" + str(i + 1) if i else ""}.png'
            path.write_bytes(png)
            print(path)
