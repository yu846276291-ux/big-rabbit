"""Offline diagnostics for the immutable PR #3 replay. No scanner or model updates."""

import argparse
from collections import Counter, defaultdict
import gzip
import json
import math
from pathlib import Path

import numpy as np
import pandas as pd

from .data import (
    CONFIG_HASH,
    D,
    ROOT,
    RULES,
    UNIVERSE,
    digest,
    encode,
    get_prices,
    read,
    sessions,
    validate,
    write,
)
from .engine import clean
from .research import R, evaluate, inputs

VERSION = "a6b3cad6d48bc9fe"
H = (1, 3, 5, 10)
SLIP = (5, 10, 20)
LAG = 20
STOCKS = UNIVERSE["stocks"]
TREND = ("up", "range", "down", "repair", "unknown")
VOL = ("high", "normal", "low", "unknown")
BANDS = ("<60", "60–69", "70–79", "80–89", "90–100")
GROUPS = {
    "半导体": "芯片设计 存储 半导体设备 晶圆与封装",
    "光通信": "光通信 光学材料 高速互联",
    "云计算及AI基础设施": "算力托管 云计算 服务器 企业存储",
    "软件": "企业软件",
    "网络安全": "网安",
    "医药及生物科技": "创新药 生物科技",
    "能源与电力": "石油天然气 电力基础设施 电力运营 铀矿与燃料 核反应堆",
    "航天军工": "国防 商业航天 无人机",
    "金融": "金融服务",
    "消费": "零售",
    "工业": "自动化 工程机械",
    "其他": "量子计算 数字资产 数字广告",
}
BY_CHAIN = {c: g for g, v in GROUPS.items() for c in v.split()}
FAMILIES = ("A", "B", "C+", "C-", "D", "E", "F")
REFS = ("SPY", "QQQ", "sector")


def volatility(close):
    daily = close.pct_change(fill_method=None).mean(axis=1, skipna=False)
    rv = daily.rolling(20).std() * np.sqrt(252)
    hist = rv.shift(1).rolling(252, min_periods=200)
    lo, hi = hist.quantile(0.25), hist.quantile(0.75)
    return pd.Series(
        np.select([rv.isna() | lo.isna(), rv > hi, rv < lo], ["unknown", "high", "low"], default="normal"),
        index=rv.index,
    )


def band(points):
    if not 0 <= points <= 100:
        raise ValueError(points)
    return BANDS[sum(points >= t for t in (60, 70, 80, 90))]


def signal(r):
    if r["family"] == "C":
        return {1: "C+", -1: "C-", 0: "C0"}[r["direction"]]
    return r["family"]


def avg(values):
    a = list(values)
    return math.fsum(a) / len(a) if a else None


def influence(rows, size):
    # Each event contributes to a ratio of totals. Sum influence by signal date,
    # retaining calendar zeros so lags are sessions, not consecutive active days.
    x = np.array([r["net"] for r in rows])
    return np.bincount([r["i"] for r in rows], weights=(x - x.mean()) / len(x), minlength=size)


def interval(est, influence_by_day, lag=LAG):
    z = influence_by_day
    v = z @ z + 2 * sum((1 - k / (lag + 1)) * (z[k:] @ z[:-k]) for k in range(1, min(len(z), lag + 1)))
    delta = 1.96 * math.sqrt(max(v, 0))
    return [est - delta, est + delta]


def difference(a, b, size):
    if not a or not b:
        return None
    diff = avg(r["net"] for r in a) - avg(r["net"] for r in b)
    ci = None
    if min(len({r["i"] for r in g}) for g in (a, b)) >= 2:
        ci = interval(diff, influence(a, size) - influence(b, size))
    return dict(delta=diff, ci95=ci)


