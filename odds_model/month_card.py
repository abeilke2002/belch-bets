"""The 9 AM X post's image: the month so far as a calendar, every night's profit at $50 a unit, last night called out.

    python month_card.py                    # the latest settled night's month -> data/x_cards/month.png
    python month_card.py 2026-11-30 out.png # any night

1080x1350 PNG (4:5, shown whole in the X timeline), the site's dark theme, drawn with matplotlib from the site's ledger
(record.site_ledger in picks.json, so it matches the site). Profit is units x $50: a 1.5u bet risks $75.
Header: month record, profit and return per dollar risked; then last night; then the calendar (past nights with no
bets show a dash, nights still to come are empty outlines); then each model's month.
"""
import calendar
import json
import sys
from datetime import date

import matplotlib

matplotlib.use('Agg')
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.patches import FancyBboxPatch  # noqa: E402

from config import DATA  # noqa: E402

UNIT = 50                                                     # dollars per unit
BG, PANEL, LINE = '#0b0d10', '#14181e', '#262d37'
INK, INK2, MUTED = '#eceef1', '#b9c0ca', '#6f7986'
ACCENT, WIN, LOSS = '#e8a35c', '#4cc38a', '#ee6d64'
WIN_BG, LOSS_BG, EVEN_BG = '#12301f', '#3a1719', '#1b2027'
COLOR = {'points': '#e8a35c', 'rebounds': '#5fa8f0', 'assists': '#b58cf2', 'shots': '#e0e35a'}   # the site's model colors
MODELS = [('points', 'Points'), ('rebounds', 'Rebounds'), ('assists', 'Assists')]
NHL = {'models': [('shots', 'Shots on goal')], 'league': 'NHL',            # render(..., **NHL): the NHL record's card
       'foot': 'NHL shots on goal · every bet from the noon run, graded the next morning'}
SETTLED = ('win', 'loss', 'push', 'void')
W, H, DPI = 1080, 1350, 200
M = 56                                                        # side margin, px
plt.rcParams['font.family'] = 'DejaVu Sans'


def units(v):
    v = round(v, 1) + 0.0                                     # no '-0.0u'
    return f"{'+' if v > 0 else '−' if v < 0 else ''}{abs(v):.1f}u"


def pct(v):
    v = round(v * 100, 1) + 0.0
    return f"{'+' if v > 0 else '−' if v < 0 else ''}{abs(v):.1f}%"


def money(v, sign=True):
    v = round(v)
    s = f"${abs(v):,}"
    return (('+' if v > 0 else '−' if v < 0 else '') + s) if sign else s


def summary(bets):
    """Record (W-L-P), profit in dollars, return per dollar risked."""
    w = sum(b['result'] == 'win' for b in bets)
    l = sum(b['result'] == 'loss' for b in bets)
    p = sum(b['result'] == 'push' for b in bets)
    units = sum(b.get('units') or 0 for b in bets)
    risked = sum(b.get('stake') or 1 for b in bets if b['result'] in ('win', 'loss'))
    return {'w': w, 'l': l, 'p': p, 'n': len(bets), 'profit': units * UNIT, 'units': units, 'roi': units / risked if risked else 0.0}


def record(s):
    return f"{s['w']}-{s['l']}" + (f"-{s['p']}" if s['p'] else '')


class Card:
    def __init__(self):
        self.fig = plt.figure(figsize=(W / DPI, H / DPI), dpi=DPI, facecolor=BG)

    def text(self, x, y, s, size, color=INK, weight='normal', ha='left', va='baseline'):
        """Text at pixel (x, y) from the top-left; size in px."""
        return self.fig.text(x / W, 1 - y / H, s, fontsize=size * 72 / DPI, color=color, weight=weight, ha=ha, va=va)

    def width(self, artist):
        """An artist's drawn width in px."""
        return artist.get_window_extent(self.fig.canvas.get_renderer()).width

    def box(self, x, y, w, h, fill, edge=None, lw=0, r=14, z=1):
        self.fig.patches.append(FancyBboxPatch((x / W, 1 - (y + h) / H), w / W, h / H, transform=self.fig.transFigure,
                                               boxstyle=f'round,pad=0,rounding_size={r / W}', mutation_aspect=W / H,
                                               facecolor=fill, edgecolor=edge or fill, linewidth=lw, zorder=z))

    def png(self, path=None):
        import io
        buf = io.BytesIO()
        self.fig.savefig(buf, format='png', dpi=DPI, facecolor=BG)
        plt.close(self.fig)
        if path:
            open(path, 'wb').write(buf.getvalue())
        return buf.getvalue()


