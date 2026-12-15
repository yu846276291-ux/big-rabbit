"""Only trailing windows. NaN is internal and converted to JSON null at export."""

from collections import defaultdict
from math import isfinite
import numpy as np
import pandas as pd
from .data import RULES, UNIVERSE, D, sessions

IND = RULES["indicators"]
C = RULES["C"]
NAN = float("nan")


def divide(n, d):
    return n / d.where(d != 0)


def smooth(x, n, wilder=False):
    """SMA seed, restart after any gap. No masked EMA warm start."""
    a = x.to_numpy(dtype=float)
    out = np.full(len(a), np.nan)
    alpha = 1 / n if wilder else 2 / (n + 1)
    count = 0
    for j, v in enumerate(a):
        if not isfinite(v):
            count = 0
            continue
        count += 1
        if count == n:
            out[j] = sum(a[j - n + 1 : j + 1]) / n
        elif count > n:
            out[j] = alpha * v + (1 - alpha) * out[j - 1]
    return pd.Series(out, index=x.index)


def week_ends(days):
    # Include the actual rest of this exchange week even in truncated replays.
    a, b = map(pd.Timestamp, (days[0], days[-1]))
    full = sessions(a - pd.Timedelta(days=a.weekday()), b + pd.Timedelta(days=6 - b.weekday()))
    weeks = defaultdict(list)
    for day in full:
        weeks[pd.Timestamp(day).isocalendar()[:2]].append(day)
    return {v[-1]: len(v) for v in weeks.values()}


def weekly(f, ends):
    end = f.index.isin(ends)
    group = np.cumsum(end) - end.astype(int)
    x = f.groupby(group).agg({"Open": "first", "High": "max", "Low": "min", "Close": "last", "Volume": "sum"})
    x.index = f.groupby(group).apply(lambda g: g.index[-1]).values
    counts = f.Close.groupby(group).count().values
    x.loc[counts != np.array([ends.get(d, -1) for d in x.index]), :] = np.nan
    x = x.loc[x.index.isin(ends)].copy()
    x.columns = ["week_" + k.lower() for k in x]
    x["week_ma"] = x.week_close.rolling(IND["weekly"]).mean()
    x["week_date"] = x.index
    return x.reindex(f.index, method="ffill")


def indicators(f, ends):
    c, h, low, v = f.Close, f.High, f.Low, f.Volume
    d = {}
    for n in IND["ma"]:
        ma = d[f"ma{n}"] = c.rolling(n).mean()
        d[f"slope{n}"] = (divide(ma, ma.shift(IND["slope"])) - 1) * 100
    for n in (20, 50):
        ma = d[f"ma{n}"]
        s = d[f"slope{n}"]
        d[f"trend{n}"] = pd.Series(
            np.select([(c > ma) & (s > 0), (c < ma) & (s < 0)], [1, -1], default=0), index=c.index
        ).where(s.notna())
    stack = pd.concat([d[f"ma{n}"] for n in IND["ma"]], axis=1)
    dif = stack.diff(axis=1).iloc[:, 1:]
    d["stack"] = ((dif < 0).all(axis=1).astype(int) - (dif > 0).all(axis=1).astype(int)).where(
        stack.notna().all(axis=1)
    )
    a, b, s = IND["macd"]
    d["dif"] = smooth(c, a) - smooth(c, b)
    d["dea"] = smooth(d["dif"], s)
    d["hist"] = d["dif"] - d["dea"]
    d["hist_delta"] = d["hist"].diff()
    n = IND["wilder"]
    delta = c.diff()
    up, down = smooth(delta.clip(lower=0), n, True), smooth((-delta).clip(lower=0), n, True)
    d["rsi"] = divide(up * 100, up + down)
    tr = (
        pd.concat([h - low, (h - c.shift()).abs(), (low - c.shift()).abs()], axis=1)
        .max(axis=1)
        .where(c.notna())
    )
    d["atr"] = smooth(tr, n, True)
    d["atr_ratio"] = divide(d["atr"], c)
    d["A"] = d["atr"].shift()
    d["dist20"] = divide(c - d["ma20"], d["A"])
    spread = c.rolling(20).std(ddof=0) * IND["band"]
    d["upper"] = d["ma20"] + spread
    d["lower"] = d["ma20"] - spread
    width = d["width"] = divide(2 * spread, d["ma20"])
    q = d["width_cut"] = width.shift().rolling(C["lookback"]).quantile(C["percentile"])
    d["squeeze"] = (width <= q).astype(float).where(q.notna() & width.notna()).rolling(C["streak"]).min()
    d["amount_est"] = c * v
    for k, x in [("volume", v), ("amount", c * v)]:
        avg = d[k + "_mean"] = x.shift().rolling(IND["volume"]).mean()
        d[k + "_change"] = (divide(x, x.shift()) - 1) * 100
        d[k + "_vs_mean"] = (divide(x, avg) - 1) * 100
    d["rvol"] = divide(v, d["volume_mean"])
    for n in IND["levels"]:
        top = d[f"hi{n}"] = h.shift().rolling(n).max()
        bottom = d[f"lo{n}"] = low.shift().rolling(n).min()
        for key, line, sign, ext in [("hi", top, 1, h), ("lo", bottom, -1, low)]:
            d[f"{key}{n}_distance"] = (divide(c, line) - 1) * 100
            for label, val in [("intraday", ext), ("confirmed", c)]:
                d[f"{key}{n}_{label}"] = (
                    ((val - line) * sign > 0).astype(float).where(line.notna() & val.notna())
                )
    for n in [1, *IND["relative"]]:
        d[f"ret{n}"] = ((divide(c, c.shift(n)) - 1) * 100).where(c.rolling(n + 1).count() == n + 1)
    return pd.concat([f, pd.DataFrame(d, index=f.index), weekly(f, ends)], axis=1)


