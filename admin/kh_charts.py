"""Inline SVG charts, drawn on the server. Colours come from CSS classes
(see static/style.css), so both themes work without any script."""
import html

_e = lambda s: html.escape(str(s), quote=True)


def human_bytes(n):
    n = float(n)
    for unit in ("B", "kB", "MB", "GB", "TB"):
        if n < 1000 or unit == "TB":
            return ("%d %s" % (n, unit)) if unit == "B" else ("%.1f %s" % (n, unit))
        n /= 1000


def human_num(n):
    n = float(n)
    if n >= 1e6:
        return "%.1fM" % (n / 1e6)
    if n >= 1e4:
        return "%.0fk" % (n / 1e3)
    if n >= 1e3:
        return "%.1fk" % (n / 1e3)
    return "%d" % n if n == int(n) else "%.1f" % n


def _nice_max(v):
    if v <= 0:
        return 1
    mag = 10 ** (len(str(int(v))) - 1)
    for m in (1, 2, 2.5, 5, 10):
        if v <= m * mag:
            return m * mag
    return 10 * mag


def column_chart(points, cls="c-green", fmt=human_num, unit="", integer=True, empty="Nothing yet ( ˘▽˘)"):
    """points: [(label, value)] oldest first. One column per point."""
    if not points or not any(v for _, v in points):
        return '<div class="chart-empty">%s</div>' % _e(empty)
    w, h, left, bottom, top = 520, 220, 50, 28, 12
    n = len(points)
    peak = max(v for _, v in points)
    top_v = -(-peak // 4) * 4 if (integer and peak <= 20) else _nice_max(peak)
    plot_w, plot_h = w - left - 8, h - bottom - top
    slot = plot_w / n
    bw = max(3, min(34, slot * 0.68))
    out = ['<svg class="chart" viewBox="0 0 %d %d" role="img" preserveAspectRatio="xMidYMid meet">' % (w, h)]
    for i in range(5):
        y = top + plot_h * i / 4
        val = top_v * (4 - i) / 4
        out.append('<line class="gridl" x1="%d" x2="%d" y1="%.1f" y2="%.1f"/>' % (left, w - 8, y, y))
        out.append('<text class="axis" x="%d" y="%.1f" text-anchor="end">%s</text>' % (left - 6, y + 4, _e(fmt(val))))
    step = max(1, (n + 9) // 10)
    for i, (label, v) in enumerate(points):
        x = left + slot * i + (slot - bw) / 2
        bh = plot_h * v / top_v
        tip = "%s: %s%s" % (label, fmt(v), (" " + unit) if unit else "")
        out.append('<g class="col"><title>%s</title><rect class="hit" x="%.1f" y="%d" width="%.1f" height="%d"/>'
                   '<rect class="bar %s" x="%.1f" y="%.1f" width="%.1f" height="%.1f" rx="%.1f"/></g>'
                   % (_e(tip), left + slot * i, top, slot, plot_h, cls, x, top + plot_h - bh, bw, max(bh, 0.0), min(5, bw / 2)))
        if (n - 1 - i) % step == 0:
            out.append('<text class="axis" x="%.1f" y="%d" text-anchor="middle">%s</text>'
                       % (x + bw / 2, h - 8, _e(label)))
    out.append("</svg>")
    return "".join(out)


def bar_chart(rows, cls="c-blue", fmt=human_num, empty="Nothing yet ( ˘▽˘)"):
    """rows: [(label, value)] largest first. Horizontal bars."""
    rows = [(l, v) for l, v in rows if v]
    if not rows:
        return '<div class="chart-empty">%s</div>' % _e(empty)
    w, row_h, label_w, val_w = 640, 32, 200, 58
    h = row_h * len(rows) + 6
    top_v = max(v for _, v in rows)
    bar_w = w - label_w - val_w - 10
    out = ['<svg class="chart hbar" viewBox="0 0 %d %d" role="img" preserveAspectRatio="xMidYMin meet">' % (w, h)]
    for i, (label, v) in enumerate(rows):
        y = 3 + i * row_h
        shown = label if len(label) <= 28 else label[:27] + "…"
        bl = max(3, bar_w * v / top_v)
        out.append('<g class="col"><title>%s: %s</title>' % (_e(label), _e(fmt(v))))
        out.append('<rect class="hit" x="0" y="%d" width="%d" height="%d"/>' % (y, w, row_h))
        out.append('<text class="lab" x="%d" y="%d" text-anchor="end">%s</text>' % (label_w - 10, y + 19, _e(shown)))
        out.append('<rect class="track" x="%d" y="%d" width="%d" height="16" rx="8"/>' % (label_w, y + 6, bar_w))
        out.append('<rect class="bar %s" x="%d" y="%d" width="%.1f" height="16" rx="8"/>' % (cls, label_w, y + 6, bl))
        out.append('<text class="val" x="%d" y="%d">%s</text></g>' % (label_w + bar_w + 8, y + 19, _e(fmt(v))))
    out.append("</svg>")
    return "".join(out)


def meter(frac, cls="c-green"):
    """A small rounded meter, 0..1."""
    frac = max(0.0, min(1.0, frac))
    return ('<svg class="meter" viewBox="0 0 100 10" preserveAspectRatio="none"><rect class="track" width="100" height="10" rx="5"/>'
            '<rect class="bar %s" width="%.1f" height="10" rx="5"/></svg>' % (cls, max(frac * 100, 2)))
