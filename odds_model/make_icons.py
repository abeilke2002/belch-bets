"""The home-screen app's icons (site/img/icon-*.png, apple-touch-icon): a clock at noon, both hands on 12 in orange,
on the site's dark background. Run once; the PNGs are committed. (Phones keep the icon from when the app was added:
delete and re-add the app to pick up a new one.)"""
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import numpy as np
from matplotlib.patches import Circle

from config import ROOT

BG, INK, ACCENT = '#0b0d10', '#eceef1', '#e8a35c'


def icon(px, path, pad=0.0):
    """pad: share of each side left empty (maskable icons keep the art inside the middle 80%)."""
    fig = plt.figure(figsize=(1, 1), dpi=px)
    ax = fig.add_axes([0, 0, 1, 1]); ax.set_xlim(0, 1); ax.set_ylim(0, 1); ax.axis('off')
    fig.patch.set_facecolor(BG)
    s = 1 - 2 * pad                                          # art scale
    lw = 0.35 * s                                            # line widths are in points of a 1-inch figure: same look at any size
    c, R = 0.5, 0.34 * s
    ax.add_patch(Circle((c, c), R, fc='none', ec=INK, lw=13 * lw))
    for t in range(1, 12):                                   # hour ticks (12 is under the hands)
        a = np.pi / 2 - t * np.pi / 6
        r0, r1 = R * (0.80 if t % 3 else 0.74), R * 0.90
        ax.plot([c + r0 * np.cos(a), c + r1 * np.cos(a)], [c + r0 * np.sin(a), c + r1 * np.sin(a)],
                color=INK, lw=(9 if t % 3 == 0 else 6) * lw, solid_capstyle='round')
    ax.plot([c, c], [c, c + R * 0.80], color=ACCENT, lw=11 * lw, solid_capstyle='round')   # minute hand
    ax.plot([c, c], [c, c + R * 0.55], color=ACCENT, lw=22 * lw, solid_capstyle='round')   # hour hand
    ax.add_patch(Circle((c, c), R * 0.11, fc=ACCENT, ec=BG, lw=5 * lw))
    fig.savefig(path, dpi=px, facecolor=BG)
    plt.close(fig)


if __name__ == '__main__':
    out = ROOT / 'site' / 'img'
    icon(180, out / 'apple-touch-icon.png')
    icon(192, out / 'icon-192.png')
    icon(512, out / 'icon-512.png')
    icon(512, out / 'icon-maskable-512.png', pad=0.1)
    print('icons in', out)
