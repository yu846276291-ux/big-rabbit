"""Compute exact-session price/turnover windows from one shared batch of daily bars."""

from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from math import isfinite, prod
from statistics import fmean, median, pstdev

from .collector import MACRO

WINDOWS = (1, 3, 5, 10, 20)
MIN_RANK_MEMBERS = 3


def daily_ranking(prices):
    """Rank complete, eligible baskets. Both four-place cutoffs include ties."""
    order = sorted(prices, key=lambda key: (-prices[key], key))
    ranks = {}
    for index, key in enumerate(order):
        ranks[key] = (
            index + 1 if not index or prices[key] != prices[order[index - 1]] else ranks[order[index - 1]]
        )
    if len(order) < 8:
        return ranks, [], []
    top = [key for key in order if prices[key] >= prices[order[3]]]
    bottom = [key for key in reversed(order) if prices[key] <= prices[order[-4]]]
    return ranks, top, bottom


def daily_signals(ranks, top, bottom):
    return {key: int(key in top) - int(key in bottom) for key in ranks} if len(ranks) >= 8 else {}


def lead_frequency(signals):
    return mean(signals) if len(signals) == 5 and None not in signals else None


def rounded(value):
    return round(float(value), 6) if value is not None and isfinite(value) else None


def diff(a, b):
    return rounded(a - b) if a is not None and b is not None else None


def change(a, b):
    return rounded((a / b - 1) * 100) if a is not None and b else None


def compound(values):
    if not values or None in values:
        return None
    return rounded((prod(1 + x / 100 for x in values) - 1) * 100)


def mean(values):
    valid = [x for x in values if x is not None]
    return rounded(fmean(valid)) if valid else None


class Tape:
    """NYSE-aligned observations. Absent prints and zero-volume equity bars stay absent."""

    def __init__(self, frames, sessions):
        self.sessions = sessions
        self.prices, self.volumes, self.returns, self.amounts = {}, {}, {}, {}
        for s, frame in frames.items():
            bars = frame.reindex(sessions)
            price, volume = [], []
            is_indicator = s in MACRO or s in {"UST2", "UST10"}
            for close, vol in zip(bars["Close"], bars["Volume"]):
                good_volume = isfinite(vol) and vol > 0
                good_price = isfinite(close) and (close > 0 or s in {"UST2", "UST10"})
                price.append(float(close) if good_price and (good_volume or is_indicator) else None)
                volume.append(int(vol) if good_volume else None)
            self.prices[s], self.volumes[s] = price, volume
            self.returns[s] = [None] + [change(a, b) for a, b in zip(price[1:], price)]
            self.amounts[s] = [p * v / 1e8 if p is not None and v else None for p, v in zip(price, volume)]

    def row(self, s, i):
        if s not in self.prices or self.prices[s][i] is None:
            return None
        prices, volumes = self.prices[s], self.volumes[s]
        close, vol = prices[i], volumes[i]
        samples = {}
        r = {
            "symbol": s,
            "data_date": str(self.sessions[i]),
            "close": rounded(close),
            "volume": vol,
            "amount": rounded(self.amounts[s][i]),
            "samples": samples,
        }
        for n in WINDOWS:
            valid = sum(v is not None for v in self.returns[s][max(0, i - n + 1) : i + 1])
            samples[f"pct{n}"] = valid
            r[f"pct{n}"] = change(close, prices[i - n]) if valid == n else None
        past = [v for v in volumes[max(0, i - 20) : i] if v is not None]
        samples["rvol20"] = len(past)
        r["rvol20"] = rounded(vol / fmean(past)) if len(past) == 20 and vol else None
        r["rvol"] = r["rvol20"]
        for n in (5, 20):
            r[f"prior{n}"] = compound(self.returns[s][i - n : i]) if i >= n + 1 else None
        r["quality_status"] = (
            "complete" if samples["pct20"] == 20 and r["rvol20"] is not None else "partial"
        )
        return r


