"""Outcome labelling is intentionally downstream of the complete frozen signal tape."""

from collections import Counter, defaultdict
import gzip
import json
import math
import time
import numpy as np
import pandas as pd
from .data import CONFIG_HASH, RULES, D, UNIVERSE, archive, encode, digest, write
from .scoring import band
from .data import sessions
from .engine import Scanner, clean

R = RULES["research"]


def returns(a, b, side=1):
    return side * 100 * (b / a - 1) if a and b and a > 0 and b > 0 and math.isfinite(a + b) else None


def evaluate(bars, s, i, h, side, *, fee=R["commission"], slip=R["slippage"], invalid=None):
    tape = bars[s]
    j = i + h
    if i + 1 >= len(tape):
        return dict(status="pending")
    close = tape[i]["Close"]
    entry = tape[i + 1]["Open"]
    if not entry or not entry > 0 or not math.isfinite(entry) or not tape[i + 1]["Volume"] > 0:
        return dict(status="unfilled")
    if j >= len(tape):
        return dict(status="pending")
    path = tape[i + 1 : j + 1]
    if any(not (x[k] > 0 and math.isfinite(x[k])) for x in path for k in ("Close", "High", "Low", "Volume")):
        return dict(status="missing")
    end = path[-1]["Close"]
    gross = returns(entry, end, side)
    cost = 2 * (fee + slip) / 100
    raw = returns(close, end, side)
    net = gross - cost
    exit_net = net
    if invalid is not None and i < invalid < j:
        price = tape[invalid + 1]["Open"]
        early = returns(entry, price, side)
        exit_net = None if early is None else early - cost
    extrema = [returns(entry, x[k], side) for x in path for k in ("High", "Low")]
    excess = {}
    for b in ("SPY", "QQQ", UNIVERSE["stocks"].get(s, {}).get("sector")):
        if not b:
            continue
        base = returns(bars[b][i + 1]["Open"], bars[b][j]["Close"], side) if b in bars else None
        excess[b] = None if base is None else gross - base
    return dict(
        status="ok",
        gross=gross,
        raw=raw,
        gap=returns(close, entry),
        gap_impact=gross - raw,
        commission=2 * fee / 100,
        slippage=2 * slip / 100,
        net=net,
        exit_net=exit_net,
        excess=excess,
        mfe=max(extrema),
        mae=min(extrema),
        costs={k: gross - 2 * (a + b) / 100 for k, (a, b) in R["sensitivity"].items()},
    )


def avg(seq):
    x = [v for v in seq if v is not None]
    return sum(x) / len(x) if x else None


def aggregate(records):
    counts = Counter(r["status"] for r in records)
    ok = [r for r in records if r["status"] == "ok"]
    values = [r["net"] for r in ok]
    n = len(values)
    wins = [v for v in values if v > 0]
    loss = avg([-v for v in values if v < 0])
    win = avg(wins)
    stats = dict(
        events=len({r["id"] for r in records}),
        mature=n,
        executable=n,
        pending=counts["pending"],
        missing=counts["missing"],
        unfilled=counts["unfilled"],
        small=n < R["small"],
        win_rate=len(wins) / n if n else None,
        mean=avg(values),
        median=None,
        win_loss=win / loss if loss and win else None,
        ci95=None,
    )
    if n:
        a = np.array(values)
        bounds = np.quantile(a, [0.5, *R["quantiles"]])
        stats.update(
            median=float(bounds[0]),
            quantiles=bounds[1:].tolist(),
            mae_quantiles=np.quantile([r["mae"] for r in ok], R["quantiles"]).tolist(),
        )
        if n > 1:
            radius = 1.96 * float(a.std(ddof=1)) / math.sqrt(n)
            stats["ci95"] = [stats["mean"] - radius, stats["mean"] + radius]
        for k in (
            "raw",
            "gross",
            "gap",
            "gap_impact",
            "exit_net",
            "mfe",
            "mae",
            "control_diff",
            "commission",
            "slippage",
        ):
            stats[k] = avg(r.get(k) for r in ok)
        stats["costs"] = {k: avg(r.get("costs", {}).get(k) for r in ok) for k in R["sensitivity"]}
        stats["excess"] = {k: avg(r.get("excess", {}).get(k) for r in ok) for k in ("SPY", "QQQ", "sector")}
    return stats