def stats(rows, size):
    n = len(rows)
    dates = len({r["i"] for r in rows})
    x = [r["net"] for r in rows]
    pos = avg(v for v in x if v > 0)
    neg = avg(-v for v in x if v < 0)
    mean = avg(x)
    gross = avg(r["gross"] for r in rows)
    return dict(
        n=n,
        dates=dates,
        mean=mean,
        median=float(np.median(x)) if n else None,
        win=100 * sum(v > 0 for v in x) / n if n else None,
        ratio=pos / neg if pos and neg else None,
        mfe=avg(r["mfe"] for r in rows),
        mae=avg(r["mae"] for r in rows),
        excess={k: avg(r["excess"][k] for r in rows if r["excess"].get(k) is not None) for k in REFS},
        gross=gross,
        slip={str(bp): gross - 2 * (R["commission"] + bp) / 100 if n else None for bp in SLIP},
        ci95=interval(mean, influence(rows, size)) if dates >= 2 else None,
    )


def grouped(rows, key, size, keys=()):
    by = {k: [] for k in keys}
    for r in rows:
        by.setdefault(r[key], []).append(r)
    return {k: stats(group, size) for k, group in by.items()}


def extension(rows):
    far = [r for r in rows if r["away"]]
    return dict(
        above_ma20=avg(r["above"] for r in rows),
        gap=avg(r["gap"] for r in rows),
        away_n=len(far),
        away_mean=avg(r["net"] for r in far),
        near_mean=avg(r["net"] for r in rows if not r["away"]),
    )


def scores(rows, size):
    high = [r for r in rows if r["points"] >= 80]
    low = [r for r in rows if r["points"] < 80]
    bins = grouped(rows, "bucket", size, BANDS)
    for k, g in bins.items():
        g.update(extension([r for r in rows if r["bucket"] == k]))
    return dict(
        bins=bins, high=stats(high, size), ordinary=stats(low, size), contrast=difference(high, low, size)
    )


def breakdown(rows, key, keys):
    result = {}
    for k in keys:
        part = [r for r in rows if r[key] == k]
        result[k] = dict(
            n=len(part),
            weight=len(part) / len(rows),
            mean=avg(r["net"] for r in part),
            contribution=math.fsum(r["net"] for r in part) / len(rows),
        )
    return result


def decomposition(before, after, key):
    keys = sorted({r[key] for r in before + after})
    x, y = [breakdown(g, key, keys) for g in (before, after)]
    out = {}
    for k in keys:
        a, b = x[k], y[k]
        delta = b["contribution"] - a["contribution"]
        # If absent in one period there is no identified within-group contrast.
        mix = (
            delta
            if None in (a["mean"], b["mean"])
            else (b["weight"] - a["weight"]) * (a["mean"] + b["mean"]) / 2
        )
        out[k] = dict(before=a, after=b, delta=delta, mix=mix, within=delta - mix)
    return dict(groups=out, **{f: sum(g[f] for g in out.values()) for f in ("mix", "within", "delta")})


def attribution(before, after, size):
    diff = difference(after, before, size)
    benchmarks = {}
    for k in REFS:
        if any(r["excess"].get(k) is None for r in before + after):
            raise ValueError("incomplete matched " + k)
        pre, post = [avg(r["excess"][k] for r in group) for group in (before, after)]
        benchmarks[k] = dict(excess_change=post - pre, matched_change=diff["delta"] - (post - pre))
    return dict(
        change=diff,
        benchmarks=benchmarks,
        **{
            key: decomposition(before, after, key)
            for key in ("industry", "signal", "market", "vol", "bucket")
        },
    )


def dependence(rows, h, size):
    by_date = Counter(r["i"] for r in rows)
    by_symbol = Counter(r["symbol"] for r in rows)
    pairs = []
    same = 0
    ordered = sorted(rows, key=lambda r: r["i"])
    for i, r in enumerate(ordered):
        for j in range(i + 1, len(rows)):
            q = ordered[j]
            if q["i"] - r["i"] >= h:
                break
            same += r["symbol"] == q["symbol"]
            pairs.append((q["net"], r["net"]))
    corr = None
    if len(pairs) > 1:
        v = np.array(pairs)
        v = np.vstack((v, v[:, ::-1]))
        if v.std() > 0:
            corr = float(np.corrcoef(v.T)[0, 1])
    z = influence(rows, size)
    return dict(
        symbols=len(by_symbol),
        max_per_symbol=max(by_symbol.values()),
        max_per_day=max(by_date.values()),
        overlapping_pairs=len(pairs),
        same_symbol_overlap=same,
        pair_correlation=corr,
        lag_checks={str(lag): interval(avg(r["net"] for r in rows), z, lag) for lag in (10, 20, 40)},
    )


