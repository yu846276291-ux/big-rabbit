"""Assemble a version-2 archive from the warmed market tape."""

from itertools import combinations

from .analytics import WINDOWS, chain_row, diff, rounded, score
from .collector import BENCHMARKS, MACRO
from .settings import active_etfs


def comparisons(chains, paths, groups, i):
    rows = {r["id"]: r for r in chains}
    out = []
    for group in groups:
        for a, b in combinations(group, 2):
            if a not in rows or b not in rows:
                continue
            left, right = rows[a], rows[b]
            ok = all(r["quality_status"] == "complete" for r in (left, right))
            item = {"left": a, "right": b}
            for n in (1, 5, 10, 20):
                item[f"spread{n}"] = diff(left[f"pct{n}"], right[f"pct{n}"]) if ok else None
                item[f"excess_spread{n}"] = (
                    diff(left[f"relative_qqq_{n}d"], right[f"relative_qqq_{n}d"]) if ok else None
                )
            item["activity_gap"] = diff(left["activity"], right["activity"]) if ok else None
            # Compare today's ordering with the previous session's ordering.
            prior = diff(paths[a]["returns"][i - 1], paths[b]["returns"][i - 1]) if i else None
            today = item["spread1"]
            item["reversal"] = (
                prior * today < 0 if prior not in (None, 0) and today not in (None, 0) else None
            )
            out.append(item)
    return out


def alerts(stocks, chains, spy, qqq, cfg):
    hits = {k: [] for k in ("volume_down", "turnover_down", "volume_up", "contrarian", "distribution")}
    market = min(spy["pct1"], qqq["pct1"])
    for r in [*stocks, *chains]:
        basket = "id" in r
        if basket and r["quality_status"] != "complete":
            continue
        symbol = r["id"] if basket else r["symbol"]
        x, a = r["pct1"], r["amount"]
        activity = r["activity"] if basket else r["rvol20"]
        minimum = cfg["custom_amount"] if not basket and r["chains"] else cfg["amount"]
        if x is None or a is None or a < minimum:
            continue
        volume_up = activity >= cfg["rvol"] if activity is not None else None
        entry = {
            "symbol": symbol,
            "type": "chain" if basket else "stock",
            "pct1": x,
            "amount": a,
            "rvol": activity,
            "amplified": volume_up,
        }
        if x <= -cfg["rise"] and not basket:
            hits["turnover_down"].append(entry)
            if volume_up:
                hits["volume_down"].append(entry)
        if x >= cfg["rise"] and volume_up and not basket:
            hits["volume_up"].append(entry)
        if market <= cfg["weak_market"] and x > 0 and x - market >= cfg["excess"]:
            hits["contrarian"].append(entry)
        if (
            x <= cfg["drop"]
            and volume_up
            and any(y is not None and y >= cfg["prior_run"] for y in (r["prior5"], r["prior20"]))
        ):
            hits["distribution"].append(entry)
    for k, values in hits.items():
        field = "pct1" if k in ("volume_up", "contrarian") else "amount"
        values.sort(key=lambda r: (-r[field], r["symbol"]))
    return hits