def folds(days, records):
    """Calendar walk-forward. No fitting. Purge on label maturity on both boundaries."""
    start = pd.Timestamp(days[0])
    end = pd.Timestamp(days[-1])
    out = []
    while True:
        test = start + pd.DateOffset(months=R["train_months"])
        finish = test + pd.DateOffset(months=R["test_months"]) - pd.Timedelta(days=1)
        if finish > end:
            if sessions(end + pd.Timedelta(days=1), finish):
                break
            finish = end
        a, b, c = [str(z.date()) for z in (start, test, finish)]
        train = [r for r in records if a <= r["date"] < b]
        ready = [r for r in train if r["maturity"] and r["maturity"] < b and r["status"] == "ok"]
        oos = [r for r in records if b <= r["date"] <= c and r["maturity"] and r["maturity"] <= c]
        out.append(
            dict(
                train_start=a,
                train_end=str((test - pd.Timedelta(days=1)).date()),
                test_start=b,
                test_end=c,
                config=CONFIG_HASH,
                version=RULES["version"],
                train_n=len(ready),
                purged=sum(not r["maturity"] or r["maturity"] >= b for r in train),
                last_train_label=max((r["maturity"] for r in ready), default=None),
                last_test_label=max((r["maturity"] for r in oos), default=None),
                test=aggregate(oos),
                focus=aggregate([r for r in oos if r["selected"]]),
                holdout=False,
            )
        )
        start += pd.DateOffset(months=R["step_months"])
    if out:
        out[-1]["holdout"] = True
    return out


def triggers(d, first_picks=None):
    """C neutral observations have no trade side. Track underlying returns separately."""
    day = d["date"]
    for s, r in d["results"].items():
        for e in r["events"]:
            if e["state"] == "pending":
                continue
            if (
                first_picks is not None
                and s in d["lists"]["focus"]
                and r["main"] == e["key"]
                and e["id"] not in first_picks
            ):
                first_picks.add(e["id"])
                yield dict(
                    id=e["id"],
                    symbol=s,
                    date=day,
                    asset="stock",
                    family=e["family"],
                    key=e["key"],
                    subtype=e["subtype"],
                    direction=1,
                    phase="first_pick",
                    state=e["state"],
                    market=d["market"]["state"],
                    band=r["band"],
                    points=r["opportunity"],
                    trend=r["trend"],
                    risk=r["risk"],
                    selected=True,
                    ref=e["ref"],
                    values=d["rows"][s]["Close"],
                    known=e["known"],
                )
            phase = None
            if e["confirm_day"] == day:
                phase = "confirm"
            elif e.get("retest_day") == day:
                phase = "retest"
            elif e["state"] in ("near", "candidate") and not any(
                x[1] in ("near", "candidate") for x in e["history"][:-1]
            ):
                phase = "candidate"
            elif e["key"] == "A" and e.get("touched") is not None and e["ref"]["day"] == day:
                phase = "touch"
            if not phase:
                continue
            points = r["patterns"].get(e["key"], {}).get("total", 0)
            yield dict(
                id=e["id"],
                symbol=s,
                date=day,
                asset="stock" if s in UNIVERSE["stocks"] else "etf",
                family=e["family"],
                key=e["key"],
                subtype=e["subtype"],
                direction=e["direction"],
                phase=phase,
                state=e["state"],
                market=d["market"]["state"],
                band=band(points),
                points=points,
                trend=r["trend"],
                risk=r["risk"],
                selected=s in d["lists"]["focus"] and r["main"] == e["key"],
                ref=e["ref"],
                values=d["rows"][s]["Close"],
                known=e["known"],
            )


def inputs(prices, days):
    bars = {}
    for s, f in prices.items():
        first = D["listing"].get(s, {}).get("listed", "")
        bars[s] = (
            f.loc[f.index >= first, ["Open", "High", "Low", "Close", "Volume"]]
            .reindex(days)
            .to_dict("records")
        )
    return bars


def controls(bars, regimes, h):
    # Only post-event evaluation uses the same-security, same-regime matched days.
    sums = defaultdict(float)
    count = Counter()
    for s, tape in bars.items():
        for i in range(len(tape) - h):
            if not tape[i]["Close"] > 0:
                continue
            value = returns(tape[i + 1]["Open"], tape[i + h]["Close"])
            if value is not None:
                k = (s, regimes[i])
                sums[k] += value
                count[k] += 1
    return sums, count


def label(trades, bars, days, invalid, regimes, h):
    sums, count = controls(bars, regimes, h)
    positions = {d: i for i, d in enumerate(days)}
    for t in trades:
        s = t["symbol"]
        i = positions[t["date"]]
        side = t["direction"] or 1
        result = evaluate(bars, s, i, h, side, invalid=positions.get(invalid.get(t["id"])))
        if result["status"] == "ok":
            sector = UNIVERSE["stocks"].get(s, {}).get("sector")
            result["excess"]["sector"] = result["excess"].get(sector)
            k = (s, t["market"])
            if count[k] > 1:
                result["control_diff"] = result["gross"] - (side * sums[k] - result["gross"]) / (count[k] - 1)
        yield dict(
            **{k: v for k, v in t.items() if k not in ("ref", "values")},
            h=h,
            maturity=days[i + h] if i + h < len(days) else None,
            **result,
        )