def prepare(prices, days):
    ends = week_ends(days)
    result = {}
    for s, f in prices.items():
        first = D["listing"].get(s, {}).get("listed", "")
        result[s] = indicators(f.loc[f.index >= first].reindex(days), ends)
    missing = pd.Series(np.nan, index=days)
    for s, f in result.items():
        m = UNIVERSE["stocks"].get(s, {})
        # ETF relative-strength comparator is the broad market.
        sector = m.get("sector", "SPY")
        d = {}
        for ref in dict.fromkeys(["SPY", "QQQ", "IWM", sector, m.get("theme")]):
            if not ref:
                continue
            bench = result.get(ref, {})
            for n in [1, *IND["relative"]]:
                key = f"{ref}{n}"
                excess = f[f"ret{n}"] - bench.get(f"ret{n}", missing)
                d[key] = excess
                d[key + "_delta"] = excess.diff()
                if ref == sector:
                    d["sector" + str(n)] = excess
        d["outdays"] = (
            (d["sector1"] > 0).astype(float).where(d["sector1"].notna()).rolling(RULES["E"]["days"]).sum()
        )
        result[s] = pd.concat([f, pd.DataFrame(d, index=days)], axis=1)
    return result


def market(rows):
    def breadth(group):
        valid = [rows[s] for s in group if s in rows and isfinite(rows[s]["ma20"])]
        return dict(
            n=len(valid), above=sum(x["Close"] > x["ma20"] for x in valid) / len(valid) if valid else None
        )

    sectors = breadth(UNIVERSE["sectors"])
    args = RULES["market"]
    fields = ("Close", "ma20", "ma50", "slope20", "slope50")
    refs = {s: {k: rows.get(s, {}).get(k, NAN) for k in fields} for s in ("SPY", "QQQ")}
    values = refs.values()
    b = sectors["above"]
    if sectors["n"] < args["min_sectors"] or not all(isfinite(v) for r in values for v in r.values()):
        state = "unknown"
    elif b >= args["bull"] and all(
        r["Close"] > r["ma20"] > r["ma50"] and min(r["slope20"], r["slope50"]) > 0 for r in values
    ):
        state = "up"
    elif b <= args["bear"] and all(
        r["Close"] < r["ma20"] < r["ma50"] and max(r["slope20"], r["slope50"]) < 0 for r in values
    ):
        state = "down"
    elif (
        b >= args["repair"]
        and all(r["Close"] > r["ma20"] and r["slope20"] > 0 for r in values)
        and any(r["ma20"] <= r["ma50"] or r["slope50"] <= 0 for r in values)
    ):
        state = "repair"
    else:
        state = "range"
    return dict(state=state, benchmarks=refs, sectors=sectors, stocks=breadth(UNIVERSE["stocks"]))


def peers(rows):
    groups = defaultdict(list)
    for s, x in rows.items():
        if s in UNIVERSE["stocks"] and isfinite(x["QQQ20"]) and isfinite(x["dist20"]) and isfinite(x["rvol"]):
            groups[UNIVERSE["stocks"][s]["chain"]].append(s)
    out = {}
    for names in groups.values():
        names.sort(key=lambda s: (-rows[s]["QQQ20"], s))
        for i, s in enumerate(names):
            other = [t for t in names if t != s]
            out[s] = dict(
                rank=i + 1,
                n=len(names),
                small=len(names) < 3,
                others=other,
                gap=rows[s]["QQQ20"] - rows[other[0]]["QQQ20"] if other else None,
            )
    return out
