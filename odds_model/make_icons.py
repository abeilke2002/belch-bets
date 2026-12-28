"""The home-screen app's icons (site/img/icon-*.png, apple-touch-icon): a white N over an orange line on the site's
dark background. Run once; the PNGs are committed."""
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from matplotlib.patches import FancyBboxPatch

from config import ROOT

BG, INK, ACCENT = '#0b0d10', '#eceef1', '#e8a35c'
fonts = [f for f in ('Avenir Next', 'Arial', 'DejaVu Sans')
         if any(f == x.name for x in matplotlib.font_manager.fontManager.ttflist)]


def icon(px, path, pad=0.0):
    """pad: share of each side left empty (maskable icons keep the art inside the middle 80%)."""
    fig = plt.figure(figsize=(1, 1), dpi=px)
    ax = fig.add_axes([0, 0, 1, 1]); ax.set_xlim(0, 1); ax.set_ylim(0, 1); ax.axis('off')
    fig.patch.set_facecolor(BG)
    s = 1 - 2 * pad                                   # art scale
    ax.text(0.5, 0.5 + 0.07 * s, 'N', ha='center', va='center', color=INK, fontsize=px * 0.62 * s * 72 / px,
            family=fonts[0], weight='bold')
    w, h = 0.46 * s, 0.075 * s
    ax.add_patch(FancyBboxPatch((0.5 - w / 2, 0.5 - 0.30 * s), w, h, boxstyle=f'round,pad=0,rounding_size={h / 2}',
                                fc=ACCENT, ec='none'))
    fig.savefig(path, dpi=px, facecolor=BG)
    plt.close(fig)


if __name__ == '__main__':
    out = ROOT / 'site' / 'img'
    icon(180, out / 'apple-touch-icon.png')
    icon(192, out / 'icon-192.png')
    icon(512, out / 'icon-512.png')
    icon(512, out / 'icon-maskable-512.png', pad=0.1)
    print('icons in', out)