def portfolio(picks, bars, start, end, h, limit=10):
    """Daily mark-to-market with fixed ex ante end date. No label/status input."""
    orders = defaultdict(list)
    counts = Counter()
    for r in picks:
        if start <= r["i"] <= end:
            if r["i"] + h > end:
                counts["boundary"] += 1
            else:
                orders[r["i"] + 1].append((r["rank"], r["symbol"]))
    book = {}
    cash = peak = 1.0
    draw = 0.0
    exposure = []
    cap = 0
    cost = (R["commission"] + R["slippage"]) / 10000

    def quote(s, k):
        price = bars[s][i][k]
        if not price > 0 or not math.isfinite(price):
            raise ValueError(f"unpriced holding {s} {i}")
        return price

    for i in range(start, end + 1):
        nav = cash + sum(q * quote(s, "Open") for s, (q, _) in book.items())
        for _, s in sorted(orders[i]):
            if s in book:
                counts["duplicate"] += 1
            elif len(book) >= limit or cash <= 1e-10:
                counts["capacity"] += 1
            elif not (bars[s][i]["Open"] > 0 and math.isfinite(bars[s][i]["Open"])):
                counts["unfilled"] += 1
            else:
                amount = min(nav / limit, cash / (1 + cost))
                book[s] = (amount / quote(s, "Open"), i + h - 1)
                cash -= amount * (1 + cost)
                counts["filled"] += 1
        invested = sum(q * quote(s, "Open") for s, (q, _) in book.items())
        exposure.append(invested / (invested + max(cash, 0)))
        cap = max(cap, len(book))
        for s, (q, exit_day) in list(book.items()):
            if i == exit_day:
                cash += q * quote(s, "Close") * (1 - cost)
                del book[s]
        equity = cash + sum(q * quote(s, "Close") for s, (q, _) in book.items())
        peak = max(peak, equity)
        draw = min(draw, equity / peak - 1)
    if book:
        raise ValueError("unclosed positions")
    return dict(
        total=100 * (cash - 1),
        utilization=100 * avg(exposure),
        peak_positions=cap,
        drawdown=100 * draw,
        orders=counts,
    )


def jsonlines(path):
    with gzip.open(path, "rb") as f:
        for line in f:
            yield json.loads(line)


def audit(prices, days):
    missing = {}
    counts = Counter()
    splits = []
    for s, f in prices.items():
        meta = STOCKS.get(s, {}) | D["listing"].get(s, {})
        good, bad = validate(f, days, meta)
        good = good.loc[good.index >= meta.get("listed", "")]
        counts["rows"] += len(good)
        counts["dividends"] += int((good.Dividends != 0).sum())
        counts["zero_volume"] += int((f.Volume <= 0).sum())
        counts["old_entity"] += sum(d < meta.get("listed", "") for d in f.index)
        counts["invalid_factor"] += int((~np.isfinite(good.factor) | (good.factor <= 0)).sum())
        returns = good.Close.pct_change(fill_method=None)
        for day in good.index[good["Stock Splits"] > 0]:
            splits.append(
                dict(
                    symbol=s,
                    date=day,
                    ratio=good.loc[day, "Stock Splits"],
                    change=100 * returns[day] if pd.notna(returns[day]) else None,
                )
            )
        if bad:
            missing[s] = dict(Counter(bad.values()))
            counts.update(bad.values())
    return dict(counts=counts, missing_by_symbol=missing, splits=splits)