def group_stats(rows):
    by = defaultdict(list)
    for r in rows:
        # One sample per ID and queue, no merging long and bearish returns.
        prefix = f"{r['asset']}/{r['phase']}/{r['direction']}"
        by[prefix].append(r)
        for k in ("family", "key", "subtype", "state", "band", "market", "selected"):
            by[f"{prefix}/{k}/{r[k]}"].append(r)
        by[f"{prefix}/{r['key']}/{r['market']}"].append(r)
        by[f"{prefix}/family/{r['family']}/selected/{r['selected']}"].append(r)
    return {k: aggregate(v) for k, v in by.items()}


def replay(root, prices, days):
    start = time.monotonic()
    bars = inputs(prices, days)
    version = digest(["tape-3", CONFIG_HASH, days, {s: digest(clean(x)) for s, x in bars.items()}])[:16]
    dest = root / "research" / version
    dest.mkdir(parents=True, exist_ok=True)
    write(
        dest / "frozen.json",
        encode(dict(config=CONFIG_HASH, rules=RULES, universe=UNIVERSE, first=days[0], last=days[-1])),
    )
    scanner = Scanner(prices, days)
    regimes = []
    invalid = {}
    first_picks = set()
    warm = D["warmup"]
    if len(days) <= warm:
        raise ValueError("not enough history for warmup")
    with (
        gzip.open(dest / "events.jsonl.gz", "wt", encoding="utf8", compresslevel=2) as f,
        gzip.open(dest / "decisions.jsonl.gz", "wt", encoding="utf8", compresslevel=2) as trace,
    ):
        for i, d in enumerate(scanner.run()):
            regimes.append(d["market"]["state"])
            if i < warm:
                continue
            for r in triggers(d, first_picks):
                f.write(encode(clean(r)) + "\n")
            for v in d["changes"]:
                if v["state"] == "invalid":
                    invalid[v["id"]] = d["date"]
            trace.write(
                encode(
                    dict(
                        date=d["date"],
                        market=regimes[-1],
                        lists=d["lists"],
                        changes=d["changes"],
                        quality=d["coverage"],
                        scores={
                            s: [v["trend"], v["opportunity"], v["risk"], v["excluded"]]
                            for s, v in d["results"].items()
                        },
                    )
                )
                + "\n"
            )
            if i % 200 == 0:
                print("freeze", d["date"], round(time.monotonic() - start, 1), flush=True)
    archive(dest / "invalid.json.gz", invalid)
    del scanner
    with gzip.open(dest / "events.jsonl.gz", "rb") as f:
        trades = [json.loads(line) for line in f]
    print("frozen", len(trades), flush=True)
    summary = dict(
        version=version,
        config=CONFIG_HASH,
        first=days[warm],
        last=days[-1],
        sessions=len(days) - warm,
        source="reconstruction",
        horizons={},
        warmup=warm,
    )
    for h in R["horizons"]:
        rows = list(label(trades, bars, days, invalid, regimes, h))
        with gzip.open(dest / f"labels-{h}.jsonl.gz", "wt", encoding="utf8", compresslevel=2) as f:
            for r in rows:
                f.write(encode(r) + "\n")
        stats = group_stats(rows)
        archive(dest / f"groups-{h}.json.gz", stats)
        long = [
            r
            for r in rows
            if r["asset"] == "stock"
            and r["phase"] == "confirm"
            and r["family"] in "ABCD"
            and r["direction"] == 1
        ]
        selected = [r for r in long if r["selected"]]
        short = [
            r for r in rows if r["asset"] == "stock" and r["phase"] == "confirm" and r["direction"] == -1
        ]
        picks = [r for r in rows if r["phase"] == "first_pick"]
        all_stats, selected_stats, pick_stats = map(aggregate, (long, selected, picks))
        # Matched controls spanning the sample are descriptive only, never part of folds.
        for row in long + picks:
            row.pop("control_diff", None)
        windows = folds(days[warm:], long)
        for fold, pick in zip(windows, folds(days[warm:], picks)):
            fold["first_pick"] = pick["test"]
            fold["train_picks"] = pick["train_n"]
        archive(dest / f"folds-{h}.json.gz", windows)
        summary["horizons"][str(h)] = dict(
            all_long=all_stats,
            focus=selected_stats,
            first_pick=pick_stats,
            bearish=aggregate(short),
            folds=len(windows),
            holdout=windows[-1] if windows else None,
        )
        del rows, long, selected, short
        print("labels", h, round(time.monotonic() - start, 1), flush=True)
    summary["seconds"] = round(time.monotonic() - start, 1)
    write(dest / "summary.json", encode(summary))
    write(root / "research/latest.json", encode(summary))
    return summary
