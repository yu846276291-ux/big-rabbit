"""Point-in-time research baskets. Publication dates gate membership; no model training."""

from collections import defaultdict
from math import prod
from statistics import mean, median
import pandas as pd


def members(chain, day):
    rows = [
        m
        for m in chain["members"]
        if m["review"] == "documented"
        and m["effective_from"] <= day
        and (not m["effective_to"] or day < m["effective_to"])
    ]
    if len({m["code"] for m in rows}) != len(rows):
        raise ValueError("成分有效期重叠 " + chain["id"])
    return rows


def compound(values):
    if not values or any(v is None for v in values):
        return None
    return (prod(1 + v / 100 for v in values) - 1) * 100


def difference(a, b):
    return None if a is None or b is None else a - b


def average(values):
    return mean(values) if values and all(v is not None for v in values) else None


def trailing(points, n, field):
    values = [p[field] for p in points[-n:]]
    return values if len(values) == n else []


def basket(chain, day, rows, prev, indices, model):
    roster = members(chain, day)
    codes = [m["code"] for m in roster]
    valid = {
        s: rows[s]
        for s in codes
        if s in rows and rows[s]["status"] == "traded" and rows[s]["pct_chg"] is not None
    }
    values = [r["pct_chg"] for r in valid.values()]
    complete = bool(codes) and len(valid) == len(codes)

    def role_return(role):
        return average(
            [
                valid[m["code"]]["pct_chg"] if m["code"] in valid else None
                for m in roster
                if m["role"] == role
            ]
        )

    core, extended = role_return("core"), role_return("extended")
    daily = average(values) if complete else None
    amount = sum(r["amount"] for r in valid.values()) if complete else None
    idx = {s: (indices.get(s) or {}).get("pct_chg") for s in ("000300", "000852")}
    item = dict(
        id=chain["id"],
        name=chain["name"],
        date=day,
        members=roster,
        expected=len(codes),
        valid=len(valid),
        missing=sorted(set(codes) - valid.keys()),
        complete=complete,
        return_pct=daily,
        observed_mean=average(values),
        core=core,
        extended=extended,
        core_gap=difference(core, extended),
        amount=amount,
        breadth=100 * sum(v > 0 for v in values) / len(values) if values else None,
        declining=100 * sum(v < 0 for v in values) / len(values) if values else None,
        median=median(values) if values else None,
        bench=idx.get(model["benchmark"]),
        excess_hs300=difference(daily, idx["000300"]),
        excess_zz1000=difference(daily, idx["000852"]),
    )
    for n in (5, 20):
        past = prev[-n:]
        same = len(past) == n and all([m["code"] for m in p["members"]] == codes for p in past)
        base = average([p["amount"] for p in past]) if same else None
        item[f"amount_change{n}"] = 100 * (amount / base - 1) if amount is not None and base else None
    seq = prev + [item]
    for n in (3, 5, 10, 20):
        item[f"excess{n}"] = difference(
            compound(trailing(seq, n, "return_pct")), compound(trailing(seq, n, "bench"))
        )
    item["activity"] = item["amount_change20"]
    return item


def score(rows, model):
    weights = model["weights"]
    if any(v <= 0 for v in weights.values()) or sum(weights.values()) != 100:
        raise ValueError("无效的评分权重")
    groups = defaultdict(list)
    for r in rows:
        raw = {k: r[k] for k in weights if r[k] is not None}
        r.update(
            factors=raw,
            percentiles={},
            score=None,
            factor_group=",".join(sorted(raw)),
            score_version=model["version"],
        )
        if not r["complete"] or r["valid"] < model["min_members"]:
            r["score_status"] = "样本不足"
        elif not raw:
            r["score_status"] = "因子暂缺"
        else:
            groups[r["factor_group"]].append(r)
    for peers in groups.values():
        if len(peers) < 2:
            peers[0]["score_status"] = "同组不足两条"
            continue
        for key in peers[0]["factors"]:
            ranks = pd.Series([r["factors"][key] for r in peers]).rank(method="average")
            for r, v in zip(peers, ranks):
                r["percentiles"][key] = 100 * (v - 1) / (len(peers) - 1)
        for r in peers:
            coverage = sum(weights[k] for k in r["factors"])
            r["score"] = sum(weights[k] * v for k, v in r["percentiles"].items()) / coverage
            r["score_status"] = "完整" if coverage == 100 else "暂定"
            r["weight_coverage"] = coverage


def finish(rows, history, model):
    eligible = [r for r in rows if r["complete"] and r["valid"] >= model["min_members"]]
    prices = sorted((r["return_pct"] for r in eligible), reverse=True)
    for r in rows:
        r["lead"] = int(r["return_pct"] >= prices[4]) if r in eligible and len(prices) >= 10 else None
        seq = history[r["id"]] + [r]
        for n in (5, 10):
            r[f"lead{n}"] = average(trailing(seq, n, "lead"))
        r["state"] = "样本不足"
        if r["complete"] and r["lead10"] is not None and r["excess5"] is not None:
            if (
                r["lead10"] >= 0.5
                and r["return_pct"] < 0
                and r["amount_change5"] is not None
                and r["amount_change5"] > 0
            ):
                r["state"] = "高位分歧"
            elif r["lead5"] >= 0.6 and r["excess5"] > 0:
                r["state"] = "持续强势"
            elif r["lead"] and r["lead10"] <= 0.4:
                r["state"] = "新启动"
            elif r["excess5"] < 0 and r["lead5"] == 0:
                r["state"] = "持续退潮"
            else:
                r["state"] = "轮动"
    score(rows, model)
    for r in rows:
        history[r["id"]].append(r)