def prepare(root):
    path = root / "research" / VERSION
    frozen = json.loads((path / "frozen.json").read_bytes())
    evidence = json.loads((ROOT / "docs/us-technical-evidence.json").read_bytes())
    if (
        frozen["rules"] != RULES
        or frozen["universe"] != UNIVERSE
        or frozen["config"] != CONFIG_HASH
        or evidence["config"] != CONFIG_HASH
        or evidence["version"] != VERSION
    ):
        raise ValueError("wrong baseline")
    days = sessions(frozen["first"], frozen["last"])
    prices = get_prices(root)
    bars = inputs(prices, days)
    tape = digest(["tape-4", CONFIG_HASH, days, {s: digest(clean(x)) for s, x in bars.items()}])
    if not tape.startswith(VERSION):
        raise ValueError("historical prices differ from PR #3")
    close = pd.DataFrame({s: [r["Close"] for r in f] for s, f in bars.items()}, index=days)
    vol = volatility(close[["SPY", "QQQ"]]).to_dict()
    above = 100 * (close / close.rolling(20).mean() - 1)
    decisions = {
        r["date"]: (r["market"], r["lists"]["focus"]) for r in jsonlines(path / "decisions.jsonl.gz")
    }
    if list(decisions) != days[D["warmup"] :]:
        raise ValueError("incomplete decision calendar")
    events = []
    idx = {d: i for i, d in enumerate(days)}
    for r in jsonlines(path / "events.jsonl.gz"):
        if r["asset"] != "stock" or (
            r["phase"] not in ("first_pick", "confirm", "retest")
            and not (r["family"] == "C" and r["phase"] == "candidate")
        ):
            continue
        s, d = r["symbol"], r["date"]
        market, focus = decisions[d]
        if market != r["market"] or r["known"] > d or r["values"] != close.at[d, s]:
            raise ValueError(r["id"])
        ref = r.pop("ref")
        r.update(
            i=idx[d],
            rank=focus.index(s) if r["phase"] == "first_pick" else None,
            detail=r["family"] + "/" + r["subtype"],
            industry=BY_CHAIN[STOCKS[s]["chain"]],
            vol=vol[d],
            signal=signal(r),
            bucket=band(r["points"]),
            above=above.at[d, s],
            away=r["values"] - ref["line"]
            > ref["atr"] * (RULES["tracking"]["zone"] + RULES["tracking"]["away"]),
        )
        events.append(r)
    picks = [r["id"] for r in events if r["phase"] == "first_pick"]
    if len(set(picks)) != len(picks):
        raise ValueError("duplicate first pick")
    info = dict(
        events_hash=digest(
            [
                {
                    k: r[k]
                    for k in (
                        "date",
                        "symbol",
                        "id",
                        "phase",
                        "direction",
                        "signal",
                        "points",
                        "rank",
                        "market",
                        "away",
                        "detail",
                    )
                }
                for r in events
            ]
        ),
        version=VERSION,
        sha256=tape,
        config=CONFIG_HASH,
        calendar=[days[0], days[D["warmup"]], days[-1]],
        sessions=len(decisions),
        audit=audit(prices, days),
        industry_chains=GROUPS,
        commission=R["commission"],
        slippage=R["slippage"],
        lag=LAG,
        units="percent or percentage points except ratio, counts and weights",
        regime_days=dict(
            market=Counter(v[0] for v in decisions.values()), vol=Counter(vol[d] for d in decisions)
        ),
    )
    return info, path, evidence, events, days, bars


def labeled(events, bars, days, h):
    for r in events:
        s, i = r["symbol"], r["i"]
        result = evaluate(bars, s, i, h, r["direction"] or 1)
        if result["status"] == "ok":
            result["excess"]["sector"] = result["excess"].get(STOCKS[s]["sector"])
        yield dict(r, **result, h=h, maturity=days[i + h] if i + h < len(days) else None)


def mature(rows, start, end):
    return [
        r
        for r in rows
        if start <= r["date"] <= end and r["status"] == "ok" and r["maturity"] and r["maturity"] <= end
    ]


def check(result, expected):
    if result["n"] != expected["mature"]:
        raise ValueError("cohort count mismatch")
    for k in ("mean", "median", "win_rate"):
        x = result["win"] / 100 if k == "win_rate" else result[k]
        if not math.isclose(x, expected[k], abs_tol=1e-10):
            raise ValueError(f"{k} mismatch {x} vs {expected[k]}")


