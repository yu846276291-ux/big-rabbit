"""Independent recomputation from normalized inputs, never returns a market value."""
from collections import Counter
from decimal import Decimal
from math import isclose, log, sqrt


class Mismatch(Exception):
    pass


def check(item, rows, spot, sessions, prices):
    counts = Counter()

    def match(label, got, expected):
        if got is None or expected is None or not isclose(got, expected, rel_tol=1e-9, abs_tol=1e-10):
            raise Mismatch()
        counts[label] += 1

    for n in (5, 10, 20, 60):
        sample = [prices.get(d) for d in sessions[-n - 1:]]
        if len(sample) == n + 1 and all(sample) and sample[-1] == spot:
            returns = [log(float(sample[i+1] / sample[i])) for i in range(n)]
            mean = sum(returns) / n
            match("rv", item["rv"][str(n)]["value"],
                  sqrt(252 * sum((v - mean)**2 for v in returns) / (n - 1)))
    for kind in ("oi", "volume"):
        totals = {"call": [], "put": []}
        amount, weight = Decimal(0), 0
        for r in rows:
            w = getattr(r, kind)
            if w is None or (kind == "oi" and r.oi_date != item["oi_asof"]):
                continue
            totals[r.kind].append(w)
            if (spot and abs(r.strike - spot) <= spot / 20 and r.near and r.spread <= 20
                    and r.iv and w):
                weight += w
                amount += Decimal(str(r.iv)) * w
        if sum(totals["call"]) and totals["put"]:
            match("pcr", item["pcr"]["all"][kind]["value"], sum(totals["put"]) / sum(totals["call"]))
        if weight:
            match("weighted_iv", item["weighted_iv"][kind]["value"], float(amount / weight))
        if kind == "oi" and item["oi_asof"]:
            pos = item["positions"][item["oi_asof"]]
            for side, values in totals.items():
                if values:
                    match("oi", pos["sides"][side]["sum"], sum(values))
    for t in item["iv"]["expiries"]:
        if not spot:
            raise Mismatch()
        part = [r for r in rows if r.dte == t["dte"]]
        k = min({r.strike for r in part}, key=lambda x: (abs(spot - x), x))
        pair = [r for r in part if r.strike == k]
        allowed = (len(pair) == 2 and abs(k - spot) <= spot / 50
                   and all(r.near and r.spread <= 20 for r in pair)
                   and abs((pair[0].quote_time - pair[1].quote_time).total_seconds()) <= 60)
        if allowed != (t["move_pct"]["value"] is not None):
            raise Mismatch()
        if not allowed:
            continue
        price = sum(Decimal(str(r.mid)) for r in pair)
        match("straddle", t["move_pct"]["value"], float(price * 100 / spot))
        match("upper", t["move_pct"]["price_range"][1], float(spot + price))
        if all(r.iv for r in pair):
            c, p = [Decimal(str(r.iv)) for r in pair]
            if abs(c - p) <= Decimal(".05"):
                match("atm_iv", t["iv"]["value"], float((c + p) / 2))
                continue
        if t["iv"]["value"] is not None:
            raise Mismatch()
    by_dte = {t["dte"]: t["iv"]["value"] for t in item["iv"]["expiries"]}
    for f in item["iv"]["fixed"].values():
        if f["method"] == "total_variance" and f["value"] is not None:
            l, h = f["sources"]
            d = f["dte"]
            match("interpolation", f["value"] ** 2 * d * (h-l),
                  (h-d) * l * by_dte[l]**2 + (d-l) * h * by_dte[h]**2)
    return counts


def availability(items):
    """Counts only. No observations, sizes, prices, Greeks or trading signals."""
    counts = Counter()
    for item in items.values():
        if "changes" not in item:
            continue
        counts["calculated"] += 1
        iv = item["iv"]
        for k, t in iv["actual"].items():
            counts["atm_" + k] += int(bool(t and t["iv"]["value"] is not None))
            counts["move_" + k] += int(bool(t and t["move_pct"]["value"] is not None))
        for k, v in iv["fixed"].items():
            counts["fixed_" + k] += int(v["value"] is not None)
            counts["interpolated_" + k] += int(v["method"] == "total_variance" and v["value"] is not None)
        for k, v in item["weighted_iv"].items():
            counts["weighted_" + k] += int(v["value"] is not None)
        for k, v in item["rv"].items():
            counts["rv_" + k] += int(v["value"] is not None)
        for group, metrics in item["pcr"].items():
            for k, v in metrics.items():
                counts["pcr_" + group + "_" + k] += int(v["value"] is not None)
        counts["iv_rv"] += int(item["iv30_over_rv20"]["value"] is not None)
        counts["history_20"] += int(item["history"]["iv30"]["20"]["status"] == "ok")
        counts["history_eligible"] += int(item.get("history_eligible", False))
        counts["weighted_volume_research_20"] += int(
            item["research_history"]["weighted_volume"]["20"]["status"] == "ok")
        counts["positions"] += int(bool(item["positions"]))
        counts["oi_stale"] += int(any(p["stale"] for p in item["positions"].values()))
        counts["oi_consecutive"] += int(item["oi_change_status"] == "ok")
        for index, t in enumerate(iv["expiries"]):
            diag = t["diagnosis"]
            for key in ["all_expiries"] + (["nearest"] if index == 0 else []):
                counts[key + "_n"] += 1
                for flag in diag["flags"]:
                    counts[key + "_" + flag] += 1
                if "iv_disagreement" in diag["flags"]:
                    counts[key + "_gap_short"] += int(diag["short_dte"])
                    counts[key + "_gap_async"] += int("asynchronous" in diag["flags"])
                    counts[key + "_gap_wide"] += int("wide_spread" in diag["flags"])
                    counts[key + "_gap_parity"] += int(diag["outside_spread_parity"] is True)
                    residual = diag["provider_minus_model_gap"]
                    counts[key + "_gap_model_n"] += int(residual is not None)
                    counts[key + "_gap_model_diff"] += int(residual is not None and abs(residual) > .05)
    return dict(counts)