def build_paths(tape, cfg):
    paths = {}
    for c in cfg["chains"]:
        daily, amounts, breadth = [], [], []
        for i in range(len(tape.sessions)):
            r = [
                tape.returns[s][i]
                for s in c["symbols"]
                if s in tape.returns and tape.returns[s][i] is not None
            ]
            a = [
                tape.amounts[s][i]
                for s in c["symbols"]
                if s in tape.amounts and tape.amounts[s][i] is not None
            ]
            complete = len(r) == len(c["symbols"])
            daily.append(mean(r) if complete else None)
            amounts.append(sum(a) if len(a) == len(c["symbols"]) else None)
            breadth.append(sum(x > 0 for x in r) / len(r) * 100 if complete else None)
        paths[c["id"]] = {"returns": daily, "amounts": amounts, "breadth": breadth, "leading": []}
    # A complete daily return is available only when every configured member traded.
    eligible_size = [c["id"] for c in cfg["chains"] if len(c["symbols"]) >= MIN_RANK_MEMBERS]
    for i in range(len(tape.sessions)):
        prices = {k: paths[k]["returns"][i] for k in eligible_size if paths[k]["returns"][i] is not None}
        signals = daily_signals(*daily_ranking(prices))
        for key, path in paths.items():
            path["leading"].append(signals.get(key))
    return paths


def trailing(xs, i, n):
    return compound(xs[i - n + 1 : i + 1]) if i + 1 >= n else None


def chain_row(c, path, i, stocks, qqq, spy):
    members = [stocks[s] for s in c["symbols"] if s in stocks]
    valid = sorted((r for r in members if r["pct1"] is not None), key=lambda r: (-r["pct1"], r["symbol"]))
    values = [r["pct1"] for r in valid]
    n = len(values)
    total = len(c["symbols"])
    core = [stocks[s] for s in c["core"] if s in stocks]
    core_mean = (
        mean([r["pct1"] for r in core])
        if len(core) == len(c["core"]) and all(r["pct1"] is not None for r in core)
        else None
    )
    sizes = [r["amount"] for r in members if r["amount"] is not None]
    amount = sum(sizes) if sizes else None
    volumes = [r["rvol20"] for r in members if r["rvol20"] is not None]
    count_up = sum(x > 0 for x in values)
    row = {
        "id": c["id"],
        "name": c["name"],
        "expected": total,
        "valid": n,
        "missing": sorted(set(c["symbols"]) - {r["symbol"] for r in valid}),
        "quality_status": "complete" if n == total else "partial",
        "up": count_up,
        "down": sum(x < 0 for x in values),
        "flat": values.count(0),
        "breadth": rounded(100 * count_up / n) if n else None,
        "above5": sum(x > 5 for x in values),
        "below_minus5": sum(x < -5 for x in values),
        "median": rounded(median(values)) if n else None,
        "dispersion": rounded(pstdev(values)) if n else None,
        "amount": rounded(amount),
        "rvol_median": rounded(median(volumes)) if volumes else None,
        "core": c["core"],
        "core_return": core_mean,
        "top": [r["symbol"] for r in valid[:3]],
        "bottom": [r["symbol"] for r in reversed(valid[-3:])],
        "most_active": [r["symbol"] for r in sorted(members, key=lambda r: -r["amount"])[:3]],
        "samples": {},
        "ranks": {},
    }
    row["participation"] = (
        ("多数上涨" if count_up > n / 2 else "少数或无上涨") if n == total else "样本不足"
    )
    for size in WINDOWS:
        series = path["returns"][max(0, i - size + 1) : i + 1]
        row["samples"][f"pct{size}"] = sum(x is not None for x in series)
        value = mean(values) if size == 1 else trailing(path["returns"], i, size)
        row[f"pct{size}"] = value
        row[f"relative_qqq_{size}d"] = diff(value, qqq[f"pct{size}"])
        row[f"relative_spy_{size}d"] = diff(value, spy[f"pct{size}"])
    row["core_gap_pp"] = diff(core_mean, row["pct1"])
    row["core_gaps_pp"] = {s: diff(stocks.get(s, {}).get("pct1"), row["pct1"]) for s in c["core"]}
    for size in (1, 5, 20):
        past = path["amounts"][max(0, i - size) : i]
        base = mean(past) if len(past) == size and None not in past else None
        row[f"amount_change{size}"] = change(path["amounts"][i], base)
    rel = row["amount_change20"]
    row["activity"] = rounded(1 + rel / 100) if rel is not None else None
    row["prior5"] = trailing(path["returns"], i - 1, 5)
    row["prior20"] = trailing(path["returns"], i - 1, 20)
    freq = path["leading"][max(0, i - 4) : i + 1]
    row["lead_frequency"] = lead_frequency(freq)
    return row