def cohort(rows):
    return [r for r in rows if r["phase"] == "first_pick"]


def describe(rows, size, detail=True):
    picks = cohort(rows)
    signals = [r for r in rows if r["phase"] == "confirm"]
    positive = [r for r in signals if r["signal"] in ("A", "B", "C+", "D")]
    result = dict(
        picks=stats(picks, size),
        industry=grouped(picks, "industry", size, GROUPS),
        market=grouped(picks, "market", size, TREND),
        vol=grouped(picks, "vol", size, VOL),
        pick_signal=grouped(picks, "signal", size, ("A", "B", "C+", "D")),
        pick_scores=grouped(picks, "bucket", size, BANDS),
        signals=grouped(signals, "signal", size, FAMILIES),
        scores=scores(positive, size),
        all_long=stats(positive, size),
        dependence=dependence(picks, picks[0]["h"], size),
    )
    result["picks"].update({f: avg(r[f] for r in picks) for f in ("gap", "gap_impact", "raw")})
    if detail:
        result["subtypes"] = grouped([r for r in rows if r["phase"] != "first_pick"], "detail", size)
        for key, keys in (("market", TREND), ("vol", VOL)):
            result["signals_by_" + key] = {}
            result["scores_by_" + key] = {}
            for k in keys:
                if k == "unknown" and not any(r[key] == k for r in rows):
                    continue
                result["signals_by_" + key][k] = grouped(
                    [r for r in signals if r[key] == k], "signal", size, FAMILIES
                )
                result["scores_by_" + key][k] = scores([r for r in positive if r[key] == k], size)
    return result


def bootstrap(rows, start, end, length=10, reps=5000):
    # Circular moving blocks within ONE period. Keep all simultaneous events together.
    n = end - start + 1
    offsets = [r["i"] - start for r in rows]
    totals = np.bincount(offsets, weights=[r["net"] for r in rows], minlength=n)
    counts = np.bincount(offsets, minlength=n)
    rng = np.random.default_rng(20261215)
    means = []
    for offset in range(0, reps, 100):
        left = rng.integers(n, size=(min(reps - offset, 100), math.ceil(n / length), 1))
        indices = (left + np.arange(length)).reshape(len(left), -1)[:, :n] % n
        denom = counts[indices].sum(axis=1)
        valid = denom > 0
        means.extend(totals[indices].sum(axis=1)[valid] / denom[valid])
    return dict(
        block=length,
        reps=len(means),
        ci95=np.quantile(means[:reps], [0.025, 0.975]).tolist() if means else None,
    )


def concentration(rows, key, num):
    values = Counter()
    for r in rows:
        values[r[key]] += r["net"]
    top = dict(values.most_common(num))
    return dict(top_sum=top, without=avg(r["net"] for r in rows if r[key] not in top))