def render(ledger, night, path=None, final=False, models=MODELS, league=None,
           foot='NBA player props · every bet from the noon run, graded the next morning'):
    """PNG bytes for the month containing `night` (YYYY-MM-DD), with `night` as last night. final=True: a finished month
    (the 9 AM thread's earlier months): `night` is any day in it, the bar gives the month's winning and losing nights
    and no day is called out. models/league/foot: the models in the bottom row, a league tag in the header, the
    footer (NHL above)."""
    d0 = date.fromisoformat(night)
    if final:
        d0 = d0.replace(day=calendar.monthrange(d0.year, d0.month)[1])
        night = str(d0)
    month = [b for b in ledger if b['date'][:7] == night[:7] and b['date'] <= night and b.get('result') in SETTLED]
    by_day = {}
    for b in month:
        by_day.setdefault(b['date'], []).append(b)
    c = Card()

    # header
    a = c.text(M, 74, 'THE NOON LINE', 22, ACCENT, 'bold')
    if league:
        c.text(M + c.width(a) + 14, 74, league, 22, INK2, 'bold')
    c.text(W - M, 74, 'Assumes $50 per unit', 22, MUTED, ha='right')
    a = c.text(M, 140, calendar.month_name[d0.month].upper(), 50, INK, 'bold')
    c.text(M + c.width(a) + 18, 140, str(d0.year), 50, MUTED)

    # the month: profit is the headline; record, units and return beside it
    s = summary(month)
    tone = WIN if s['profit'] > 0 else LOSS if s['profit'] < 0 else INK
    c.text(M, 196, 'Month profit', 24, MUTED)
    c.text(M - 3, 290, money(s['profit']), 84, tone, 'bold')
    x0, x1 = 660, W - M
    for i, (lab, val, col) in enumerate([('Record', record(s), INK), ('Units', units(s['units']), tone),
                                         ('Return', pct(s['roi']), WIN if s['roi'] > 0 else LOSS if s['roi'] < 0 else INK)]):
        yy = 210 + i * 44
        c.text(x0, yy, lab, 24, MUTED)
        c.text(x1, yy, val, 30, col, 'bold', ha='right')

    # last night: one quieter line
    y = 334
    c.box(M, y, W - 2 * M, 70, PANEL, ACCENT, 2.4, r=16)
    ln = by_day.get(night, [])
    a = c.text(M + 24, y + 45, 'FINAL' if final else 'LAST NIGHT', 20, ACCENT, 'bold')
    c.text(M + 24 + c.width(a) + 14, y + 45, f"{calendar.month_name[d0.month]} {d0.year}" if final else f"{d0:%a %b} {d0.day}", 22, INK2)
    if final:
        nights = [summary(v)['profit'] for v in by_day.values()]
        up, down = sum(n > 0.5 for n in nights), sum(n < -0.5 for n in nights)
        a = c.text(W - M - 24, y + 46, f"{down} losing", 26, INK2, ha='right')
        c.text(W - M - 24 - c.width(a) - 12, y + 46, f"{up} winning nights ·", 26, WIN if up > down else INK2, 'bold', ha='right')
    elif ln:
        t = summary(ln)
        a = c.text(W - M - 24, y + 46, money(t['profit']), 30, WIN if t['profit'] > 0 else LOSS if t['profit'] < 0 else INK, 'bold', ha='right')
        b = c.text(W - M - 24 - c.width(a) - 22, y + 46, units(t['units']), 26, INK2, ha='right')
        c.text(W - M - 24 - c.width(a) - 22 - c.width(b) - 22, y + 46, record(t), 26, INK2, ha='right')
    else:
        c.text(W - M - 24, y + 46, 'No bets', 26, INK2, ha='right')

    # calendar
    top = 456
    gap = 10
    cell = (W - 2 * M - 6 * gap) / 7
    for i, dname in enumerate('SMTWTFS'):
        c.text(M + i * (cell + gap) + cell / 2, top, dname, 22, MUTED, ha='center')
    weeks = calendar.Calendar(firstweekday=6).monthdayscalendar(d0.year, d0.month)
    ch = min(cell, (1170 - top - 22 - (len(weeks) - 1) * gap) / len(weeks))
    hi = None
    opener = min((b['date'] for b in ledger), default='')        # the season's first night with bets
    for r, week in enumerate(weeks):
        for k, dd in enumerate(week):
            if not dd:
                continue
            x, yy = M + k * (cell + gap), top + 22 + r * (ch + gap)
            key = f"{d0.year}-{d0.month:02d}-{dd:02d}"
            bets = by_day.get(key)
            if key < opener:                                      # before the season: an empty outline, like nights to come
                draw_day(c, x, yy, cell, ch, dd, None, True)
                continue
            if key == night and not final:
                hi = (x, yy, bets, dd)
                continue
            draw_day(c, x, yy, cell, ch, dd, bets, key > night)
    if hi:                                                    # last night: drawn last, a size up, ringed
        x, yy, bets, dd = hi
        g = 7
        draw_day(c, x - g, yy - g, cell + 2 * g, ch + 2 * g, dd, bets, False, ring=True)

    # each model's month
    y = 1236
    c.fig.add_artist(plt.Line2D([M / W, 1 - M / W], [1 - (y - 34) / H] * 2, color=LINE, lw=1, transform=c.fig.transFigure))
    mw = (W - 2 * M) / 3
    for i, (m, name) in enumerate(models):
        t = summary([b for b in month if (b.get('market') or 'points') == m])
        x = M + i * mw
        c.box(x, y - 17, 14, 14, COLOR[m], r=3)
        a = c.text(x + 24, y - 4, name, 22, INK2)
        if t['n']:
            c.text(x + 24 + c.width(a) + 12, y - 4, record(t), 20, MUTED)
        a = c.text(x + 24, y + 32, money(t['profit']) if t['n'] else '—', 26, WIN if t['profit'] > 0 else LOSS if t['profit'] < 0 else INK2, 'bold')
        if t['n']:
            c.text(x + 24 + c.width(a) + 12, y + 32, units(t['units']), 20, MUTED)
    c.text(M, H - 34, foot, 18, MUTED)
    return c.png(path)


