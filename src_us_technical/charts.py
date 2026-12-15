"""Compact self-contained SVG. No raster history or external chart server."""

from html import escape
from math import isfinite
from .data import RULES


def svg(symbol, frame, day, event):
    f = frame.loc[:day].tail(RULES["report"]["chart_days"])
    data = f.to_dict("records")
    days = list(f.index)
    title = f"{symbol} · {day} · 拆股调整日线（美元）"
    out = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 960 585" role="img" aria-label="{escape(title)}" style="font:13px Microsoft YaHei,PingFang SC,Noto Sans CJK SC,sans-serif"><rect width="960" height="585" rx="12" fill="#fff"/>'
    ]

    def text(x, y, label, col="#344956", size=13):
        out.append(
            f'<text x="{x:.1f}" y="{y:.1f}" fill="{col}" font-size="{size}">{escape(str(label))}</text>'
        )

    def line(x, y, z, t, col="#e1e9ed", dash=""):
        out.append(
            f'<path stroke="{col}" stroke-dasharray="{dash or "none"}" d="M{x:.1f} {y:.1f}L{z:.1f} {t:.1f}"/>'
        )

    text(15, 24, title, size=16)
    text(430, 24, "绿涨 · 红跌   蓝 MA20   橙 MA50   灰 布林上下轨   虚线 支撑/压力")
    xstep = 860 / len(data)

    def xpos(i):
        return 16 + (i + 0.5) * xstep

    def scale(top, base, keys, extra=()):
        values = [r[k] for r in data for k in keys if isfinite(r[k])] + list(extra)
        lo, hi = (min(values), max(values)) if values else (0, 1)

        def y(v):
            return base - (v - lo) / max(hi - lo, 0.00001) * (base - top)

        for price in (hi, (lo + hi) / 2, lo):
            line(15, y(price), 876, y(price))
            text(883, y(price) + 4, f"{price:.2f}" if price < 1e6 else f"{price / 1e6:.1f}M")
        return y

    def curve(k, fn, col):
        pen = "M"
        points = []
        for i, r in enumerate(data):
            if isfinite(r[k]):
                points.append(f"{pen}{xpos(i):.1f},{fn(r[k]):.1f}")
                pen = "L"
            else:
                pen = "M"
        if points:
            out.append(f'<path d="{"".join(points)}" stroke="{col}" fill="none" stroke-width="1.45"/>')

    levels = event.get("levels", {}) if event else {}
    refs = [
        (levels.get(k), label, col)
        for k, label, col in (
            ("support", "支撑", "#078270"),
            ("resistance", "压力", "#b23b42"),
            ("invalid", "失效", "#7345a6"),
        )
    ]
    y = scale(56, 287, ["High", "Low", "lower", "upper", "ma20", "ma50"], [v for v, _, _ in refs if v])
    volume = scale(323, 380, ["Volume", "volume_mean"], [0])
    momentum = scale(410, 473, ["dif", "dea", "hist"], [0])
    rsi = scale(502, 555, [], [0, 100])
    text(15, 313, "成交股数 · 蓝线为前 20 日均量")
    text(15, 401, "MACD · 蓝 DIF / 橙 DEA / 柱体 DIF−DEA")
    text(15, 495, "RSI 14 · Wilder")
    for i, r in enumerate(data):
        x = xpos(i)
        if not isfinite(r["Close"]):
            continue
        col = "#118270" if r["Close"] >= r["Open"] else "#c54d46"
        out.append(f'<g data-day="{days[i]}"><title>{days[i]} · 收盘 {r["Close"]:.2f}</title>')
        line(x, y(r["High"]), x, y(r["Low"]), col)
        w = min(9, xstep * 0.65)
        for start, finish, color in [
            (y(r["Open"]), y(r["Close"]), col),
            (volume(0), volume(r["Volume"]), col),
            (momentum(0), momentum(r["hist"]), "#438c82" if r["hist"] > 0 else "#d67a67"),
        ]:
            if isfinite(finish):
                out.append(
                    f'<path stroke="{color}" stroke-width="{w:.1f}" d="M{x:.1f} {start:.1f}v{finish - start if finish != start else 0.7:.1f}"/>'
                )
        out.append("</g>")
    for k, fn, col in [
        ("ma20", y, "#0b5fca"),
        ("ma50", y, "#ce7504"),
        ("upper", y, "#99aab2"),
        ("lower", y, "#99aab2"),
        ("volume_mean", volume, "#0b5fca"),
        ("dif", momentum, "#0b5fca"),
        ("dea", momentum, "#ce7504"),
        ("rsi", rsi, "#7042a0"),
    ]:
        curve(k, fn, col)
    text(15, 45, f"收盘 {data[-1]['Close']:.2f}")
    for i, (price, label, color) in enumerate(refs):
        if price:
            line(15, y(price), 876, y(price), color, "5 4")
            text(140 + i * 118, 45, f"{label} {price:.2f}", color)
    if event:
        for n, (label, d) in enumerate([("触发", event["known"]), ("确认", event.get("confirm_day"))]):
            if d in days:
                x = xpos(days.index(d))
                line(x, 55, x, 287, "#7545ad", "3 3")
                text(520 + n * 160, 45, f"{label} {d}", "#7545ad")
    for i in sorted({0, len(data) // 4, len(data) // 2, len(data) * 3 // 4, len(data) - 1}):
        text(min(xpos(i), 820), 577, days[i])
    return "".join(out) + "</svg>"
