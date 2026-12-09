"""NYSE-independent, Shanghai-session aligned indicators. Corporate actions use exchange reference closes."""

import pandas as pd


def indicators(frames):
    """Input date × code matrices, explicitly reindexed to every scheduled A-share session."""
    close = frames["close"]
    ret = frames["pct_chg"]
    growth = 1 + ret / 100
    # The level is only a computational anchor. Every exposed window checks observations.
    level = growth.fillna(1).cumprod()
    out = {"pct_1d": ret}
    count = lambda x, n: x.rolling(n, min_periods=1).count()
    for n in (3, 5, 10, 20):
        base = (level / growth).shift(n - 1)
        out[f"pct_{n}d"] = ((level / base - 1) * 100).where(count(ret, n) == n)
    vol = frames["volume"].where(frames["volume"] > 0)
    out["rvol20"] = vol / vol.shift(1).rolling(20).mean()
    for n in (20, 60):
        valid = (count(close, n) == n) & (count(ret, n - 1) == n - 1)
        ma = (level.where(close.notna()).rolling(n).mean() * close / level).where(valid)
        out[f"ma{n}"] = ma
        out[f"above_ma{n}"] = (close > ma).where(ma.notna()).astype("Float32")
        for side in ("high", "low"):
            field = level * frames[side] / close
            past = field.shift(1).rolling(n - 1)
            threshold = past.max() if side == "high" else past.min()
            flag = (field >= threshold) if side == "high" else (field <= threshold)
            out[f"{side}{n}"] = flag.where(valid & threshold.notna() & field.notna()).astype("Float32")
    return out


def matrices(records, sessions):
    """records contains compact per-date frames; no future session is used for rolling calculations."""
    daily = pd.concat(records, ignore_index=True)
    fields = ("close", "high", "low", "volume", "amount", "pct_chg")
    out = {}
    for field in fields:
        frame = daily.pivot(index="date", columns="code", values=field).reindex(sessions)
        out[field] = frame.astype("float64")
    return out