def draw_day(c, x, y, w, h, dd, bets, future, ring=False):
    if future:
        c.box(x, y, w, h, BG, LINE, 1.2)
        c.text(x + 14, y + 30, str(dd), 20, MUTED)
        return
    if not bets:
        c.box(x, y, w, h, EVEN_BG)
        c.text(x + 14, y + 30, str(dd), 20, MUTED)
        c.text(x + w / 2, y + h * 0.7, '—', 24, MUTED, ha='center')
        return
    t = summary(bets)
    col, fill = (WIN, WIN_BG) if t['profit'] > 0.5 else (LOSS, LOSS_BG) if t['profit'] < -0.5 else (INK2, EVEN_BG)
    c.box(x, y, w, h, fill, ACCENT if ring else None, 3.2 if ring else 0, z=3 if ring else 1)
    big = 1.18 if ring else 1.0
    c.text(x + 14, y + 30 * big, str(dd), 20 * big, INK2 if not ring else INK, 'bold' if ring else 'normal')
    c.text(x + w / 2, y + h * 0.66, money(t['profit']), (25 if len(money(t['profit'])) <= 5 else 22) * big, col, 'bold', ha='center')
    c.text(x + w / 2, y + h * 0.66 + 30 * big, f"{record(t)} · {units(t['units'])}", 16 * big, INK2, ha='center')


def latest_night(ledger):
    days = sorted({b['date'] for b in ledger if b.get('result') in SETTLED})
    return days[-1] if days else None


if __name__ == '__main__':
    site = json.loads((DATA / 'site' / 'picks.json').read_text())
    led = (site.get('record') or {}).get('site_ledger') or (site.get('record') or {}).get('ledger', [])
    night = sys.argv[1] if len(sys.argv) > 1 else latest_night(led)
    out = sys.argv[2] if len(sys.argv) > 2 else str(DATA / 'x_cards' / 'month.png')
    from pathlib import Path
    Path(out).parent.mkdir(parents=True, exist_ok=True)
    render(led, night, out)
    print(out)
