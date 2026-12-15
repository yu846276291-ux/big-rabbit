"""Boolean score cards, followed by a separate, deterministic stock selection."""

from collections import Counter
from math import isfinite
from .data import RULES, UNIVERSE
from .signals import DONE, LIVE, B, C

S = RULES["score"]
CUT = RULES["selection"]
CARD = S["opportunity"]


def band(v):
    return next((k for k in ("focus", "candidate", "observe") if v >= CUT[k]), "low")


def risk_card(events):
    tags = set()
    for e in events:
        key = e["key"]
        if (
            e["state"] == "invalid"
            and e["direction"] > 0
            and key[0] in "ABCD"
            and (e["confirm_day"] or any(r[1] == "candidate" for r in e["history"]))
        ):
            tags.add("severe")
        if not key.startswith("F:") or e["state"] in DONE:
            continue
        tag = key[2:]
        tags.add("severe" if tag.startswith("break") else "rebound" if tag.startswith("rebound") else tag)
    # Same bearish candle can be both a middle-band loss and a large drop.
    parts = {k: v for k, v in S["risk"].items() if k in tags}
    if "drop" in tags and "middle" in tags:
        parts["middle"] = 0
    return parts


def checks(x, strong, risk):
    c = x["Close"]
    return dict(
        close20=c > x["ma20"],
        ma20_50=x["ma20"] > x["ma50"],
        ma50_200=x["ma50"] > x["ma200"],
        slope20=x["slope20"] > 0,
        slope50=x["slope50"] > 0,
        slopes=x["slope20"] > 0 and x["slope50"] > 0,
        relative20=x["QQQ20"] > 0 and x["sector20"] > 0,
        qqq20=x["QQQ20"] > 0,
        sector20=x["sector20"] > 0,
        qqq5=x["QQQ5"] > 0,
        sector5=x["sector5"] > 0,
        strength=strong,
        above5=c > x.get("ma5", float("nan")),
        above10=c > x.get("ma10", float("nan")),
        slope5=x.get("slope5", float("nan")) > 0,
        hist_up=x["hist_delta"] > 0,
        rsi_ok=x["rsi"] >= CARD["momentum"]["rsi_min"],
        low_risk=risk < CUT["risk"],
    )


def pattern(e, x, common):
    k = e["family"]
    r = e["ref"]
    inside = e["direction"] == 0 or (not e["levels"]["away"] and x["Close"] >= r["stop"])
    v = e.get("confirm_volume", x["rvol"])
    volume = {
        "A": bool(r.get("dry")),
        "B": v >= B["volume"],
        "C": v >= C["volume"],
        "D": v >= CARD["volume"]["reversal_volume"],
    }[k]
    live = e["state"] in LIVE
    setup = {"A": "touched" in e, "B": r["line"] > 0 and inside, "C": e["direction"] > 0, "D": True}[k]
    flags = common | dict(volume=volume, inside=inside, setup=setup, confirmed=live)
    parts = {}
    hits = {}
    for name, spec in CARD.items():
        fields = spec["D" if k == "D" else "normal"] if name == "structure" else spec.get("checks", [name])
        hits[name] = {f: flags[f] for f in fields}
        parts[name] = spec["max"] * sum(hits[name].values()) / len(fields)
    return dict(
        total=min(100, sum(parts.values())),
        parts=parts,
        hits=hits,
        inside=inside,
        live=live,
        first=k == "A" and r.get("number") == 1 and r.get("dry", False),
    )


def score(s, x, events, peer):
    m = UNIVERSE["stocks"].get(s, {})
    risk_parts = risk_card(events)
    risk = min(100, sum(risk_parts.values()))
    veto = "severe" in risk_parts
    strong = any(e["key"] == "E" and e["state"] in LIVE and e["subtype"] != "defensive" for e in events)
    flags = checks(x, strong, risk)
    trend_parts = {k: v if flags[k] else 0 for k, v in S["trend"].items()}
    trend = min(100, sum(trend_parts.values()))
    required = [
        "Close",
        "ma20",
        "ma50",
        "ma200",
        "slope20",
        "slope50",
        "sector20",
        "sector5",
        "QQQ20",
        "QQQ5",
        "rsi",
        "hist_delta",
        "rvol",
        "A",
    ]
    missing = [k for k in required if not isfinite(x[k])]
    patterns = {
        e["key"]: pattern(e, x, flags)
        for e in events
        if e["family"] in "ABCD" and e["direction"] >= 0 and e["state"] not in DONE | {"pending"}
    }

    def priority(k):
        z = patterns[k]
        return (not (z["live"] and z["inside"]), not z["inside"], -z["total"], not z["first"], k)

    key = min(patterns, key=priority) if patterns else None
    best = patterns.get(key, {})
    opp = best.get("total", 0)
    reasons = []
    if missing:
        reasons.append("missing")
    if veto:
        reasons.append("severe")
    if risk >= CUT["risk"]:
        reasons.append("risk")
    if any(e.get("conflict") for e in events):
        reasons.append("conflict")
    if not key:
        reasons.append("no_setup")
    else:
        if not best["inside"]:
            reasons.append("away")
        if not best["live"]:
            reasons.append("waiting")
        if opp < CUT["focus"]:
            reasons.append(band(opp))
    totals = dict(trend=trend, opportunity=opp, risk=risk)
    return dict(
        symbol=s,
        chain=m.get("chain"),
        peer=peer,
        events=events,
        **totals,
        trend_parts=trend_parts,
        risk_parts=risk_parts,
        patterns=patterns,
        raw=totals if not missing else dict.fromkeys(totals),
        provisional=totals if missing else None,
        missing=missing,
        veto=veto,
        main=key,
        first=best.get("first", False),
        excluded=reasons,
        band=band(opp),
    )


def select(rows, blocked=False):
    stocks = [r for s, r in rows.items() if s in UNIVERSE["stocks"]]
    ordered = sorted(
        stocks, key=lambda r: (-r["opportunity"], r["risk"], not r["first"], -r["trend"], r["symbol"])
    )
    count = Counter()
    focus = []
    for r in ordered:
        if blocked:
            r["excluded"].append("quality")
        if r["excluded"]:
            continue
        if count[r["chain"]] >= CUT["chain"]:
            r["excluded"].append("chain_cap")
        elif len(focus) >= CUT["top"]:
            r["excluded"].append("daily_cap")
        else:
            focus.append(r["symbol"])
            count[r["chain"]] += 1
    risks = sorted(
        (r["symbol"] for r in stocks if r["risk"] >= CUT["risk"] or r["veto"]),
        key=lambda s: (not rows[s]["veto"], -rows[s]["risk"], s),
    )
    away = [r["symbol"] for r in ordered if "away" in r["excluded"]]
    wait = [
        r["symbol"]
        for r in ordered
        if r["main"]
        and r["symbol"] not in focus + away + risks
        and not r["missing"]
        and "conflict" not in r["excluded"]
    ]
    near = [s for s in wait if "waiting" in rows[s]["excluded"]]
    bearish = [
        r["symbol"]
        for r in ordered
        if any(e["direction"] < 0 and e["state"] not in DONE for e in r["events"])
    ]
    ai = list(dict.fromkeys(focus + [s for s in risks if rows[s]["veto"]] + near + risks + wait))[: CUT["ai"]]
    return dict(
        focus=focus,
        rank=[r["symbol"] for r in ordered],
        risk_rank=risks,
        alerts=risks[: CUT["alerts"]],
        watch=wait,
        near=near,
        away=away,
        bearish=bearish,
        ai=ai,
    )