def analyze(path, evidence, events, days, bars, h):
    size = len(days)
    reference = evidence["horizons"][str(h)]
    windows = read(path / f"folds-{h}.json.gz")
    if len(windows) != 8 or not windows[-1]["holdout"]:
        raise ValueError("wrong folds")
    cutoff = reference["holdout"]["test_start"]
    first = D["warmup"]
    idx = next(i for i, d in enumerate(days) if d >= cutoff)
    rows = list(labeled(events, bars, days, h))
    all_picks = cohort(events)
    folds = []
    oos = []
    for i, w in enumerate(windows, 1):
        a, b = w["test_start"], w["test_end"]
        part = mature(rows, a, b)
        picks = cohort(part)
        s = stats(picks, size)
        check(s, w["first_pick"])
        folds.append(
            dict(
                fold=i,
                start=a,
                end=b,
                stats=s,
                market=Counter(r["market"] for r in picks),
                vol=Counter(r["vol"] for r in picks),
                signals=grouped([r for r in part if r["phase"] == "confirm"], "signal", size, FAMILIES),
            )
        )
        oos.extend([dict(r, fold=str(i)) for r in picks])
    groups = {}
    for k, left, right in (("full", first, size - 1), ("pre", first, idx - 1), ("holdout", idx, size - 1)):
        part = mature(rows, days[left], days[right])
        groups[k] = cohort(part)
        report = describe(part, size, k != "pre")
        report["bootstrap"] = bootstrap(groups[k], left, right)
        report["portfolio"] = portfolio(all_picks, bars, left, right, h)
        report["status"] = Counter(
            r["status"] if not r["maturity"] or r["maturity"] <= days[right] else "purged"
            for r in rows
            if left <= r["i"] <= right and r["phase"] == "first_pick"
        )
        report["top_quarters"] = concentration(
            [dict(r, quarter=str(pd.Period(r["date"], freq="Q"))) for r in groups[k]], "quarter", 2
        )
        report["industry_by_signal"] = {
            f: breakdown([r for r in groups[k] if r["signal"] == f], "industry", GROUPS)
            for f in ("A", "B", "C+", "D")
            if any(r["signal"] == f for r in groups[k])
        }
        report["top_dates"] = concentration(groups[k], "date", 5)
        report["top_symbols"] = concentration(groups[k], "symbol", 5)
        groups[k + "_report"] = report
    check(groups["full_report"]["picks"], reference["first_pick"])
    check(groups["full_report"]["all_long"], reference["all_long"])
    check(groups["holdout_report"]["picks"], reference["holdout"]["first_pick"])
    return dict(
        folds=folds,
        oos=stats(oos, size),
        top_folds=concentration(oos, "fold", 2),
        attribution=attribution(groups["pre"], groups["holdout"], size),
        status={
            phase: Counter(r["status"] for r in rows if r["phase"] == phase)
            for phase in ("first_pick", "confirm", "retest", "candidate")
        },
        **{k: groups[k + "_report"] for k in ("full", "pre", "holdout")},
    )


def rounded(value):
    if isinstance(value, dict):
        return {k: rounded(v) for k, v in value.items()}
    if isinstance(value, list):
        return [rounded(v) for v in value]
    return round(float(value), 8) if isinstance(value, float) else value


def run(root):
    info, path, evidence, events, days, bars = prepare(root)
    result = {"meta": info, "horizons": {}}
    for h in H:
        analysis = analyze(path, evidence, events, days, bars, h)
        result["horizons"][str(h)] = analysis
        print(h, analysis["full"]["picks"]["mean"], analysis["holdout"]["picks"]["mean"], flush=True)
    # Compare horizons on the same IDs: no change in cohort at the right boundary.
    for period in ("full", "holdout"):
        start = days[D["warmup"]] if period == "full" else evidence["horizons"]["10"]["holdout"]["test_start"]
        picks = cohort(events)
        common = None
        for h in reversed(H):
            sample = mature(list(labeled(picks, bars, days, h)), start, days[-1])
            ids = {r["id"] for r in sample}
            common = ids if common is None else common & ids
        for h in H:
            sample = [r for r in labeled(picks, bars, days, h) if r["id"] in common]
            result["horizons"][str(h)][period]["common"] = stats(sample, len(days))
    return rounded(result)


def serialize(obj, level=0):
    # Keep a statistical record together, but allow line-level review of the tables.
    if (
        not isinstance(obj, (dict, list))
        or not obj
        or (isinstance(obj, dict) and "mean" in obj)
        or len(encode(obj)) < 160
    ):
        return encode(obj)
    indent = "  " * level
    if isinstance(obj, list):
        left, right = "[", "]"
        lines = [serialize(item, level + 1) for item in obj]
    else:
        left, right = "{", "}"
        lines = [encode(k) + ": " + serialize(obj[k], level + 1) for k in sorted(obj)]
    return (
        left
        + "\n"
        + ",\n".join(indent + "  " + line for line in lines)
        + "\n"
        + indent
        + right
        + ("\n" if not level else "")
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--store", type=Path, default=ROOT / "data/us_technical")
    parser.add_argument("--output", type=Path, default=ROOT / "data/us_technical/backtest_diagnostics.json")
    args = parser.parse_args()
    write(args.output, serialize(run(args.store)))