def classify(row, cfg):
    x, a, prior = row["pct1"], row["activity"], row["prior5"]
    if x is None or prior is None or a is None or row["quality_status"] != "complete":
        return "样本不足"
    strongest = max(p for p in (prior, row["prior20"]) if p is not None)
    r3, r5, r10 = (row[f"relative_qqq_{n}d"] for n in (3, 5, 10))
    if strongest >= cfg["prior_run"] and x <= cfg["drop"] and a >= cfg["rvol"]:
        return "高位分歧"
    if prior <= -cfg["trend"] and x >= cfg["new_move"]:
        return "超跌反弹"
    if r5 is not None and r10 is not None and max(r5, r10) < 0 and prior < 0 and row["breadth"] < 50:
        return "持续退潮"
    if prior > 0 and x < 0 and a < cfg["low_activity"]:
        return "缩量调整"
    if (
        r3 is not None
        and r5 is not None
        and r3 >= cfg["acceleration"]
        and r5 > 0
        and x >= cfg["new_move"]
        and a >= 1
    ):
        return "趋势加速"
    if (
        r5 is not None
        and r10 is not None
        and min(r5, r10) >= cfg["trend"]
        and row["breadth"] >= cfg["breadth"]
    ):
        return "持续强势主线"
    if x >= cfg["new_move"] and row["breadth"] >= cfg["breadth"]:
        return "新启动方向"
    return "震荡或轮动"


def score_inputs(row):
    factors = {f"excess{n}": row[f"relative_qqq_{n}d"] for n in (3, 5, 10, 20)}
    factors.update({k: row[k] for k in ("breadth", "activity", "core_return", "lead_frequency")})
    return {k: v for k, v in factors.items() if v is not None}


def sample_exclusion(row):
    if row["quality_status"] != "complete" or row["valid"] != row["expected"] or row["missing"]:
        return "incomplete_sample"
    return "small_sample" if row["valid"] < MIN_RANK_MEMBERS else None


def rankable_returns(rows):
    return {r["id"]: r["pct1"] for r in rows if sample_exclusion(r) is None and r["pct1"] is not None}


def apply_rank_window(rows, sessions):
    """Replace only the derived daily rank and five-session factor on archived rows."""
    standings = [daily_ranking(rankable_returns(day_rows)) for day_rows in sessions]
    signals = [daily_signals(*day) for day in standings]
    current = standings[-1][0]
    for row in rows:
        key = row["id"]
        row["ranks"]["1"] = current.get(key)
        row["lead_frequency"] = lead_frequency([s.get(key) for s in signals])
    return standings


def score_exclusions(rows):
    """Derive reasons from the observed sample and factors, independently of stored scores."""
    groups = {r["id"]: frozenset(score_inputs(r)) for r in rows}
    peers = Counter(groups[r["id"]] for r in rows if sample_exclusion(r) is None)
    reasons = {}
    for r in rows:
        key = groups[r["id"]]
        reason = sample_exclusion(r)
        if reason is None:
            if not key:
                reason = "no_factors"
            elif peers[key] < 2:
                reason = "insufficient_peer_group"
        reasons[r["id"]] = reason
    return reasons


def score(rows, cfg):
    daily, _, _ = daily_ranking(rankable_returns(rows))
    for r in rows:
        r["ranks"]["1"] = daily.get(r["id"])
    for n in WINDOWS:
        if n == 1:
            continue
        values = sorted(
            r[f"pct{n}"] for r in rows if r[f"pct{n}"] is not None and r["quality_status"] == "complete"
        )
        for r in rows:
            x = r[f"pct{n}"]
            r["ranks"][str(n)] = (
                len(values) - bisect_right(values, x) + 1
                if x is not None and r["quality_status"] == "complete"
                else None
            )
    for r in rows:
        r["state"] = classify(r, cfg["thresholds"])
    score_composites(rows, cfg["weights"])


def score_composites(rows, weights):
    """Update only composite scores and their audit fields on current or archived rows."""
    groups = defaultdict(list)
    reasons = score_exclusions(rows)
    for r in rows:
        r["score_inputs"] = score_inputs(r)
        r["score_group"] = ",".join(sorted(r["score_inputs"]))
        r["provisional"] = len(r["score_inputs"]) != len(weights) or r["quality_status"] != "complete"
        r["score"] = None
        reason = reasons[r["id"]]
        r["score_eligible"] = reason not in ("small_sample", "incomplete_sample")
        r["score_exclusion_reason"] = reason
        if reason is None:
            groups[r["score_group"]].append(r)
    for group in groups.values():
        keys = group[0]["score_inputs"]
        weight = sum(weights[k] for k in keys)
        for r in group:
            total = 0
            for k in keys:
                xs = sorted(v["score_inputs"][k] for v in group)
                x = r["score_inputs"][k]
                mid = (bisect_left(xs, x) + bisect_right(xs, x) - 1) / 2
                total += weights[k] * 100 * mid / (len(xs) - 1)
            r["score"] = rounded(total / weight)