def build(tape, paths, i, stocks, sources, themes, cfg):
    day = str(tape.sessions[i])
    obs = {s: row for s in tape.prices if (row := tape.row(s, i)) is not None}
    sectors = active_etfs(cfg["sectors"])
    missing = [s for s in BENCHMARKS | sectors if s not in obs or obs[s]["pct1"] is None]
    if missing:
        raise ValueError(f"{day} 核心 ETF 缺收盘或前收盘 " + ", ".join(missing))
    qqq, spy = obs["QQQ"], obs["SPY"]
    members = {}
    for s, meta in sorted(stocks.items()):
        if s in obs:
            r = dict(obs[s], **meta)
            for n in (1, 5, 20):
                r[f"relative_qqq_{n}d"] = diff(r[f"pct{n}"], qqq[f"pct{n}"])
            members[s] = r
    count = len(members)
    if not stocks or count / len(stocks) < cfg["thresholds"]["min_market_coverage"]:
        raise ValueError(f"{day} 全市场覆盖过低 {count}/{len(stocks)}")
    chains = [chain_row(c, paths[c["id"]], i, members, qqq, spy) for c in cfg["chains"]]
    score(chains, cfg)

    def panel(mapping):
        empty = dict.fromkeys(["close", "amount", "rvol", *(f"pct{n}" for n in WINDOWS)])
        rows = [dict(obs.get(s, empty), symbol=s, name=name) for s, name in mapping.items()]
        return sorted(rows, key=lambda r: (r["pct1"] is None, -(r["pct1"] or 0), r["symbol"]))

    macro = {}
    for s in MACRO:
        r = obs.get(s)
        macro[s] = None
        if r and r["pct1"] is not None:
            macro[s] = {"close": r["close"], "pct1": r["pct1"], "pct5": r["pct5"]}
            if s == "^TNX":
                macro[s]["bp"] = rounded((tape.prices[s][i] - tape.prices[s][i - 1]) * 100)
    risk = {}
    for a, b in (("QQQ", "SPY"), ("IWM", "SPY"), ("RSP", "SPY"), ("SMH", "QQQ"), ("HYG", "LQD")):
        risk[a + "-" + b] = diff(obs.get(a, {}).get("pct1"), obs.get(b, {}).get("pct1"))
    for s in ("UST2", "UST10", "GC=F", "CL=F"):
        risk[s] = obs.get(s, {}).get("close")
        if s in ("GC=F", "CL=F"):
            risk[s + "_pct1"] = obs.get(s, {}).get("pct1")
    spread = diff(risk["UST10"], risk["UST2"])
    risk["10y_2y_bp"] = rounded(spread * 100) if spread is not None else None
    risk["vix_5d_points"] = (
        diff(obs.get("^VIX", {}).get("close"), tape.prices["^VIX"][i - 5])
        if i >= 5 and "^VIX" in tape.prices
        else None
    )
    signals = alerts(members.values(), chains, spy, qqq, cfg["thresholds"])

    # Legacy winners/losers keep their original liquidity and ordering semantics.
    def legacy(up):
        rows = [
            r
            for r in members.values()
            if r["pct1"] is not None and (r["pct1"] if up else -r["pct1"]) >= 5 and r["amount"] >= 3
        ]
        rows.sort(key=lambda r: (-r["pct1"] if up else -r["amount"], r["symbol"]))
        return [
            {k: r[k] for k in ("symbol", "name", "pct1", "amount", "rvol", "sector")} for r in rows[:10]
        ]

    missing = sorted(set(stocks) - members.keys())
    no_return = [s for s, r in members.items() if r["pct1"] is None]
    no_sector = [s for s, r in members.items() if not r["sector"]]
    theme_missing = [s for s in themes if obs.get(s, {}).get("pct1") is None]
    partial = [r["id"] for r in chains if r["quality_status"] != "complete"]
    checks = {
        "no_prior_close": no_return,
        "unverified_gics": no_sector,
        "theme_missing": theme_missing,
        "macro_missing": [s for s, v in macro.items() if v is None],
        "risk_missing": [k for k, v in risk.items() if v is None],
        "partial_chains": partial,
        "short_history": [s for s, r in members.items() if r["quality_status"] != "complete"],
        "membership_basis": "采集时名单回看，含幸存者偏差",
        "price_basis": "Yahoo split-adjusted Close, excluding dividends",
    }
    cov = {
        "stocks": count,
        "expected": len(stocks),
        "pct": rounded(100 * count / len(stocks)),
        "chains_complete": len(chains) - len(partial),
        "chains_expected": len(chains),
    }
    return {
        "schema_version": 2,
        "date": day,
        "universe_sources": sources,
        "universe_size": len(stocks),
        "stock_count": count,
        "stock_missing": missing,
        "benchmarks": panel(BENCHMARKS),
        "macro": macro,
        "breadth_pp": risk["RSP-SPY"],
        "sectors": panel(sectors),
        "themes": panel(themes),
        "winners": legacy(True),
        "losers": legacy(False),
        "stocks": members,
        "industry_chains": chains,
        "score_weights": dict(cfg["weights"]),
        "coverage": cov,
        "quality_checks": checks,
        "risk": risk,
        "alerts": signals,
        "comparisons": comparisons(chains, paths, cfg["pairs"], i),
    }
